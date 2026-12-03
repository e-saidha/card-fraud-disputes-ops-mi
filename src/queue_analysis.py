"""Improvement analysis: FIFO vs. risk-prioritised queueing, and a capacity view.

Measured on the REPORTING year (2019). All scenarios share the same random draws
(handling times, customer lags), so differences come only from queue order / staffing.

  * Preventable loss (REAL transactions, SIMULATED timing): fraud transactions on the
    same card AFTER the bank's first true-positive alert and BEFORE the card was blocked.
  * SLA: alert closed within `sla_hours` of being raised.
  * Capacity: smallest roster that reaches 95% SLA.

    python -m src.queue_analysis      (after the pipeline has built core tables)
"""
from __future__ import annotations

import copy
import logging

import pandas as pd

from . import bq
from . import simulate as S
from .config import DOCS, load_config, path

log = logging.getLogger(__name__)

# Rosters to test: analysts per shift as (weekday, weekend). Hours as in config.
ROSTERS = {
    "R0 current (early 1/1, late 1/0)":           {"early": (1, 1), "late": (1, 0)},
    "R1 + weekend late shift":                    {"early": (1, 1), "late": (1, 1)},
    "R2 + 2nd weekday early analyst":             {"early": (2, 1), "late": (1, 1)},
    "R3 2 per shift weekdays, 1 weekends":        {"early": (2, 1), "late": (2, 1)},
    "R4 R1 + night shift 23-07 (1/1)":            {"early": (1, 1), "late": (1, 1), "night": (1, 1)},
    "R5 R2 + night shift 23-07 (1/1)":            {"early": (2, 1), "late": (1, 1), "night": (1, 1)},
    "R6 2 per shift every day + night (1/1)":     {"early": (2, 2), "late": (2, 2), "night": (1, 1)},
}


def roster(spec: dict) -> S.Staffing:
    base = copy.deepcopy(load_config()["simulation"]["alert_queue"]["shifts"])
    base["night"] = {"start": 23, "end": 7, "weekday": 0, "weekend": 0}
    for name, (wd, we) in spec.items():
        base[name]["weekday"], base[name]["weekend"] = wd, we
    return S.Staffing(shifts={k: v for k, v in base.items() if v["weekday"] or v["weekend"]})


def measure(inp, rnd, discipline: str, staffing: S.Staffing, year: int) -> dict:
    c = S.simulate_queue(inp, rnd, discipline, staffing)
    f = S.fraud_outcomes(inp, rnd, c)
    cap = S.capacity_daily(inp, rnd, c, staffing)
    cap = cap[cap.date.dt.year == year]
    c, f = c[c.created_ts.dt.year == year], f[f.txn_ts.dt.year == year]
    worked = c[c.status == "WORKED"]
    tp = c[c.disposition == "CONFIRMED_FRAUD"]
    expo = f[f.in_exposure_window]
    shifts_per_week = sum(s["weekday"] * 5 + s["weekend"] * 2 for s in staffing.shifts.values())
    return {
        "discipline": discipline,
        "alerts": len(c),
        "pct_within_sla": round(c.within_sla.mean() * 100, 1),
        "sla_breaches": int((~c.within_sla).sum()),
        "confirmed_fraud_pct_within_sla": round(tp.within_sla.mean() * 100, 1),
        "median_wait_h": round(worked.wait_hours.median(), 2),
        "p95_wait_h": round(worked.wait_hours.quantile(0.95), 1),
        "confirmed_fraud_median_wait_h": round(tp.wait_hours.median(), 2),
        "preventable_loss_usd": round(expo.amount.sum(), 2),
        "preventable_loss_txns": len(expo),
        "total_fraud_loss_usd": round(f[f.outcome != "PREVENTED"].amount.sum(), 2),
        "analyst_shifts_per_week": shifts_per_week,
        "fte": round(shifts_per_week / 5, 1),
        "mean_utilisation_pct": round(cap.utilisation.mean() * 100, 1),
    }


def run() -> dict[str, pd.DataFrame]:
    cfg = load_config()
    year = cfg["data"]["reporting_year"]
    inp = S.load_inputs()
    rnd = S.draw_random_inputs(inp)
    current = roster(ROSTERS["R0 current (early 1/1, late 1/0)"])

    disc = pd.DataFrame([measure(inp, rnd, d, current, year) for d in ("FIFO", "RISK", "RISK_AGEING")])
    rows = []
    for name, spec in ROSTERS.items():
        for d in ("FIFO", "RISK"):
            rows.append({"roster": name, **measure(inp, rnd, d, roster(spec), year)})
    cap = pd.DataFrame(rows)

    out = path("tableau_dir")
    out.mkdir(parents=True, exist_ok=True)
    disc.to_csv(out / "queue_discipline_comparison.csv", index=False)
    cap.to_csv(out / "capacity_scenarios.csv", index=False)
    bq.load_df(disc, "{mart}.mart_queue_discipline")
    bq.load_df(cap, "{mart}.mart_capacity_scenarios")
    write_markdown(disc, cap, year)
    return {"discipline": disc, "capacity": cap}


def write_markdown(disc: pd.DataFrame, cap: pd.DataFrame, year: int) -> None:
    f, r = disc.set_index("discipline").loc["FIFO"], disc.set_index("discipline").loc["RISK"]
    hit95 = cap[cap.pct_within_sla >= 95].sort_values(["fte", "pct_within_sla"], ascending=[True, False])
    best = hit95.iloc[0] if len(hit95) else None
    cols = ["roster", "discipline", "fte", "pct_within_sla", "confirmed_fraud_median_wait_h", "p95_wait_h",
            "preventable_loss_usd", "mean_utilisation_pct"]
    md = [
        "# Queue improvement analysis (Lean) - FIFO vs. risk-prioritised", "",
        f"Reporting year **{year}**, generated by `python -m src.queue_analysis`. "
        "Alert volumes, amounts and fraud transactions are REAL (TabFormer); analyst timing is SIMULATED. "
        "Every scenario reuses the same simulated handling times, so only queue order / roster changes.", "",
        "## 1. Queue discipline on the current roster", "",
        disc.to_markdown(index=False), "",
        "* **FIFO** = oldest alert first (current process).",
        "* **RISK** = highest expected loss first; expected loss = alert amount x the primary rule's 2018 hit rate.",
        "* **RISK_AGEING** = RISK, but alerts within 2h of breaching SLA jump the queue.", "",
        "## 2. Capacity view - analysts needed for 95% SLA", "",
        cap[cols].to_markdown(index=False), "",
        "## 3. Recommendation", "",
        f"* **Re-sequence the queue by expected loss (no cost).** On the current roster, % of alerts closed within SLA "
        f"moves {f.pct_within_sla}% -> {r.pct_within_sla}%, and median wait on confirmed-fraud alerts falls "
        f"{f.confirmed_fraud_median_wait_h}h -> {r.confirmed_fraud_median_wait_h}h "
        f"({(1 - r.confirmed_fraud_median_wait_h / f.confirmed_fraud_median_wait_h) * 100:.0f}% faster). "
        f"Preventable loss (fraud on the card between alert and block) moves "
        f"${f.preventable_loss_usd:,.0f} -> ${r.preventable_loss_usd:,.0f}. Trade-off: the p95 wait for low-risk "
        f"alerts rises {f.p95_wait_h}h -> {r.p95_wait_h}h, so low-risk alerts need an ageing control.",
        "* **The ageing guard was tested and rejected**: under a sustained backlog almost every alert is 'ageing', "
        "so it reverts to FIFO and loses the benefit.",
    ]
    if best is not None:
        md.append(f"* **Capacity:** the smallest tested roster reaching 95% SLA is **{best.roster}** with "
                  f"{best.discipline} ordering: {best.fte} FTE-equivalents of queue coverage "
                  f"({best.analyst_shifts_per_week} analyst-shifts/week vs. "
                  f"{cap.iloc[0].analyst_shifts_per_week} today), {best.pct_within_sla}% within SLA, preventable loss "
                  f"${best.preventable_loss_usd:,.0f}.")
    else:
        md.append("* **Capacity:** no tested roster reaches 95% SLA - see table.")
    md += ["", "Caveat: the synthetic fraud arrives in slow bursts (~9 transactions over ~12 days per card), so most "
           "fraud is stopped by the block whichever queue is used; the preventable-loss pool is small in dollars. "
           "The method, not the dollar figure, is what transfers to a real portfolio."]
    (DOCS / "queue_analysis.md").write_text("\n".join(md), encoding="utf-8")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    res = run()
    print(res["discipline"].to_string(index=False))
    print(res["capacity"].to_string(index=False))
