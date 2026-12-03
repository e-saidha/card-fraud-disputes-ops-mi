"""Step 1 - ingest: slice the 2.3 GB Kaggle file locally, profile it, load the raw layer.

* The full TabFormer file (24.4M rows, 1991-2020) is read in 2M-row chunks and only
  the configured date window is kept, so BigQuery stays well inside the free tier.
* The raw layer is loaded *as text* (exactly as the source spells it, "$" signs and
  all). Typing and cleaning happen in SQL in the staging layer, where it is auditable.
* A profile (row counts, fraud rate, date range, nulls, amount totals) is saved to
  data/profile/source_profile.json. The controls reconcile BigQuery back to it.
"""
from __future__ import annotations

import json
import logging
from datetime import date

import pandas as pd

from . import bq
from .config import load_config, path

log = logging.getLogger(__name__)

RENAME = {
    "User": "user", "Card": "card", "Year": "year", "Month": "month", "Day": "day",
    "Time": "time", "Amount": "amount", "Use Chip": "use_chip",
    "Merchant Name": "merchant_name", "Merchant City": "merchant_city",
    "Merchant State": "merchant_state", "Zip": "zip", "MCC": "mcc",
    "Errors?": "errors", "Is Fraud?": "is_fraud",
}


def _amount(s: pd.Series) -> pd.Series:
    """'$-77.00' -> -77.00 (used only for the profile; staging re-parses in SQL)."""
    return pd.to_numeric(s.str.replace("$", "", regex=False), errors="coerce")


def slice_and_profile() -> dict:
    cfg = load_config()["data"]
    raw_dir, interim = path("raw_dir"), path("interim_dir")
    interim.mkdir(parents=True, exist_ok=True)
    start = date.fromisoformat(str(cfg["slice_start"]))
    end = date.fromisoformat(str(cfg["slice_end"]))

    src = raw_dir / cfg["files"]["transactions"]
    if not src.exists():
        raise SystemExit(f"{src} not found - run `python scripts/download_data.py` first.")

    kept, full_rows, offset = [], 0, 0
    log.info("Slicing %s to %s .. %s (chunked)", src.name, start, end)
    for chunk in pd.read_csv(src, dtype=str, keep_default_na=False, na_values=[""],
                             chunksize=2_000_000):
        chunk = chunk.rename(columns=RENAME)
        # Stable surrogate key: the 1-based data-row number in the source file.
        chunk.insert(0, "src_row_id", range(offset + 1, offset + len(chunk) + 1))
        offset += len(chunk)
        full_rows += len(chunk)
        d = pd.to_datetime(dict(year=chunk.year.astype(int), month=chunk.month.astype(int),
                                day=chunk.day.astype(int)))
        mask = (d.dt.date >= start) & (d.dt.date <= end)
        if mask.any():
            kept.append(chunk[mask])
    tx = pd.concat(kept, ignore_index=True)
    tx.to_parquet(interim / "raw_transactions.parquet", index=False)

    amt = _amount(tx.amount)
    dt = pd.to_datetime(dict(year=tx.year.astype(int), month=tx.month.astype(int), day=tx.day.astype(int)))
    profile = {
        "source_file": src.name,
        "source_rows_full_file": int(full_rows),
        "slice_start": str(start), "slice_end": str(end),
        "slice_rows": int(len(tx)),
        "slice_min_date": str(dt.min().date()), "slice_max_date": str(dt.max().date()),
        "slice_users": int(tx.user.nunique()),
        "slice_cards": int(tx[["user", "card"]].drop_duplicates().shape[0]),
        "fraud_rows": int((tx.is_fraud == "Yes").sum()),
        "fraud_rate_bps": round((tx.is_fraud == "Yes").mean() * 1e4, 2),
        "amount_sum": round(float(amt.sum()), 2),
        "amount_sum_positive": round(float(amt[amt > 0].sum()), 2),
        "refund_rows": int((amt < 0).sum()),
        "fraud_amount_sum": round(float(amt[tx.is_fraud == "Yes"].sum()), 2),
        "nulls": {c: int(v) for c, v in tx.isna().sum().items()},
        "rows_by_year": {str(k): int(v) for k, v in tx.year.value_counts().sort_index().items()},
        "fraud_by_year": {str(k): int(v) for k, v in tx[tx.is_fraud == "Yes"].year.value_counts().sort_index().items()},
        "channel_mix": {k: int(v) for k, v in tx.use_chip.value_counts().items()},
        "rows_with_errors": int(tx.errors.notna().sum()),
    }

    for name in ("cards", "users"):
        df = pd.read_csv(raw_dir / cfg["files"][name], dtype=str, keep_default_na=False, na_values=[""])
        df.columns = [c.strip().lower().replace(" ", "_").replace("-", "").replace("__", "_") for c in df.columns]
        if name == "users":
            df.insert(0, "user_id", range(len(df)))   # row order == User id in transactions
            df = df.drop(columns=["person", "address", "apartment"])  # drop direct identifiers
        else:
            df = df.drop(columns=["card_number", "cvv"])  # never move PAN/CVV, even synthetic
        df.to_parquet(interim / f"raw_{name}.parquet", index=False)
        profile[f"{name}_rows"] = int(len(df))
        if name == "cards":
            profile["card_type_mix"] = {k: int(v) for k, v in df.card_type.value_counts().items()}

    out = path("profile_file")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    log.info("Profile: %s rows kept of %s; fraud %s (%s bps)", f"{len(tx):,}", f"{full_rows:,}",
             profile["fraud_rows"], profile["fraud_rate_bps"])
    return profile


def load_raw() -> None:
    """Load the three raw parquet files into the raw dataset (load jobs, WRITE_TRUNCATE)."""
    interim = path("interim_dir")
    for name in ("transactions", "cards", "users"):
        bq.load_parquet(interim / f"raw_{name}.parquet", f"{{raw}}.raw_{name}")
    # The profile itself is loaded too, so controls can be evidenced inside the warehouse.
    prof = json.loads(path("profile_file").read_text())
    flat = pd.DataFrame([{"metric": k, "value": str(v)} for k, v in prof.items() if not isinstance(v, dict)])
    bq.load_df(flat, "{raw}.source_profile")
