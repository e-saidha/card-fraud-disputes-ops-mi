"""Independent pandas implementation of the detection features and rules.

Why this exists: every headline number must be recomputed a second way. This module
re-implements, from the raw parquet slice, exactly what sql/staging + sql/core do in
BigQuery. src/verify.py compares the two. It was also used offline to tune rule
thresholds on 2018 (the tuning year) before the SQL was written.

Feature definitions (identical to the SQL):
  cnt_1h            txns on the same card in (t-3600s, t]  (ties included)
  err_prior_24h     auth-error txns on the same card in (t-86400s, t], excluding this txn
  b_n/b_avg/b_std   cardholder purchase count/mean/stdev over the 90 calendar days
                    before the txn date (d-90 .. d-1)
  b_night_share     share of those purchases made 00:00-04:59
  new_mcc / new_geo first day the cardholder ever used this MCC / merchant state-or-country
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import load_config, path

US_STATES = set(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM "
    "NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY AA AE AP".split()
)
AUTH_ERRORS = ("Bad PIN", "Bad CVV", "Bad Card Number", "Bad Expiration", "Bad Zipcode")


def load_transactions() -> pd.DataFrame:
    t = pd.read_parquet(path("interim_dir") / "raw_transactions.parquet")
    out = pd.DataFrame({
        "txn_id": t.src_row_id.astype("int64"),
        "user_id": t.user.astype(int),
        "card_id": t.card.astype(int),
        "ts": pd.to_datetime(t.year + "-" + t.month.str.zfill(2) + "-" + t.day.str.zfill(2) + " " + t.time),
        "amount": t.amount.str.replace("$", "", regex=False).astype(float).round(2),
        "channel": t.use_chip.str.split(" ").str[0].str.upper(),
        "merchant_state": t.merchant_state,
        "mcc": t.mcc.astype(int),
        "errors": t.errors,
        "is_fraud": t.is_fraud.eq("Yes"),
    })
    out["txn_date"] = out.ts.dt.normalize()
    out["is_foreign"] = out.merchant_state.notna() & ~out.merchant_state.isin(US_STATES)
    out["has_auth_error"] = out.errors.fillna("").str.contains("|".join(AUTH_ERRORS))
    return out.sort_values(["user_id", "card_id", "ts", "txn_id"]).reset_index(drop=True)


def _window_count(keys: np.ndarray, secs: np.ndarray, flag: np.ndarray, width: int) -> np.ndarray:
    """For each row: sum of `flag` over rows with same key and secs in (s-width, s]."""
    out = np.zeros(len(secs), dtype=np.int64)
    # rows are sorted by key then time; process each key's contiguous block
    boundaries = np.flatnonzero(np.diff(keys)) + 1
    starts = np.r_[0, boundaries]
    ends = np.r_[boundaries, len(keys)]
    for a, b in zip(starts, ends):
        s = secs[a:b]
        c = np.r_[0, np.cumsum(flag[a:b])]
        hi = np.searchsorted(s, s, side="right")       # include ties at t
        lo = np.searchsorted(s, s - width, side="right")  # exclude t-width
        out[a:b] = c[hi] - c[lo]
    return out


def build_features(t: pd.DataFrame) -> pd.DataFrame:
    t = t.copy()
    secs = (t.ts.astype("int64") // 10**9).to_numpy()
    card_key = (t.user_id * 100 + t.card_id).to_numpy()
    t["cnt_1h"] = _window_count(card_key, secs, np.ones(len(t), dtype=np.int64), 3600)
    err = t.has_auth_error.to_numpy().astype(np.int64)
    t["err_prior_24h"] = _window_count(card_key, secs, err, 86400) - err
    t["hour"] = t.ts.dt.hour

    # Cardholder daily purchase aggregates -> trailing 90-day baseline (d-90 .. d-1)
    p = t[t.amount > 0]
    daily = (p.assign(sq=p.amount ** 2, night=(p.hour < 5).astype(int))
               .groupby(["user_id", "txn_date"])
               .agg(n=("amount", "size"), s=("amount", "sum"), ss=("sq", "sum"), night=("night", "sum"))
               .reset_index())
    full = []
    for uid, g in daily.groupby("user_id", sort=False):
        g = g.set_index("txn_date").asfreq("D", fill_value=0)
        roll = g[["n", "s", "ss", "night"]].rolling(90, min_periods=1).sum().shift(1)
        roll["user_id"] = uid
        full.append(roll.reset_index())
    base = pd.concat(full, ignore_index=True).rename(
        columns={"n": "b_n", "s": "b_s", "ss": "b_ss", "night": "b_night"})
    t = t.merge(base, on=["user_id", "txn_date"], how="left")
    for c in ("b_n", "b_s", "b_ss", "b_night"):
        t[c] = t[c].fillna(0)
    t["b_avg"] = np.where(t.b_n > 0, t.b_s / t.b_n.replace(0, np.nan), np.nan)
    var = (t.b_ss - t.b_s ** 2 / t.b_n.replace(0, np.nan)) / (t.b_n - 1).replace(0, np.nan)
    t["b_std"] = np.sqrt(var.clip(lower=0))
    t["b_night_share"] = np.where(t.b_n > 0, t.b_night / t.b_n.replace(0, np.nan), np.nan)

    # Novelty: first calendar day the cardholder used this MCC / geography (all loaded history)
    t["new_mcc"] = t.txn_date.eq(t.groupby(["user_id", "mcc"]).txn_date.transform("min"))
    geo = t.merchant_state
    first_geo = t[geo.notna()].groupby(["user_id", "merchant_state"]).txn_date.min().rename("first_geo")
    t = t.merge(first_geo, on=["user_id", "merchant_state"], how="left")
    t["new_geo"] = geo.notna() & t.txn_date.eq(t.first_geo)
    return t.drop(columns=["b_s", "b_ss", "b_night", "first_geo"])


def apply_rules(f: pd.DataFrame, rules: dict | None = None) -> pd.DataFrame:
    """Boolean column per rule + risk score. Uses only behavioural features, never is_fraud."""
    r = rules or load_config()["rules"]
    purchase = f.amount > 0
    out = pd.DataFrame(index=f.index)
    p = r["R01_VELOCITY"]
    out["R01_VELOCITY"] = purchase & (f.cnt_1h >= p["min_txns_1h"])
    p = r["R02_AMOUNT_SPIKE"]
    out["R02_AMOUNT_SPIKE"] = (purchase & (f.b_n >= p["min_history_txns"]) & (f.amount >= p["min_amount"])
                               & (f.amount > f.b_avg * p["multiple_of_avg"])
                               & (f.amount > f.b_avg + p["z_score"] * f.b_std))
    p = r["R03_NEW_MCC"]
    out["R03_NEW_MCC"] = purchase & f.new_mcc & (f.amount >= p["min_amount"])
    p = r["R04_NEW_GEO"]
    out["R04_NEW_GEO"] = purchase & f.new_geo & (f.amount >= p["min_amount"])
    p = r["R05_CNP_HIGH"]
    out["R05_CNP_HIGH"] = purchase & f.channel.eq("ONLINE") & (f.amount >= p["min_amount"])
    p = r["R06_AUTH_ERRORS"]
    out["R06_AUTH_ERRORS"] = purchase & (f.err_prior_24h >= p["min_errors_24h"])
    p = r["R07_ODD_HOUR"]
    out["R07_ODD_HOUR"] = (purchase & (f.hour < p["end_hour"]) & (f.amount >= p["min_amount"])
                           & (f.b_n >= 20) & (f.b_night_share < p["max_night_share"]))
    w = {k: v["weight"] for k, v in r.items() if k.startswith("R0")}
    out["risk_score"] = sum(out[k].astype(int) * w[k] for k in w)
    out["cross_border_bonus"] = np.where(f.is_foreign & out.drop(columns="risk_score").any(axis=1),
                                         r["cross_border_bonus"], 0)
    out["risk_score"] = (out.risk_score + out.cross_border_bonus).clip(upper=100)
    return out


def consolidate_alerts(f: pd.DataFrame, flags: pd.DataFrame, rules: dict, threshold: int,
                       hours: int, start: str) -> pd.DataFrame:
    """Mirror of sql/core/02_core_alerts.sql consolidation: one alert per burst of flags per card."""
    raw = flags.drop(columns=["risk_score", "cross_border_bonus"]).astype(int)
    w = {k: v["weight"] for k, v in rules.items() if k.startswith("R0")}
    score = sum(raw[k] * w[k] for k in w) + flags.cross_border_bonus
    m = (score >= threshold) & (f.ts >= pd.Timestamp(start))
    fl = f.loc[m, ["txn_id", "user_id", "card_id", "ts", "amount", "is_fraud"]].copy()
    fl["score"] = score[m].clip(upper=100)
    order = ["R05_CNP_HIGH", "R02_AMOUNT_SPIKE", "R04_NEW_GEO", "R03_NEW_MCC",
             "R01_VELOCITY", "R06_AUTH_ERRORS", "R07_ODD_HOUR"]
    fl["primary_rule"] = raw.loc[m, order].idxmax(axis=1)
    fl = fl.sort_values(["user_id", "card_id", "ts", "txn_id"])
    gap = fl.groupby(["user_id", "card_id"]).ts.diff().dt.total_seconds()
    new = gap.isna() | (gap > hours * 3600)
    return fl[new].reset_index(drop=True)


def score_alerts(alerts: pd.DataFrame, f: pd.DataFrame, window_h: int) -> pd.Series:
    """True positive if the card has a fraud-labelled txn in [alert_ts, alert_ts + window]."""
    fr = f.loc[f.is_fraud, ["user_id", "card_id", "ts"]]
    j = alerts[["user_id", "card_id", "ts"]].reset_index().merge(fr, on=["user_id", "card_id"], suffixes=("", "_f"))
    j = j[(j.ts_f >= j.ts) & (j.ts_f <= j.ts + pd.Timedelta(hours=window_h))]
    return alerts.index.isin(j["index"].unique())
