"""Automated weekly MI pack (Excel) + CSV extracts for Tableau.

The pack is only produced after the controls pass (see run_pipeline.py). Every number
in it is read from the BigQuery reporting marts; the commentary is generated from the
same numbers by simple, auditable rules (no hand-typed figures).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import bq
from .config import load_config, path

log = logging.getLogger(__name__)

NAVY, GREY = "1F3864", "F2F2F2"
RAG_FILL = {"GREEN": "C6EFCE", "AMBER": "FFEB9C", "RED": "FFC7CE", "": "FFFFFF"}

# KPI rows on the executive summary: (column in mart_kpi_weekly, label, format, higher_is_better)
EXEC_KPIS = [
    ("Detection", None, None, None),
    ("txn_count", "Transactions", "int", None),
    ("spend", "Card spend ($)", "usd", None),
    ("alerts", "Alerts raised", "int", None),
    ("alert_hit_rate", "Alert hit rate (true positives / alerts)", "pct", True),
    ("fraud_txns", "Fraud transactions (labelled)", "int", False),
    ("gross_fraud_loss", "Gross fraud loss ($)", "usd", False),
    ("fraud_loss_bps", "Fraud loss (bps of spend)", "dec", False),
    ("fraud_amount_prevented", "Fraud prevented by card block ($)", "usd", True),
    ("bank_detected_share", "Fraud $ detected by bank (vs customer-reported)", "pct", True),
    ("Operations (SIMULATED)", None, None, None),
    ("cases_worked", "Cases worked by analysts", "int", None),
    ("pct_within_sla", "% alerts closed within 8h SLA", "pct", True),
    ("avg_handling_minutes", "Average handling time (min)", "dec", False),
    ("backlog_cases", "Backlog at week end (cases)", "int", False),
    ("backlog_24h_plus", "  of which aged > 24h", "int", False),
    ("capacity_utilisation", "Capacity utilisation (demand / productive hrs)", "pct", False),
    ("cases_per_productive_hour", "Productivity (cases per productive hour)", "dec", True),
    ("Disputes (SIMULATED)", None, None, None),
    ("disputes_received", "Disputes received", "int", None),
    ("fraud_claims", "  Fraud claims", "int", None),
    ("non_fraud_disputes", "  Non-fraud disputes", "int", None),
    ("pct_reg_within_deadline", "% regulatory disputes within Reg Z / Reg E deadline", "pct", True),
    ("avg_days_to_resolve", "Average days to resolve", "dec", False),
    ("dispute_recoveries", "Recoveries ($)", "usd", True),
    ("dispute_write_offs", "Write-offs ($)", "usd", False),
]


def week_bounds(iso_week: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    """'2019-37' or '2019-W37' -> (Monday, Sunday)."""
    y, w = iso_week.upper().replace("W", "").split("-")
    start = pd.Timestamp.fromisocalendar(int(y), int(w), 1)
    return start, start + pd.Timedelta(days=6)


def canonical_week(iso_week: str) -> str:
    y, w = iso_week.upper().replace("W", "").split("-")
    return f"{int(y)}-W{int(w):02d}"


# --------------------------------------------------------------------------- data
def fetch(iso_week: str) -> dict[str, pd.DataFrame]:
    start, end = week_bounds(iso_week)
    p = {"start": start.date(), "end": end.date(), "prev_start": (start - pd.Timedelta(days=7)).date()}
    kpi = bq.query_df("SELECT * FROM {mart}.mart_kpi_weekly ORDER BY week_start")
    kpi["week_start"] = pd.to_datetime(kpi.week_start)
    for c in kpi.columns:
        if kpi[c].dtype == object and c not in ("iso_week",):
            kpi[c] = pd.to_numeric(kpi[c], errors="ignore")
    rules = bq.query_df("""
        SELECT a.primary_rule,
               COUNTIF(a.alert_date BETWEEN '{start}' AND '{end}') AS alerts_this_week,
               COUNTIF(a.alert_date BETWEEN '{start}' AND '{end}' AND o.is_true_positive) AS tp_this_week,
               COUNTIF(a.alert_date BETWEEN '{prev_start}' AND DATE_SUB('{start}', INTERVAL 1 DAY)) AS alerts_last_week,
               COUNTIF(EXTRACT(YEAR FROM a.alert_date) = EXTRACT(YEAR FROM DATE '{end}') AND a.alert_date <= '{end}') AS alerts_ytd,
               COUNTIF(EXTRACT(YEAR FROM a.alert_date) = EXTRACT(YEAR FROM DATE '{end}') AND a.alert_date <= '{end}'
                       AND o.is_true_positive) AS tp_ytd
        FROM {core}.core_alerts a JOIN {core}.core_alert_outcomes o USING (alert_id)
        GROUP BY 1 ORDER BY 1""", p)
    rules["hit_rate_this_week"] = (rules.tp_this_week / rules.alerts_this_week.where(rules.alerts_this_week > 0)).round(4)
    rules["hit_rate_ytd"] = (rules.tp_ytd / rules.alerts_ytd.where(rules.alerts_ytd > 0)).round(4)
    ops = bq.query_df("SELECT * FROM {mart}.mart_ops_daily WHERE date BETWEEN '{start}' AND '{end}' ORDER BY date", p)
    disputes = bq.query_df("""
        SELECT reason_group, regulatory_clock, COUNT(*) AS received, COUNTIF(within_deadline) AS within_deadline,
               ROUND(AVG(days_to_resolve), 1) AS avg_days_to_resolve, ROUND(SUM(disputed_amount), 2) AS disputed_amount,
               ROUND(SUM(credit_amount), 2) AS credits, ROUND(SUM(recovered_amount), 2) AS recoveries,
               ROUND(SUM(write_off_amount), 2) AS write_offs
        FROM {mart}.mart_dispute_detail WHERE received_date BETWEEN '{start}' AND '{end}'
        GROUP BY 1, 2 ORDER BY 1, 2""", p)
    clock = bq.query_df("""
        SELECT dispute_id, reason_group, card_type, regulatory_clock, received_date, deadline_date,
               DATE_DIFF(deadline_date, '{end}', DAY) AS days_left_at_week_end, resolved_date, within_deadline
        FROM {mart}.mart_dispute_detail
        WHERE received_date <= '{end}' AND resolved_date > '{end}' AND regulatory_clock != 'INTERNAL'
        ORDER BY days_left_at_week_end""", p)
    return {"kpi": kpi, "rules": rules, "ops": ops, "disputes": disputes, "clock": clock}


# --------------------------------------------------------------------------- analysis
def rag(metric: str, value) -> str:
    t = load_config()["reporting"]["targets"].get(metric)
    if t is None or pd.isna(value):
        return ""
    if t["higher_is_better"]:
        return "GREEN" if value >= t["target"] else "AMBER" if value >= t["amber"] else "RED"
    return "GREEN" if value <= t["target"] else "AMBER" if value <= t["amber"] else "RED"


def exec_summary(kpi: pd.DataFrame, iso_week: str) -> pd.DataFrame:
    i = kpi.index[kpi.iso_week == iso_week]
    if not len(i):
        raise SystemExit(f"Week {iso_week} not in mart_kpi_weekly (available {kpi.iso_week.min()}..{kpi.iso_week.max()})")
    i = i[0]
    cur, prev = kpi.loc[i], kpi.loc[i - 1] if i > 0 else None
    trail = kpi.loc[max(0, i - 13):i - 1]
    rows = []
    for col, label, fmt, hib in EXEC_KPIS:
        if label is None:
            rows.append({"section": col})
            continue
        v = cur[col]
        pv = prev[col] if prev is not None else None
        delta = (v - pv) if pv is not None and pd.notna(v) and pd.notna(pv) else None
        rows.append({
            "section": "", "kpi": label, "metric": col, "format": fmt,
            "this_week": v, "last_week": pv, "wow_change": delta,
            "wow_pct": (delta / pv) if delta is not None and pv not in (0, None) and fmt != "pct" else None,
            "avg_13w": trail[col].mean() if len(trail) else None,
            "rag": rag(col, v),
        })
    return pd.DataFrame(rows)


def commentary(es: pd.DataFrame, data: dict, iso_week: str) -> list[str]:
    """Rule-based narrative. Each sentence is generated from numbers in the pack."""
    k = es.dropna(subset=["metric"]).set_index("metric")
    out = []

    def v(m, c="this_week"):
        return k.loc[m, c]

    a, la, av = v("alerts"), v("alerts", "last_week"), v("alerts", "avg_13w")
    if pd.notna(la) and la:
        drivers = data["rules"].assign(chg=lambda d: d.alerts_this_week - d.alerts_last_week).sort_values("chg")
        # the driver is the rule that moved most in the SAME direction as the total
        top = drivers.iloc[-1] if a >= la else drivers.iloc[0]
        out.append(f"Alert volume {'rose' if a > la else 'fell' if a < la else 'was flat'} to {a:,.0f} "
                   f"({(a - la) / la:+.0%} WoW; 13-week average {av:,.0f}), driven mainly by {top.primary_rule} "
                   f"({top.chg:+,.0f}).")
    hr = v("alert_hit_rate")
    out.append(f"Hit rate {hr:.1%} ({k.loc['alert_hit_rate', 'rag'] or 'n/a'} vs 5% target); "
               f"{v('fraud_txns'):,.0f} labelled fraud transactions with gross loss ${v('gross_fraud_loss'):,.0f} "
               f"({v('fraud_loss_bps'):.2f} bps of spend) and ${v('fraud_amount_prevented'):,.0f} prevented by card blocks.")
    sla = v("pct_within_sla")
    worst = data["ops"].sort_values("pct_within_sla").iloc[0] if len(data["ops"]) else None
    msg = f"SLA: {sla:.1%} of alerts closed within 8h ({k.loc['pct_within_sla', 'rag']} vs 95% target)"
    if worst is not None and pd.notna(worst.pct_within_sla):
        msg += f"; weakest day {pd.Timestamp(worst.date):%a %d %b} at {worst.pct_within_sla:.0%}"
    out.append(msg + f". Week-end backlog {v('backlog_cases'):,.0f} cases, {v('backlog_24h_plus'):,.0f} aged >24h.")
    over = data["ops"][data["ops"].utilisation > 1]
    out.append(f"Capacity utilisation {v('capacity_utilisation'):.0%}"
               + (f"; demand exceeded productive capacity on {len(over)} day(s) "
                  f"({', '.join(pd.to_datetime(over.date).dt.strftime('%a'))})." if len(over) else "; no day over capacity."))
    d = data["disputes"]
    reg = d[d.regulatory_clock != "INTERNAL"]
    breaches = int((reg.received - reg.within_deadline).sum()) if len(reg) else 0
    out.append(f"Disputes: {v('disputes_received'):,.0f} received ({v('fraud_claims'):,.0f} fraud claims); "
               + (f"{breaches} regulatory deadline breach(es) - escalate to Compliance."
                  if breaches else "all disputes on a Reg Z / Reg E clock met their deadline.")
               + f" {len(data['clock'])} regulated disputes still open at week end"
               + (f", nearest deadline in {int(data['clock'].days_left_at_week_end.min())} days." if len(data["clock"]) else "."))
    return out


# --------------------------------------------------------------------------- Excel
def _fmt_value(fmt, x):
    if x is None or (isinstance(x, float) and pd.isna(x)):
        return None
    return float(x)


NUMFMT = {"int": "#,##0", "usd": "$#,##0", "pct": "0.0%", "dec": "#,##0.00"}


def write_pack(iso_week: str, run_id: str, status: str, approver: str | None, control_results: list[dict],
               out_dir: Path) -> Path:
    cfg = load_config()
    iso_week = canonical_week(iso_week)
    data = fetch(iso_week)
    es = exec_summary(data["kpi"], iso_week)
    notes = commentary(es, data, iso_week)
    start, end = week_bounds(iso_week)
    out_dir.mkdir(parents=True, exist_ok=True)
    fpath = out_dir / f"MI_Pack_{iso_week}.xlsx"

    trend = data["kpi"][data["kpi"].week_start <= start].tail(13)[
        ["iso_week", "alerts", "alert_hit_rate", "gross_fraud_loss", "fraud_loss_bps", "pct_within_sla",
         "backlog_cases", "capacity_utilisation", "disputes_received", "pct_reg_within_deadline"]]
    ctrl = pd.DataFrame(control_results)[["check_id", "check_name", "severity", "expected", "actual",
                                          "difference", "status", "description"]]

    with pd.ExcelWriter(fpath, engine="openpyxl") as xw:
        pd.DataFrame().to_excel(xw, sheet_name="Cover")
        pd.DataFrame().to_excel(xw, sheet_name="Executive Summary")
        data["rules"].to_excel(xw, sheet_name="Detection", index=False, startrow=2)
        data["ops"].to_excel(xw, sheet_name="Operations", index=False, startrow=2)
        data["disputes"].to_excel(xw, sheet_name="Disputes", index=False, startrow=2)
        data["clock"].to_excel(xw, sheet_name="Disputes", index=False, startrow=len(data["disputes"]) + 7)
        trend.to_excel(xw, sheet_name="13-Week Trend", index=False, startrow=2)
        ctrl.to_excel(xw, sheet_name="Controls", index=False, startrow=2)

    wb = load_workbook(fpath)
    thin = Side(style="thin", color="BFBFBF")
    hdr_font, hdr_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor=NAVY)

    # ---- Cover
    ws = wb["Cover"]
    cover = [
        ("Card Fraud & Disputes Operations - Weekly MI Pack", None),
        ("Reporting week", f"{iso_week}  ({start:%d %b %Y} - {end:%d %b %Y})"),
        ("Report status", status),
        ("Approved by", approver or "- pending sign-off -"),
        ("Controls", f"{sum(r['status'] == 'PASS' for r in control_results)}/{len(control_results)} passed"),
        ("Run ID", run_id),
        ("Generated (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")),
        ("Template version", cfg["reporting"]["template_version"]),
        ("Source", "BigQuery datasets fraud_ops_* (raw > staging > core > mart), controls in fraud_ops_controls"),
        ("Data", "Transactions, alerts and fraud labels: IBM TabFormer synthetic data (Kaggle). Analyst operations, "
                 "customer claims and dispute handling: SIMULATED (config.yaml, fixed seed)."),
    ]
    for r, (a, b) in enumerate(cover, start=1):
        ws.cell(r, 1, a).font = Font(bold=True, size=16 if r == 1 else 11, color=NAVY if r == 1 else "000000")
        if b:
            ws.cell(r, 2, b).alignment = Alignment(wrap_text=True, vertical="top")
    ws["B3"].fill = PatternFill("solid", fgColor={"APPROVED": "C6EFCE", "CHECKED": "FFEB9C"}.get(status, "FFC7CE"))
    ws["B3"].font = Font(bold=True)
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 22, 110

    # ---- Executive summary
    ws = wb["Executive Summary"]
    ws["A1"] = f"Executive summary - {iso_week}"
    ws["A1"].font = Font(bold=True, size=14, color=NAVY)
    ws["A2"] = f"Status: {status}  |  {cfg['reporting']['template_version']}  |  run {run_id}"
    heads = ["KPI", "This week", "Last week", "WoW change", "WoW %", "13-wk avg", "RAG"]
    for c, h in enumerate(heads, start=1):
        cell = ws.cell(4, c, h)
        cell.font, cell.fill = hdr_font, hdr_fill
    r = 5
    for row in es.itertuples():
        if isinstance(row.section, str) and row.section:
            ws.cell(r, 1, row.section).font = Font(bold=True, color=NAVY)
            ws.cell(r, 1).fill = PatternFill("solid", fgColor=GREY)
            r += 1
            continue
        nf = NUMFMT[row.format]
        vals = [row.kpi, _fmt_value(row.format, row.this_week), _fmt_value(row.format, row.last_week),
                _fmt_value(row.format, row.wow_change), _fmt_value("pct", row.wow_pct),
                _fmt_value(row.format, row.avg_13w), row.rag]
        for c, val in enumerate(vals, start=1):
            cell = ws.cell(r, c, val)
            cell.border = Border(bottom=thin)
            if c in (2, 3, 4, 6):
                cell.number_format = nf if not (row.format == "pct" and c == 4) else '+0.0%;-0.0%'
            if c == 5:
                cell.number_format = "+0.0%;-0.0%"
        ws.cell(r, 7).fill = PatternFill("solid", fgColor=RAG_FILL[row.rag or ""])
        r += 1
    r += 1
    ws.cell(r, 1, "Commentary (auto-generated from the figures above)").font = Font(bold=True, color=NAVY)
    for n in notes:
        r += 1
        ws.cell(r, 1, f"- {n}").alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=7)
        ws.row_dimensions[r].height = 32
    ws.column_dimensions["A"].width = 52
    for col in "BCDEF":
        ws.column_dimensions[col].width = 14
    ws.column_dimensions["G"].width = 9
    ws.freeze_panes = "B5"

    # ---- Detail sheets: title + header styling + widths
    titles = {
        "Detection": "Detection effectiveness by rule - this week, last week, year to date",
        "Operations": "Daily operations - SLA, backlog, capacity vs demand (SIMULATED analyst layer)",
        "Disputes": "Disputes received this week by reason and regulatory clock (SIMULATED)",
        "13-Week Trend": "13-week KPI trend",
        "Controls": "Data controls for this run - publishing is blocked if any CRITICAL check fails",
    }
    pct_cols = {"hit_rate_this_week", "hit_rate_ytd", "pct_within_sla", "utilisation", "alert_hit_rate",
                "capacity_utilisation", "pct_reg_within_deadline"}
    for name, title in titles.items():
        ws = wb[name]
        ws["A1"] = title
        ws["A1"].font = Font(bold=True, size=13, color=NAVY)
        header_rows = [3] + ([len(data["disputes"]) + 8] if name == "Disputes" else [])
        for hr in header_rows:
            for cell in ws[hr]:
                if cell.value is not None:
                    cell.font, cell.fill = hdr_font, hdr_fill
                    for c2 in ws[get_column_letter(cell.column)][hr:]:
                        if cell.value in pct_cols:
                            c2.number_format = "0.0%"
        for col in ws.columns:
            width = max(len(str(c.value)) if c.value is not None else 0 for c in col[2:]) + 2
            ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(width, 10), 60)
    ws = wb["Disputes"]
    ws.cell(len(data["disputes"]) + 7, 1, "Regulated disputes still open at week end - days left on the regulatory clock").font = Font(bold=True, color=NAVY)
    ws = wb["Controls"]
    for row in ws.iter_rows(min_row=4):
        st = row[6]
        if st.value in ("PASS", "FAIL"):
            st.fill = PatternFill("solid", fgColor="C6EFCE" if st.value == "PASS" else "FFC7CE")
    wb.save(fpath)
    log.info("  MI pack written: %s", fpath)
    return fpath


# --------------------------------------------------------------------------- CSV extracts
TABLEAU_EXTRACTS = {
    "kpi_weekly.csv": "SELECT * FROM {mart}.mart_kpi_weekly ORDER BY week_start",
    "rule_performance_monthly.csv": "SELECT * FROM {mart}.mart_rule_performance ORDER BY month, primary_rule",
    "ops_daily.csv": "SELECT * FROM {mart}.mart_ops_daily ORDER BY date",
    "dispute_detail.csv": "SELECT * FROM {mart}.mart_dispute_detail ORDER BY received_date, dispute_id",
    "dispute_monthly.csv": "SELECT * FROM {mart}.mart_dispute_monthly ORDER BY month, reason_group",
}


def write_extracts() -> Path:
    out = path("tableau_dir")
    out.mkdir(parents=True, exist_ok=True)
    for name, sql in TABLEAU_EXTRACTS.items():
        bq.query_df(sql).to_csv(out / name, index=False)
    log.info("  Tableau CSV extracts written to %s", out)
    return out
