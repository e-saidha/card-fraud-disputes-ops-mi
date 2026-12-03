"""SIMULATED operations layer: alert queue -> cases -> card blocks -> fraud claims & disputes.

What is REAL vs SIMULATED
  REAL (from the TabFormer data): every transaction, its amount and timestamp, which
      transactions are fraud, which alerts the rules raised, and therefore which fraud
      transactions happened on a card *after* an alert but *before* the card was blocked.
  SIMULATED (config.yaml > simulation, fixed seed): analyst shifts and handling times,
      queue order, customer contact, customer reporting lags, non-fraud dispute
      reasons/outcomes, investigation and acknowledgement times, recoveries.

Design choices
  * Common random numbers: each alert's handling time and each card's reporting lag are
    drawn once, so FIFO vs. risk-prioritised queues differ ONLY in the order of work.
  * A confirmed-fraud case blocks the card when it is closed. Later fraud on that card
    is "prevented"; fraud between the alert and the block is the preventable loss that
    queue speed and order control.
  * Fraud the rules missed is reported by the customer after a lag; the card is
    blocked at that point.
"""
from __future__ import annotations

import heapq
import logging
from collections import deque
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import bq
from .config import load_config

log = logging.getLogger(__name__)

# Which dispute reasons start a REGULATORY clock (see README "Regulatory timelines").
#   Reg Z 1026.13(a): unauthorized use (a)(1); goods not accepted / not delivered (a)(3);
#     duplicate and incorrect-amount charges are treated as billing errors (assumption).
#     Quality disputes on accepted goods are excluded (Comment 13(a)(3)-1.ii).
#   Reg E 1005.11(a): unauthorized EFT (a)(1)(i); incorrect EFT (a)(1)(ii). Merchant
#     disputes (goods not received, not as described) are not Reg E errors.
REG_REASONS = {
    "REG_Z": {"FRAUD", "GOODS_NOT_RECEIVED", "DUPLICATE_CHARGE", "AMOUNT_DIFFERS"},
    "REG_E": {"FRAUD", "DUPLICATE_CHARGE", "AMOUNT_DIFFERS"},
}
INTERNAL_TARGET_DAYS = 45   # SIMULATED policy target for disputes with no regulatory clock


# --------------------------------------------------------------------------- inputs
def load_inputs() -> dict[str, pd.DataFrame]:
    cfg = load_config()
    rate = cfg["simulation"]["disputes"]["rate_per_10k_purchases"]
    seed = cfg["simulation"]["seed"]
    alerts = bq.query_df("""
        SELECT a.alert_id, a.card_key, a.txn_id, a.alert_ts, a.amount, a.risk_score, a.primary_rule,
               a.rules_fired, a.n_flagged_txns, a.flagged_amount,
               o.is_true_positive, h.tuning_hit_rate
        FROM {core}.core_alerts a
        JOIN {core}.core_alert_outcomes o USING (alert_id)
        LEFT JOIN {core}.core_rule_hit_rates h USING (primary_rule)""")
    fraud = bq.query_df("""
        SELECT txn_id, card_key, txn_ts, CAST(amount AS FLOAT64) AS amount
        FROM {core}.core_transactions WHERE is_fraud AND txn_date >= '{alert_start}'
        ORDER BY txn_id""",
        {"alert_start": cfg["data"]["alert_start"]})
    cards = bq.query_df("SELECT card_key, card_type, reg_regime, statement_close_day FROM {staging}.stg_cards ORDER BY card_key")
    # Deterministic hash sample of genuine purchases that become customer disputes
    cand = bq.query_df("""
        SELECT txn_id, card_key, txn_ts, CAST(amount AS FLOAT64) AS amount, channel, mcc
        FROM {core}.core_transactions
        WHERE NOT is_fraud AND amount >= {min_amt} AND txn_date >= '{alert_start}'
          AND MOD(ABS(FARM_FINGERPRINT(CONCAT(CAST(txn_id AS STRING), '-{seed}'))), 100000) < {cut}
        ORDER BY txn_id""",
        {"alert_start": cfg["data"]["alert_start"], "seed": seed,
         "min_amt": cfg["simulation"]["disputes"]["min_amount"], "cut": int(rate * 10)})
    for df in (alerts, fraud, cand):
        for c in df.columns:
            if c.endswith("_ts"):
                df[c] = pd.to_datetime(df[c])
    alerts["amount"] = alerts.amount.astype(float)
    alerts["flagged_amount"] = alerts.flagged_amount.astype(float)
    # Expected loss used for risk-based prioritisation: amount x the primary rule's
    # hit rate in the TUNING year (2018) - no look-ahead into the reporting year.
    alerts["expected_loss"] = alerts.amount * alerts.tuning_hit_rate.fillna(0)
    # BigQuery returns rows in no guaranteed order: everything is ORDER BY'd so seeded draws are reproducible
    return {"alerts": alerts.sort_values(["alert_ts", "alert_id"]).reset_index(drop=True),
            "fraud": fraud, "cards": cards, "dispute_candidates": cand}


def _lognormal(rng, mean, sd, size):
    """Lognormal with the given arithmetic mean/sd."""
    sigma2 = np.log(1 + (sd / mean) ** 2)
    return rng.lognormal(np.log(mean) - sigma2 / 2, np.sqrt(sigma2), size)


def draw_random_inputs(inp: dict, seed: int | None = None) -> dict:
    """Draw every random quantity ONCE (common random numbers across scenarios)."""
    cfg = load_config()["simulation"]
    rng = np.random.default_rng(seed if seed is not None else cfg["seed"])
    a = inp["alerts"]
    hm = cfg["alert_queue"]["handling_minutes"]
    fp = _lognormal(rng, hm["false_positive"]["mean"], hm["false_positive"]["sd"], len(a))
    tp = _lognormal(rng, hm["confirmed_fraud"]["mean"], hm["confirmed_fraud"]["sd"], len(a))
    handling = np.where(a.is_true_positive, tp, fp)
    reached = rng.random(len(a)) < cfg["customer_contact"]["reach_rate"]

    # Customer reporting lag for every fraud card (from its first fraud transaction)
    first = inp["fraud"].groupby("card_key").txn_ts.min().sort_index()
    lag = cfg["fraud_claims"]["report_lag_days"]
    lag_days = rng.lognormal(np.log(lag["median"]), lag["sigma"], len(first))
    customer_claim_ts = (first + pd.to_timedelta(lag_days, unit="D")).rename("customer_claim_ts")
    return {"handling_min": pd.Series(handling, index=a.alert_id),
            "contact_reached": pd.Series(reached, index=a.alert_id),
            "customer_claim_ts": customer_claim_ts,
            "rng": rng}


# --------------------------------------------------------------------------- queue
@dataclass
class Staffing:
    """Analysts on each shift. Overrides config for capacity scenarios."""
    shifts: dict  # name -> {start, end, weekday, weekend}

    @classmethod
    def from_config(cls) -> "Staffing":
        return cls(shifts=load_config()["simulation"]["alert_queue"]["shifts"])

    def analyst_shifts(self, first_day: pd.Timestamp, last_day: pd.Timestamp) -> list[tuple]:
        out = []
        for day in pd.date_range(first_day.normalize(), last_day.normalize(), freq="D"):
            weekend = day.dayofweek >= 5
            for name, s in self.shifts.items():
                n = s["weekend"] if weekend else s["weekday"]
                start = day + pd.Timedelta(hours=s["start"])
                end = day + pd.Timedelta(hours=s["end"])
                if s["end"] <= s["start"]:      # overnight shift
                    end += pd.Timedelta(days=1)
                for k in range(n):
                    out.append((start, end, f"{name}-{k + 1}"))
        return out


def simulate_queue(inp: dict, rnd: dict, discipline: str = "FIFO",
                   staffing: Staffing | None = None) -> pd.DataFrame:
    """Discrete-event simulation of the alert work queue.

    discipline: FIFO        oldest first (current process)
                RISK        highest expected loss first (amount x rule hit rate), then oldest
                RISK_AGEING RISK, but alerts within `ageing_guard_hours` of SLA breach jump the queue
    Returns one case per alert with pick-up/close times, status and disposition.
    """
    cfg = load_config()["simulation"]["alert_queue"]
    staffing = staffing or Staffing.from_config()
    a = inp["alerts"]
    n = len(a)
    created = a.alert_ts.to_numpy()
    cards = a.card_key.to_numpy()
    tp = a.is_true_positive.to_numpy()
    eloss = a.expected_loss.to_numpy()
    handling = rnd["handling_min"].to_numpy() / cfg["productive_share"]
    claim_ts = rnd["customer_claim_ts"].to_dict()

    picked = np.full(n, np.datetime64("NaT"), dtype="datetime64[ns]")
    closed = picked.copy()
    status = np.empty(n, dtype=object)
    analyst = np.empty(n, dtype=object)
    bank_block: dict[str, np.datetime64] = {}

    def blocked_at(card, t):
        """Who had blocked the card by time t (bank case or customer claim), if anyone."""
        b = bank_block.get(card)
        c = claim_ts.get(card)
        if b is not None and b <= t:
            return "AUTO_CLOSED_CARD_BLOCKED"
        if c is not None and np.datetime64(c) <= t:
            return "AUTO_CLOSED_CUSTOMER_REPORTED"
        return None

    shifts = staffing.analyst_shifts(pd.Timestamp(created.min()), pd.Timestamp(created.max()) + pd.Timedelta(days=7))
    free = [(np.datetime64(s), np.datetime64(e), name) for s, e, name in shifts]
    heapq.heapify(free)
    # Open alerts are held twice - oldest-first (deque) and highest-expected-loss-first
    # (heap) - with lazy deletion, so every discipline picks in O(log n) even when a
    # backlog of thousands builds up.
    fifo: deque[int] = deque()
    risk: list[tuple] = []
    taken: set[int] = set()
    nxt = 0                    # next alert (by creation time) not yet in the queue
    sla = np.timedelta64(cfg["sla_hours"], "h")
    guard = sla - np.timedelta64(cfg["ageing_guard_hours"], "h")

    def push(i: int) -> None:
        fifo.append(i)
        heapq.heappush(risk, (-eloss[i], created[i], i))

    def oldest() -> int:
        while fifo[0] in taken:
            fifo.popleft()
        return fifo[0]

    def riskiest() -> int:
        while risk[0][-1] in taken:
            heapq.heappop(risk)
        return risk[0][-1]

    def pick(t) -> int:
        """Choose the next alert according to the queue discipline."""
        if discipline == "FIFO":
            return oldest()
        if discipline == "RISK_AGEING" and t - created[oldest()] >= guard:
            return oldest()        # an alert about to breach (or breached) jumps the queue
        return riskiest()

    open_count = 0
    while free and (nxt < n or open_count):
        t, end, name = heapq.heappop(free)
        if t >= end:
            continue
        while nxt < n and created[nxt] <= t:       # alerts that have arrived by time t
            auto = blocked_at(cards[nxt], created[nxt])
            if auto:                                # card already blocked: closed on arrival
                picked[nxt] = closed[nxt] = created[nxt]
                status[nxt], analyst[nxt] = auto, "SYSTEM"
            else:
                push(nxt)
                open_count += 1
            nxt += 1
        if not open_count:                          # idle until next alert, if within shift
            if nxt < n and created[nxt] < end:
                heapq.heappush(free, (created[nxt], end, name))
            continue
        i = pick(t)
        taken.add(i)
        open_count -= 1
        auto = blocked_at(cards[i], t)
        if auto:                                    # card blocked while queued: system closes it
            picked[i] = closed[i] = t
            status[i], analyst[i] = auto, "SYSTEM"
            heapq.heappush(free, (t, end, name))
            continue
        done = t + np.timedelta64(int(round(handling[i] * 60)), "s")
        picked[i], closed[i], status[i], analyst[i] = t, done, "WORKED", name
        if tp[i]:
            bank_block.setdefault(cards[i], done)
        heapq.heappush(free, (done, end, name))

    cases = pd.DataFrame({
        "case_id": "C" + a.alert_id.str[1:],
        "alert_id": a.alert_id, "card_key": a.card_key, "created_ts": a.alert_ts,
        "picked_ts": picked, "closed_ts": closed, "status": status, "analyst_id": analyst,
        "queue_discipline": discipline,
    })
    cases["status"] = cases.status.fillna("OPEN")
    cases["disposition"] = np.select(
        [cases.status.ne("WORKED"), a.is_true_positive.to_numpy()],
        [cases.status.map({"AUTO_CLOSED_CARD_BLOCKED": "DUPLICATE_CARD_BLOCKED",
                           "AUTO_CLOSED_CUSTOMER_REPORTED": "CUSTOMER_REPORTED_FIRST",
                           "OPEN": None}).fillna("PENDING"), "CONFIRMED_FRAUD"],
        "FALSE_POSITIVE")
    cases["handling_minutes"] = np.where(cases.status.eq("WORKED"), rnd["handling_min"].to_numpy(), 0.0).round(1)
    cases["sla_due_ts"] = cases.created_ts + pd.Timedelta(hours=cfg["sla_hours"])
    cases["within_sla"] = cases.closed_ts.notna() & (cases.closed_ts <= cases.sla_due_ts)
    cases["wait_hours"] = ((cases.picked_ts - cases.created_ts).dt.total_seconds() / 3600).round(3)
    cases["customer_contacted"] = cases.disposition.eq("CONFIRMED_FRAUD") & rnd["contact_reached"].to_numpy()
    cases.attrs["bank_block"] = bank_block
    return cases


# --------------------------------------------------------------------------- fraud outcomes
def fraud_outcomes(inp: dict, rnd: dict, cases: pd.DataFrame) -> pd.DataFrame:
    """Classify every REAL fraud transaction by what the (simulated) process did about it."""
    f = inp["fraud"].copy()
    bank = pd.Series(cases.attrs["bank_block"], name="bank_block_ts", dtype="datetime64[ns]")
    f = f.join(bank, on="card_key").join(rnd["customer_claim_ts"], on="card_key")
    # first true-positive alert on the card (for the exposure window)
    a = inp["alerts"]
    first_tp = a[a.is_true_positive].groupby("card_key").alert_ts.min().rename("first_tp_alert_ts")
    f = f.join(first_tp, on="card_key")
    bank_first = f.bank_block_ts.notna() & (f.customer_claim_ts.isna() | (f.bank_block_ts <= f.customer_claim_ts))
    f["detected_by"] = np.where(bank_first, "BANK", "CUSTOMER")
    f["block_ts"] = f.bank_block_ts.where(bank_first, f.customer_claim_ts)
    f["outcome"] = np.select(
        [f.txn_ts > f.block_ts, bank_first],
        ["PREVENTED", "LOSS_BANK_DETECTED"], "LOSS_CUSTOMER_REPORTED")
    # Exposure window: after the bank's first true-positive alert, before the block.
    f["in_exposure_window"] = (bank_first & f.first_tp_alert_ts.notna()
                               & (f.txn_ts > f.first_tp_alert_ts) & (f.txn_ts <= f.block_ts))
    return f


# --------------------------------------------------------------------------- disputes
def _add_business_days(dates: pd.Series, n) -> pd.Series:
    d = np.busday_offset(dates.values.astype("datetime64[D]"), n, roll="forward")
    return pd.Series(pd.to_datetime(d), index=dates.index)


def _statement_after(dates: pd.Series, close_day: pd.Series) -> pd.Series:
    """First statement closing date on/after each date for the card's closing day."""
    this_month = pd.to_datetime(dict(year=dates.dt.year, month=dates.dt.month, day=close_day))
    return this_month.where(dates.dt.normalize() <= this_month, this_month + pd.DateOffset(months=1))


def build_disputes(inp: dict, rnd: dict, fraud: pd.DataFrame) -> pd.DataFrame:
    cfg = load_config()
    sim, reg = cfg["simulation"], cfg["regulatory"]
    rng = np.random.default_rng(sim["seed"] + 1)
    cards = inp["cards"].set_index("card_key")

    # 1) Fraud claims: one per card with unprevented fraud. Bank-detected: the customer
    #    confirms the claim on contact (= block time). Customer-reported: at the claim time.
    lost = fraud[fraud.outcome != "PREVENTED"]
    fc = lost.groupby("card_key").agg(anchor_txn_id=("txn_id", "min"), first_txn_ts=("txn_ts", "min"),
                                      disputed_amount=("amount", "sum"), n_txns=("txn_id", "size"),
                                      detected_by=("detected_by", "first"), block_ts=("block_ts", "first"))
    fc = fc.reset_index()
    fc["dispute_type"] = "FRAUD"
    fc["reason"] = np.where(fc.detected_by == "BANK", "FRAUD_BANK_DETECTED", "FRAUD_CUSTOMER_REPORTED")
    fc["received_ts"] = fc.block_ts
    fc["customer_wins"] = True
    fc["credit_amount"] = fc.disputed_amount
    fc["recovered"] = rng.random(len(fc)) < sim["fraud_claims"]["recovery_rate"]

    # 2) Non-fraud disputes on a deterministic sample of genuine purchases
    d = inp["dispute_candidates"].copy()
    reasons = sim["disputes"]["reasons"]
    names = list(reasons)
    d["reason"] = rng.choice(names, size=len(d), p=[reasons[r][0] for r in names])
    lag = sim["disputes"]["report_lag_days"]
    d["received_ts"] = d.txn_ts + pd.to_timedelta(rng.lognormal(np.log(lag["median"]), lag["sigma"], len(d)), unit="D")
    d["customer_wins"] = rng.random(len(d)) < d.reason.map({r: reasons[r][1] for r in names})
    partial = d.reason.eq("AMOUNT_DIFFERS")
    d["credit_amount"] = np.where(d.customer_wins, np.where(partial, (d.amount * 0.3).round(2), d.amount), 0.0)
    d["recovered"] = d.customer_wins & (rng.random(len(d)) < sim["disputes"]["merchant_recovery_rate"])
    d = d.rename(columns={"txn_id": "anchor_txn_id", "amount": "disputed_amount", "txn_ts": "first_txn_ts"})
    d["dispute_type"] = "NON_FRAUD"
    d["n_txns"] = 1
    d["detected_by"] = "CUSTOMER"

    cols = ["card_key", "anchor_txn_id", "first_txn_ts", "dispute_type", "reason", "detected_by",
            "received_ts", "n_txns", "disputed_amount", "customer_wins", "credit_amount", "recovered"]
    x = pd.concat([fc[cols], d[cols]], ignore_index=True).sort_values(["received_ts", "anchor_txn_id"])
    x = x.join(cards[["card_type", "reg_regime", "statement_close_day"]], on="card_key").reset_index(drop=True)
    x.insert(0, "dispute_id", [f"D{i:06d}" for i in range(1, len(x) + 1)])
    x["received_date"] = x.received_ts.dt.normalize()
    x["reason_group"] = np.where(x.dispute_type == "FRAUD", "FRAUD", x.reason)
    x["regulatory_clock"] = [
        reg_r if (rg in REG_REASONS[reg_r]) else "INTERNAL"
        for reg_r, rg in zip(x.reg_regime, x.reason_group)]

    # Notice window: was the claim received within 60 days of the first statement showing it?
    stmt = _statement_after(x.first_txn_ts, x.statement_close_day)
    x["notice_deadline"] = stmt + pd.Timedelta(days=reg["reg_z"]["notice_window_days"])
    x["late_notice"] = x.received_date > x.notice_deadline

    # Simulated handling times
    n = len(x)
    ack = rng.lognormal(np.log(sim["disputes"]["ack_days"]["median"]), sim["disputes"]["ack_days"]["sigma"], n)
    rf, rn = sim["disputes"]["resolve_days"]["fraud"], sim["disputes"]["resolve_days"]["non_fraud"]
    res = np.where(x.dispute_type == "FRAUD",
                   rng.lognormal(np.log(rf["median"]), rf["sigma"], n),
                   rng.lognormal(np.log(rn["median"]), rn["sigma"], n))
    pc = sim["disputes"]["provisional_credit_days"]
    pc_bd = np.ceil(rng.lognormal(np.log(pc["median"]), pc["sigma"], n)).astype(int)
    x["ack_date"] = x.received_date + pd.to_timedelta(np.ceil(ack), unit="D")
    x["resolved_date"] = x.received_date + pd.to_timedelta(np.ceil(res), unit="D")
    x["days_to_resolve"] = (x.resolved_date - x.received_date).dt.days

    # Regulatory deadlines
    z = x.regulatory_clock.eq("REG_Z")
    e = x.regulatory_clock.eq("REG_E")
    # Reg Z (c)(2): two complete billing cycles after receipt, capped at 90 days
    cycle_end = _statement_after(x.received_date, x.statement_close_day)
    two_cycles = cycle_end + pd.DateOffset(months=reg["reg_z"]["resolve_billing_cycles"])
    cap = x.received_date + pd.Timedelta(days=reg["reg_z"]["resolve_cap_days"])
    z_due = two_cycles.where(two_cycles <= cap, cap)
    # Reg E (c)(1)/(c)(2): 10 business days, or 45 days with provisional credit in 10 business days
    e_10bd = _add_business_days(x.received_date, reg["reg_e"]["investigate_business_days"])
    e_ext = x.received_date + pd.Timedelta(days=reg["reg_e"]["extended_days"])
    needs_pc = e & (x.resolved_date > e_10bd)
    x["provisional_credit_date"] = pd.NaT
    x.loc[needs_pc, "provisional_credit_date"] = _add_business_days(x.received_date[needs_pc], pc_bd[needs_pc.to_numpy()])
    internal_due = x.received_date + pd.Timedelta(days=INTERNAL_TARGET_DAYS)
    x["deadline_date"] = np.select([z, e & ~needs_pc, e], [z_due, e_10bd, e_ext], internal_due)
    x["deadline_date"] = pd.to_datetime(x.deadline_date)
    x["ack_due_date"] = pd.NaT
    x.loc[z, "ack_due_date"] = x.received_date[z] + pd.Timedelta(days=reg["reg_z"]["ack_days"])
    ack_ok = ~z | (x.ack_date <= x.ack_due_date) | (x.resolved_date <= x.ack_due_date)   # (c)(1) exception
    pc_ok = ~needs_pc | (x.provisional_credit_date <= e_10bd)
    x["within_deadline"] = (x.resolved_date <= x.deadline_date) & ack_ok & pc_ok
    x["breach_reason"] = np.select(
        [x.resolved_date > x.deadline_date, ~ack_ok, ~pc_ok], ["LATE_RESOLUTION", "LATE_ACK", "LATE_PROVISIONAL_CREDIT"], None)

    # Money: credited to customer, recovered (chargeback), written off
    x["recovered_amount"] = np.where(x.recovered, x.credit_amount, 0.0).round(2)
    x["write_off_amount"] = (x.credit_amount - x.recovered_amount).round(2)
    x["credit_amount"] = x.credit_amount.round(2)
    x["disputed_amount"] = x.disputed_amount.round(2)
    return x.drop(columns=["recovered", "statement_close_day", "first_txn_ts"])


def capacity_daily(inp: dict, rnd: dict, cases: pd.DataFrame, staffing: Staffing | None = None) -> pd.DataFrame:
    """Analyst hours supplied vs. hours of alert work arriving, per day."""
    cfg = load_config()["simulation"]["alert_queue"]
    staffing = staffing or Staffing.from_config()
    a = inp["alerts"]
    sh = pd.DataFrame(staffing.analyst_shifts(a.alert_ts.min(), a.alert_ts.max()), columns=["start", "end", "analyst"])
    sh["date"] = sh.start.dt.normalize()
    sh["hours"] = (sh.end - sh.start).dt.total_seconds() / 3600
    supply = sh.groupby("date").agg(analysts_on_shift=("analyst", "size"), scheduled_hours=("hours", "sum"))
    supply["productive_hours"] = supply.scheduled_hours * cfg["productive_share"]
    c = cases.assign(date=cases.created_ts.dt.normalize(),
                     demand_h=cases.alert_id.map(rnd["handling_min"]) / 60 * cases.status.eq("WORKED"))
    demand = c.groupby("date").agg(alerts_created=("case_id", "size"), demand_hours=("demand_h", "sum"))
    out = supply.join(demand, how="left").fillna({"alerts_created": 0, "demand_hours": 0}).reset_index()
    out["utilisation"] = (out.demand_hours / out.productive_hours).round(3)
    return out


# --------------------------------------------------------------------------- orchestration
def run(load: bool = True) -> dict[str, pd.DataFrame]:
    inp = load_inputs()
    rnd = draw_random_inputs(inp)
    cases = simulate_queue(inp, rnd, "FIFO")
    fraud = fraud_outcomes(inp, rnd, cases)
    disputes = build_disputes(inp, rnd, fraud)
    cap = capacity_daily(inp, rnd, cases)
    log.info("Simulated %s cases, %s disputes", f"{len(cases):,}", f"{len(disputes):,}")
    if load:
        bq.load_df(cases.drop(columns=["queue_discipline"]), "{core}.core_cases")
        bq.load_df(fraud.drop(columns=["first_tp_alert_ts"]), "{core}.core_fraud_outcomes")
        bq.load_df(disputes, "{core}.core_disputes")
        bq.load_df(cap, "{core}.core_capacity_daily")
    return {"inputs": inp, "random": rnd, "cases": cases, "fraud": fraud, "disputes": disputes, "capacity": cap}
