"""Data controls and report sign-off.

Every run executes the checks below BEFORE the MI pack is published, writes one row
per check to {controls}.control_log (load job, append - the sandbox has no DML) and
sets the report status:

    DRAFT    -> controls not yet run, or a CRITICAL check failed (publishing BLOCKED)
    CHECKED  -> all critical checks passed; pack is produced, awaiting sign-off
    APPROVED -> CHECKED + a named approver signed off (run_pipeline.py --approve "Name")

A deliberate failure can be injected (--inject-failure) to prove the gate works.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd

from . import bq
from .config import SQL_DIR, load_config, path
from .transform import sql_params

log = logging.getLogger(__name__)


@dataclass
class Check:
    check_id: str
    name: str
    severity: str          # CRITICAL blocks publishing; WARNING is reported only
    sql: str               # returns one row: expected, actual
    tolerance: float = 0.0
    description: str = ""


@dataclass
class ControlResult:
    run_id: str
    results: list[dict] = field(default_factory=list)

    @property
    def critical_failures(self) -> list[dict]:
        return [r for r in self.results if r["status"] == "FAIL" and r["severity"] == "CRITICAL"]

    @property
    def passed(self) -> bool:
        return not self.critical_failures


def _profile() -> dict:
    return json.loads(path("profile_file").read_text())


def checks(cases_table: str = "{core}.core_cases") -> list[Check]:
    p = _profile()
    return [
        Check("C01", "Source -> raw row count", "CRITICAL",
              f"SELECT {p['slice_rows']} AS expected, COUNT(*) AS actual FROM {{raw}}.raw_transactions",
              description="Rows loaded to BigQuery equal rows kept by the local slice (source profile)."),
        Check("C02", "Raw -> staging row reconciliation", "CRITICAL",
              """SELECT (SELECT COUNT(*) FROM {raw}.raw_transactions) AS expected,
                        (SELECT COUNT(*) FROM {staging}.stg_transactions)
                      + (SELECT COUNT(*) FROM {staging}.stg_transaction_rejects) AS actual""",
              description="Every raw row is either typed into staging or quarantined as a reject."),
        Check("C03", "Raw -> staging amount reconciliation", "CRITICAL",
              f"SELECT {p['amount_sum']} AS expected, "
              f"ROUND(CAST(SUM(amount) AS FLOAT64), 2) AS actual FROM {{staging}}.stg_transactions",
              tolerance=0.01, description="Sum of amounts after cleaning equals the source profile total ($)."),
        Check("C04", "Staging -> core row reconciliation", "CRITICAL",
              """SELECT (SELECT COUNT(*) FROM {staging}.stg_transactions) AS expected,
                        (SELECT COUNT(*) FROM {core}.core_transactions) AS actual""",
              description="Core transaction fact has exactly the staging rows (no fan-out from feature joins)."),
        Check("C05", "Staging -> core amount reconciliation", "CRITICAL",
              """SELECT (SELECT ROUND(CAST(SUM(amount) AS FLOAT64), 2) FROM {staging}.stg_transactions) AS expected,
                        (SELECT ROUND(CAST(SUM(amount) AS FLOAT64), 2) FROM {core}.core_transactions) AS actual""",
              tolerance=0.01, description="Core fact carries the same dollars as staging."),
        Check("C06", "Every alert has exactly one case", "CRITICAL",
              f"""SELECT (SELECT COUNT(*) FROM {{core}}.core_alerts) AS expected,
                        (SELECT COUNTIF(n = 1) FROM (
                           SELECT a.alert_id, COUNT(c.case_id) AS n
                           FROM {{core}}.core_alerts a LEFT JOIN {cases_table} c USING (alert_id)
                           GROUP BY a.alert_id)) AS actual""",
              description="1:1 alert-to-case linkage - no alert left unworked, none double-counted."),
        Check("C07", "No orphan disputes", "CRITICAL",
              """SELECT 0 AS expected, COUNT(*) AS actual
                 FROM {core}.core_disputes d LEFT JOIN {core}.core_transactions t ON t.txn_id = d.anchor_txn_id
                 WHERE t.txn_id IS NULL""",
              description="Every dispute links to a real transaction in the warehouse."),
        Check("C08", "No duplicate keys", "CRITICAL",
              f"""SELECT 0 AS expected,
                   (SELECT COUNT(*) - COUNT(DISTINCT txn_id) FROM {{core}}.core_transactions)
                 + (SELECT COUNT(*) - COUNT(DISTINCT alert_id) FROM {{core}}.core_alerts)
                 + (SELECT COUNT(*) - COUNT(DISTINCT case_id) FROM {cases_table})
                 + (SELECT COUNT(*) - COUNT(DISTINCT dispute_id) FROM {{core}}.core_disputes) AS actual""",
              description="Primary keys unique across transactions, alerts, cases and disputes."),
        Check("C09", "Valid date ranges", "CRITICAL",
              f"""SELECT 0 AS expected,
                   (SELECT COUNTIF(txn_date < '{p['slice_start']}' OR txn_date > '{p['slice_end']}') FROM {{core}}.core_transactions)
                 + (SELECT COUNTIF(closed_ts < created_ts OR picked_ts < created_ts) FROM {cases_table})
                 + (SELECT COUNTIF(resolved_date < received_date OR DATE(received_date) < DATE(first_txn)) FROM (
                      SELECT d.*, t.txn_ts AS first_txn FROM {{core}}.core_disputes d
                      JOIN {{core}}.core_transactions t ON t.txn_id = d.anchor_txn_id)) AS actual""",
              description="Transactions inside the slice; cases closed after created; disputes received after the txn and resolved after receipt."),
        Check("C10", "KPI tie-back: weekly alerts = core alerts", "CRITICAL",
              """SELECT (SELECT COUNT(*) FROM {core}.core_alerts WHERE alert_date <= '{last_week_end}') AS expected,
                        (SELECT SUM(alerts) FROM {mart}.mart_kpi_weekly) AS actual""",
              description="Sum of weekly alert counts in the KPI mart equals the alert table for the same period."),
        Check("C11", "KPI tie-back: weekly spend = core spend", "CRITICAL",
              """SELECT (SELECT ROUND(SUM(IF(amount > 0, CAST(amount AS FLOAT64), 0)), 2) FROM {core}.core_transactions
                         WHERE txn_date BETWEEN '{alert_start}' AND '{last_week_end}') AS expected,
                        (SELECT ROUND(SUM(CAST(spend AS FLOAT64)), 2) FROM {mart}.mart_kpi_weekly) AS actual""",
              tolerance=0.05, description="Sum of weekly spend in the KPI mart equals core transactions (purchases) for the same period."),
        Check("C12", "Detection rules are label-free", "CRITICAL",
              "SELECT 0 AS expected, {label_refs} AS actual",
              description="Static check: the rule SQL (02_core_alerts.sql) never references the fraud label."),
        Check("C13", "Fraud outcome completeness", "WARNING",
              """SELECT (SELECT COUNTIF(is_fraud) FROM {core}.core_transactions WHERE txn_date >= '{alert_start}') AS expected,
                        (SELECT COUNT(*) FROM {core}.core_fraud_outcomes) AS actual""",
              description="Every labelled fraud transaction has an outcome (prevented / bank-detected / customer-reported)."),
    ]


def _label_refs() -> int:
    sql = (SQL_DIR / "core/02_core_alerts.sql").read_text().lower()
    code = "\n".join(line.split("--")[0] for line in sql.splitlines())   # ignore comments
    return code.count("is_fraud") + code.count("core_transactions")      # must read the label-free view


def run_controls(run_id: str, inject_failure: bool = False) -> ControlResult:
    """Run all checks. With inject_failure, C06/C08 read a corrupted copy of core_cases
    (one case duplicated) to prove that a broken load is caught and publishing blocked."""
    cases_table = "{core}.core_cases"
    if inject_failure:
        log.warning("INJECTING FAILURE: duplicating one case into {controls}.core_cases_corrupted")
        bq.run("""CREATE OR REPLACE TABLE {controls}.core_cases_corrupted AS
                  SELECT * FROM {core}.core_cases
                  UNION ALL
                  SELECT * FROM {core}.core_cases WHERE case_id = (SELECT MIN(case_id) FROM {core}.core_cases)""",
               label="inject duplicate case")
        cases_table = "{controls}.core_cases_corrupted"

    params = {**sql_params(), "label_refs": _label_refs()}
    out = ControlResult(run_id=run_id)
    ts = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    for c in checks(cases_table):
        row = bq.query_df(c.sql, params).iloc[0]
        exp, act = float(row["expected"]), float(row["actual"])
        ok = abs(exp - act) <= c.tolerance
        out.results.append({
            "run_id": run_id, "run_ts": ts, "check_id": c.check_id, "check_name": c.name,
            "severity": c.severity, "expected": exp, "actual": act, "difference": round(act - exp, 4),
            "status": "PASS" if ok else "FAIL", "description": c.description,
            "injected_failure": inject_failure,
        })
        log.info("  %s %-45s %-8s expected=%s actual=%s", c.check_id, c.name, "PASS" if ok else "** FAIL **",
                 f"{exp:,.2f}", f"{act:,.2f}")
    bq.load_df(pd.DataFrame(out.results), "{controls}.control_log", append=True)
    return out


def record_status(run_id: str, week: str, status: str, approver: str | None, note: str) -> None:
    """Append the report's lifecycle status to {controls}.report_status (audit trail)."""
    row = pd.DataFrame([{
        "run_id": run_id, "iso_week": week, "status": status, "approver": approver or "",
        "template_version": load_config()["reporting"]["template_version"],
        "status_ts": datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0), "note": note,
    }])
    bq.load_df(row, "{controls}.report_status", append=True)
