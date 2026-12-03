"""Independent re-computation of every headline number: pandas vs. BigQuery.

* Detection numbers are recomputed from the raw parquet slice with src/reference.py,
  a separate pandas implementation of the features, rules and consolidation (it shares
  no code with the SQL).
* Simulated numbers are recomputed by re-running the seeded simulation locally in
  pandas and aggregating it directly, then compared with the BigQuery marts (this
  proves both the determinism of the simulation and the correctness of the mart SQL).

    python -m src.verify      ->  docs/verification.md
"""
from __future__ import annotations

import json
import logging

import pandas as pd

from . import bq
from . import reference as R
from . import simulate as S
from .config import DOCS, load_config, path
from .transform import last_week_start

log = logging.getLogger(__name__)


def main() -> pd.DataFrame:
    cfg = load_config()
    yr, ty = cfg["data"]["reporting_year"], cfg["data"]["tuning_year"]
    prof = json.loads(path("profile_file").read_text())
    rows = []

    def add(metric, bq_val, pd_val, source, tol=1e-6):
        ok = abs(float(bq_val) - float(pd_val)) <= tol * max(1, abs(float(pd_val)))
        rows.append({"metric": metric, "bigquery": bq_val, "pandas": pd_val, "match": "YES" if ok else "NO",
                     "data": source})

    # ---------------- REAL data: transactions and detection
    f = R.build_features(R.load_transactions())
    b = bq.query_df("""SELECT COUNT(*) n, COUNTIF(is_fraud) fr,
                         ROUND(SUM(IF(amount > 0 AND EXTRACT(YEAR FROM txn_date) = {yr}, CAST(amount AS FLOAT64), 0)), 2) spend
                       FROM {core}.core_transactions""", {"yr": yr}).iloc[0]
    add("Transactions in slice (2017-2019)", int(b.n), len(f), "real")
    add("Fraud-labelled transactions", int(b.fr), int(f.is_fraud.sum()), "real")
    add(f"Card spend {yr} ($, purchases)", float(b.spend),
        round(f[(f.ts.dt.year == yr) & (f.amount > 0)].amount.sum(), 2), "real", tol=1e-9)
    add("Profile rows (local slice) vs BigQuery", int(b.n), prof["slice_rows"], "real")

    flags = R.apply_rules(f)
    al = R.consolidate_alerts(f, flags, cfg["rules"], cfg["alerting"]["score_threshold"],
                              cfg["alerting"]["consolidation_hours"], cfg["data"]["alert_start"])
    al["tp"] = R.score_alerts(al, f, cfg["alerting"]["outcome_window_hours"])
    ba = bq.query_df("""SELECT EXTRACT(YEAR FROM alert_ts) y, COUNT(*) n, COUNTIF(o.is_true_positive) tp
                        FROM {core}.core_alerts a JOIN {core}.core_alert_outcomes o USING (alert_id)
                        GROUP BY 1 ORDER BY 1""").set_index("y")
    for y in (ty, yr):
        a = al[al.ts.dt.year == y]
        add(f"Alerts {y}", int(ba.loc[y, "n"]), len(a), "real")
        add(f"True-positive alerts {y}", int(ba.loc[y, "tp"]), int(a.tp.sum()), "real")
    br = bq.query_df("""SELECT primary_rule, COUNT(*) n FROM {core}.core_alerts
                        WHERE EXTRACT(YEAR FROM alert_ts) = {yr} GROUP BY 1""", {"yr": yr}).set_index("primary_rule").n
    pr = al[al.ts.dt.year == yr].primary_rule.value_counts()
    br = br.sort_index()
    same = int((br.to_numpy() == pr.reindex(br.index).fillna(-1).to_numpy()).all() and len(pr) == len(br))
    add(f"Alerts by primary rule {yr} (1 = all {len(br)} rules identical)", same, 1, "real")

    # ---------------- SIMULATED layer: rerun locally and aggregate in pandas
    res = S.run(load=False)
    c, fo, d = res["cases"], res["fraud"], res["disputes"]
    end = pd.Timestamp(last_week_start()) + pd.Timedelta(days=6, hours=23, minutes=59, seconds=59)
    k = bq.query_df("SELECT * FROM {mart}.mart_kpi_weekly")
    for col in k.columns:
        if col not in ("iso_week", "week_start", "week_end"):
            k[col] = pd.to_numeric(k[col])
    k["week_start"] = pd.to_datetime(k.week_start)
    ky = k[k.week_start.dt.year == yr]
    start_y = ky.week_start.min()
    end_y = ky.week_start.max() + pd.Timedelta(days=6, hours=23, minutes=59, seconds=59)

    cy = c[(c.created_ts >= start_y) & (c.created_ts <= end_y)]
    add(f"% alerts within SLA, ISO weeks of {yr}", round((ky.cases_created * ky.pct_within_sla).sum() / ky.cases_created.sum(), 4),
        round(cy.within_sla.mean(), 4), "simulated", tol=1e-3)
    add(f"Cases worked, ISO weeks of {yr}", int(ky.cases_worked.sum()), int((cy.status == "WORKED").sum()), "simulated")
    fy = fo[(fo.txn_ts >= start_y) & (fo.txn_ts <= end_y)]
    add(f"Gross fraud loss $, ISO weeks of {yr}", round(ky.gross_fraud_loss.sum(), 2),
        round(fy[fy.outcome != "PREVENTED"].amount.sum(), 2), "real txns / simulated timing", tol=1e-6)
    add(f"Fraud prevented by block $, ISO weeks of {yr}", round(ky.fraud_amount_prevented.sum(), 2),
        round(fy[fy.outcome == "PREVENTED"].amount.sum(), 2), "real txns / simulated timing", tol=1e-6)
    add(f"Fraud loss bps of spend, ISO weeks of {yr}",
        round(ky.gross_fraud_loss.sum() / ky.spend.sum() * 1e4, 3),
        round(fy[fy.outcome != "PREVENTED"].amount.sum()
              / f[(f.ts >= start_y) & (f.ts <= end_y) & (f.amount > 0)].amount.sum() * 1e4, 3), "real / simulated", tol=1e-3)
    dy = d[(d.received_date >= start_y) & (d.received_date <= end_y)]
    reg = dy[dy.regulatory_clock != "INTERNAL"]
    add(f"Disputes received, ISO weeks of {yr}", int(ky.disputes_received.sum()), len(dy), "simulated")
    add(f"% regulated disputes within deadline, ISO weeks of {yr}",
        round(ky.disputes_on_reg_clock.mul(ky.pct_reg_within_deadline).sum() / ky.disputes_on_reg_clock.sum(), 4),
        round(reg.within_deadline.mean(), 4), "simulated", tol=1e-3)
    add(f"Dispute write-offs $, ISO weeks of {yr}", round(ky.dispute_write_offs.sum(), 2),
        round(dy.write_off_amount.sum(), 2), "simulated", tol=1e-6)

    out = pd.DataFrame(rows)
    for col in ("bigquery", "pandas"):
        out[col] = out[col].map(lambda v: f"{v:,.0f}" if float(v) == int(float(v)) and abs(float(v)) >= 1
                                else f"{float(v):,.4f}")
    md = ["# Verification - every headline number computed twice", "",
          "Generated by `python -m src.verify`. **BigQuery** = the warehouse marts/core tables. "
          "**pandas** = an independent recomputation (detection: `src/reference.py` re-implements the SQL rules from the raw "
          "parquet slice; simulated layer: the seeded simulation is re-run locally and aggregated in pandas).", "",
          out.to_markdown(index=False), "",
          f"Result: **{(out.match == 'YES').sum()} / {len(out)} match**."]
    (DOCS / "verification.md").write_text("\n".join(md), encoding="utf-8")
    print(out.to_string(index=False))
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for n in ("google", "urllib3"):
        logging.getLogger(n).setLevel(logging.WARNING)
    main()
