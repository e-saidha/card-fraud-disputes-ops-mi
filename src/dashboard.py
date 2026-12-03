"""Interactive 3-tab Plotly dashboard -> docs/index.html (served by GitHub Pages).

Tabs: 1 Executive summary  2 Detection effectiveness  3 Operations & disputes.
Reads the BigQuery marts (and the tuning / queue-analysis CSVs). Also exports PNG
screenshots to docs/img for the README.

Chart conventions: one y-axis per chart (no dual axes), categorical colours in a
fixed order, status colours only for target/breach cues, values in hover tooltips.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timezone

import pandas as pd
import plotly.graph_objects as go

from . import bq
from .config import DOCS, load_config, path

log = logging.getLogger(__name__)

# Reference palette (validated categorical order) + chrome
S1, S2, S3, S4 = "#257de0", "#f47230", "#00b894", "#f2a600"
SEQ = ["#b6d5f8", "#6aabf1", "#2370cd", "#0e3d7e"]       # ordinal blue ramp (ageing buckets)
GOOD, CRIT = "#0aac23", "#dc3c3d"
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'


def _layout(fig: go.Figure, title: str, ytitle: str = "", height: int = 340, yfmt: str | None = None) -> go.Figure:
    fig.update_layout(
        title=dict(text=title, font=dict(size=15, color=INK), x=0, xanchor="left"),
        height=height, margin=dict(l=56, r=16, t=56, b=40),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT, color=INK2, size=12),
        legend=dict(orientation="h", yanchor="bottom", y=1.0, xanchor="right", x=1, font=dict(color=INK2)),
        hoverlabel=dict(bgcolor="white", font=dict(family=FONT, color=INK)),
        bargap=0.25,
    )
    fig.update_xaxes(showgrid=False, linecolor=AXIS, ticks="", tickfont=dict(color=INK2))
    fig.update_yaxes(gridcolor=GRID, zeroline=False, linecolor=AXIS, title=dict(text=ytitle, font=dict(color=INK2)),
                     tickformat=yfmt)
    return fig


def _target_line(fig, y, label):
    fig.add_hline(y=y, line=dict(color=INK2, width=1, dash="dot"),
                  annotation=dict(text=label, font=dict(color=INK2, size=11), xanchor="left", x=0))


# --------------------------------------------------------------------------- data
def load() -> dict[str, pd.DataFrame]:
    yr = load_config()["data"]["reporting_year"]
    d = {
        "kpi": bq.query_df("SELECT * FROM {mart}.mart_kpi_weekly ORDER BY week_start"),
        "rules": bq.query_df("""SELECT primary_rule, SUM(alerts) alerts, SUM(true_positives) tp,
                                       SAFE_DIVIDE(SUM(true_positives), SUM(alerts)) hit_rate,
                                       SUM(fraud_amount_in_window) fraud_amount, SUM(analyst_hours) analyst_hours
                                FROM {mart}.mart_rule_performance WHERE year = {yr} GROUP BY 1 ORDER BY 1""", {"yr": yr}),
        "disputes": bq.query_df("SELECT * FROM {mart}.mart_dispute_detail WHERE EXTRACT(YEAR FROM received_date) = {yr}", {"yr": yr}),
        "spend": bq.query_df("""SELECT ROUND(SUM(IF(amount > 0, CAST(amount AS FLOAT64), 0)), 2) spend
                                FROM {core}.core_transactions WHERE EXTRACT(YEAR FROM txn_date) = {yr}""", {"yr": yr}),
        "fraud": bq.query_df("""SELECT detected_by, outcome, COUNT(*) n, SUM(amount) amount, COUNT(DISTINCT card_key) cards
                                FROM {core}.core_fraud_outcomes WHERE EXTRACT(YEAR FROM txn_ts) = {yr} GROUP BY 1, 2""", {"yr": yr}),
    }
    for c in d["kpi"].columns:
        if c not in ("iso_week", "week_start", "week_end"):
            d["kpi"][c] = pd.to_numeric(d["kpi"][c], errors="coerce")
    d["kpi"]["week_start"] = pd.to_datetime(d["kpi"].week_start)
    for c in ("alerts", "tp", "hit_rate", "fraud_amount", "analyst_hours"):
        d["rules"][c] = pd.to_numeric(d["rules"][c])
    d["fraud"]["amount"] = pd.to_numeric(d["fraud"].amount)
    td = path("tableau_dir")
    d["tuning"] = pd.read_csv(td / "rule_tuning.csv")
    d["queue"] = pd.read_csv(td / "queue_discipline_comparison.csv")
    d["capacity"] = pd.read_csv(td / "capacity_scenarios.csv")
    d["year"] = yr
    return d


# --------------------------------------------------------------------------- figures
def figures(d: dict) -> dict[str, go.Figure]:
    k = d["kpi"][d["kpi"].week_start.dt.year == d["year"]]
    f = {}

    fig = go.Figure(go.Bar(x=k.week_start, y=k.alerts, marker_color=S1, name="Alerts",
                           hovertemplate="Week of %{x|%d %b}<br>%{y:,} alerts<extra></extra>"))
    f["alerts_weekly"] = _layout(fig, "Alerts raised per week", "Alerts")

    fig = go.Figure(go.Scatter(x=k.week_start, y=k.alert_hit_rate, mode="lines", line=dict(color=S1, width=2),
                               name="Hit rate", hovertemplate="Week of %{x|%d %b}<br>Hit rate %{y:.1%}<extra></extra>"))
    _target_line(fig, 0.05, "5% target")
    f["hit_rate_weekly"] = _layout(fig, "Alert hit rate per week", "True positives / alerts", yfmt=".0%")

    fig = go.Figure([
        go.Bar(x=k.week_start, y=k.gross_fraud_loss, name="Fraud loss (before block)", marker_color=S2,
               hovertemplate="Week of %{x|%d %b}<br>Loss $%{y:,.0f}<extra></extra>"),
        go.Bar(x=k.week_start, y=k.fraud_amount_prevented, name="Fraud prevented by card block", marker_color=S1,
               hovertemplate="Week of %{x|%d %b}<br>Prevented $%{y:,.0f}<extra></extra>"),
    ])
    fig.update_layout(barmode="stack")
    f["fraud_weekly"] = _layout(fig, "Fraud attempted per week: lost vs prevented ($)", "USD", yfmt="$,.0f")

    r = d["rules"].copy()
    r["label"] = r.primary_rule.str.replace("_", " ", n=1)
    fig = go.Figure(go.Scatter(
        x=r.alerts, y=r.hit_rate, mode="markers+text", text=r.label, textposition="top center",
        textfont=dict(color=INK, size=11),
        marker=dict(size=12, color=S1, line=dict(color="white", width=2)),
        customdata=r[["tp", "analyst_hours", "fraud_amount"]],
        hovertemplate="<b>%{text}</b><br>%{x:,} alerts<br>Hit rate %{y:.1%}<br>%{customdata[0]:,} true positives"
                      "<br>%{customdata[1]:,.0f} analyst hours<extra></extra>"))
    fig.update_xaxes(type="log", title=dict(text="Alerts in year (log scale)", font=dict(color=INK2)))
    _target_line(fig, 0.05, "5% hit-rate target")
    f["rule_scatter"] = _layout(fig, f"Rule effectiveness {d['year']}: volume vs hit rate (primary rule)",
                                "Hit rate", height=420, yfmt=".0%")

    t = d["tuning"][d["tuning"].year == load_config()["data"]["tuning_year"]]
    fig = go.Figure(go.Scatter(
        x=t.alerts_per_day, y=t.card_detection_rate_pct / 100, mode="markers+text+lines",
        text=t.configuration.str.split(" ").str[0], textposition="bottom right",
        line=dict(color=AXIS, width=1, dash="dot"), marker=dict(size=11, color=S1, line=dict(color="white", width=2)),
        customdata=t[["configuration", "hit_rate_pct"]],
        hovertemplate="<b>%{customdata[0]}</b><br>%{x:.1f} alerts/day<br>%{y:.1%} of fraud cards caught"
                      "<br>Hit rate %{customdata[1]:.1f}%<extra></extra>"))
    f["tuning"] = _layout(fig, "Tuning trade-off (2018): analyst workload vs fraud cards caught",
                          "Fraud cards caught", height=380, yfmt=".0%")
    f["tuning"].update_xaxes(title=dict(text="Alerts per day", font=dict(color=INK2)))

    fig = go.Figure(go.Scatter(x=k.week_start, y=k.pct_within_sla, mode="lines", line=dict(color=S1, width=2),
                               name="% within SLA", hovertemplate="Week of %{x|%d %b}<br>%{y:.1%} within 8h<extra></extra>"))
    _target_line(fig, 0.95, "95% target")
    f["sla_weekly"] = _layout(fig, "Alerts closed within 8h SLA (SIMULATED analyst layer)", "% within SLA", yfmt=".0%")
    f["sla_weekly"].update_yaxes(range=[0, 1.02])

    fig = go.Figure([go.Bar(x=k.week_start, y=k[c], name=n, marker_color=col,
                            hovertemplate="Week of %{x|%d %b}<br>" + n + ": %{y}<extra></extra>")
                     for c, n, col in [("backlog_0_4h", "0-4h", SEQ[0]), ("backlog_4_8h", "4-8h", SEQ[1]),
                                       ("backlog_8_24h", "8-24h", SEQ[2]), ("backlog_24h_plus", ">24h", SEQ[3])]])
    fig.update_layout(barmode="stack")
    f["backlog"] = _layout(fig, "Backlog at week end by age (Sunday 23:59)", "Open cases")

    fig = go.Figure([
        go.Scatter(x=k.week_start, y=k.productive_hours, name="Productive analyst hours", mode="lines",
                   line=dict(color=S1, width=2), hovertemplate="%{y:.0f} h<extra>Capacity</extra>"),
        go.Scatter(x=k.week_start, y=k.demand_hours, name="Alert work arriving (hours)", mode="lines",
                   line=dict(color=S2, width=2), hovertemplate="%{y:.0f} h<extra>Demand</extra>"),
    ])
    f["capacity"] = _layout(fig, "Capacity vs demand per week (hours)", "Hours")
    f["capacity"].update_layout(hovermode="x unified")

    c = d["capacity"].copy()
    c["short"] = c.roster.str.split(" ").str[0]
    fig = go.Figure([go.Bar(x=c[c.discipline == q].short, y=c[c.discipline == q].pct_within_sla / 100, name=q,
                            marker_color=col, customdata=c[c.discipline == q][["roster", "fte", "preventable_loss_usd"]],
                            hovertemplate="<b>%{customdata[0]}</b><br>" + q + ": %{y:.1%} within SLA"
                                          "<br>%{customdata[1]} FTE of queue cover<br>Preventable loss $%{customdata[2]:,.0f}<extra></extra>")
                     for q, col in [("FIFO", S1), ("RISK", S2)]])
    _target_line(fig, 0.95, "95% SLA")
    f["roster"] = _layout(fig, "SLA by roster and queue order (2019, SIMULATED)", "% within SLA", height=380, yfmt=".0%")
    f["roster"].update_yaxes(range=[0, 1.05])

    ds = d["disputes"]
    by = ds.groupby("reason_group").size().sort_values()
    fig = go.Figure(go.Bar(x=by.values, y=by.index, orientation="h", marker_color=S1,
                           hovertemplate="%{y}: %{x} disputes<extra></extra>"))
    f["dispute_reasons"] = _layout(fig, f"Disputes received {d['year']} by reason (SIMULATED)", height=320)

    ds = ds.assign(days_left=ds.days_allowed - ds.days_to_resolve)
    fig = go.Figure([go.Histogram(x=ds[ds.regulatory_clock == rc].days_left, name=lab, marker_color=col,
                                  xbins=dict(size=5), opacity=0.85,
                                  hovertemplate=lab + "<br>%{x} days spare: %{y} disputes<extra></extra>")
                     for rc, lab, col in [("REG_Z", "Reg Z (credit)", S1), ("REG_E", "Reg E (debit/prepaid)", S2),
                                          ("INTERNAL", "Internal target", S3)]])
    fig.add_vline(x=0, line=dict(color=CRIT, width=1.5), annotation=dict(text="deadline", font=dict(color=CRIT)))
    fig.update_layout(barmode="overlay")
    f["reg_clock"] = _layout(fig, "Regulatory clock: days to spare at resolution (left of red line = breach)",
                             "Disputes", height=340)
    f["reg_clock"].update_xaxes(title=dict(text="Days allowed minus days taken", font=dict(color=INK2)))
    return f


# --------------------------------------------------------------------------- page
def _tiles(d: dict) -> list[tuple[str, str, str]]:
    """Headline tiles - all on a CALENDAR-year basis (same as README / verification.md)."""
    r = d["rules"]
    fr = d["fraud"]
    spend = float(d["spend"].spend.iloc[0])
    bank = fr[fr.detected_by == "BANK"].amount.sum() / fr.amount.sum()
    loss = fr[fr.outcome != "PREVENTED"].amount.sum()
    ds = d["disputes"]
    reg = ds[ds.regulatory_clock != "INTERNAL"]
    q = d["queue"].set_index("discipline")
    return [
        ("Alerts raised", f"{r.alerts.sum():,.0f}", f"{r.alerts.sum() / 365:.1f}/day, hit rate {r.tp.sum() / r.alerts.sum():.1%}"),
        ("Fraud $ caught by bank", f"{bank:.1%}", "vs reported first by customer"),
        ("Gross fraud loss", f"${loss:,.0f}", f"{loss / spend * 1e4:.2f} bps of ${spend / 1e6:,.1f}m spend"),
        ("Prevented by card block", f"${fr[fr.outcome == 'PREVENTED'].amount.sum():,.0f}", "later fraud on blocked cards"),
        ("Alerts within 8h SLA", f"{q.loc['FIFO', 'pct_within_sla']:.1f}%",
         f"risk-ordered queue: {q.loc['RISK', 'pct_within_sla']:.1f}% (SIMULATED)"),
        ("Regulated disputes on time", f"{reg.within_deadline.mean():.1%}", f"{len(reg):,} on Reg Z / Reg E clock (SIMULATED)"),
    ]


def _findings(d: dict) -> list[str]:
    t = d["tuning"]
    t18 = t[t.year == load_config()["data"]["tuning_year"]].set_index(t[t.year == load_config()["data"]["tuning_year"]].configuration.str[:2])
    q = d["queue"].set_index("discipline")
    c = d["capacity"]
    hit = c[c.pct_within_sla >= 95].sort_values(["fte", "pct_within_sla"], ascending=[True, False]).iloc[0]
    cur = c.iloc[0]
    return [
        f"<b>Rule tuning:</b> scoring rules instead of alerting on any single rule cut 2018 alert volume "
        f"{(1 - t18.loc['v1', 'alerts'] / t18.loc['v0', 'alerts']):.0%} ({t18.loc['v0', 'alerts']:,} to {t18.loc['v1', 'alerts']:,}) "
        f"while still catching {t18.loc['v1', 'fraud_cards_caught']} fraud cards (vs {t18.loc['v0', 'fraud_cards_caught']}).",
        f"<b>Queue order (no cost):</b> working alerts by expected loss instead of first-in-first-out lifts SLA "
        f"{q.loc['FIFO', 'pct_within_sla']}% to {q.loc['RISK', 'pct_within_sla']}% and cuts the median wait on real fraud "
        f"{q.loc['FIFO', 'confirmed_fraud_median_wait_h']}h to {q.loc['RISK', 'confirmed_fraud_median_wait_h']}h (SIMULATED timing).",
        f"<b>Capacity:</b> 95% SLA needs {hit.analyst_shifts_per_week} analyst-shifts/week ({hit.roster.split(' ', 1)[1]}) "
        f"vs {cur.analyst_shifts_per_week} today; it reaches {hit.pct_within_sla}% within SLA.",
        "<b>Rule governance:</b> R07 odd-hour has a 0% hit rate in both years: a candidate to retire.",
    ]


def build(screenshots: bool = False) -> None:
    d = load()
    figs = figures(d)
    DOCS.mkdir(exist_ok=True)
    img = DOCS / "img"
    img.mkdir(exist_ok=True)
    for name in (() if not screenshots else ("fraud_weekly", "rule_scatter", "roster", "reg_clock", "sla_weekly", "tuning")):
        try:
            figs[name].write_image(img / f"{name}.png", width=900, height=figs[name].layout.height or 380, scale=1.5)
        except Exception as exc:  # screenshots are nice-to-have; never fail the pipeline on them
            log.warning("PNG export skipped (%s)", exc)

    def div(name):
        return figs[name].to_html(full_html=False, include_plotlyjs=False, config={"displaylogo": False, "responsive": True})

    tiles = "".join(f'<div class="tile"><div class="tl">{html.escape(a)}</div><div class="tv">{b}</div>'
                    f'<div class="ts">{html.escape(c)}</div></div>' for a, b, c in _tiles(d))
    findings = "".join(f"<li>{x}</li>" for x in _findings(d))
    rules = d["rules"].assign(hit_rate=lambda r: (r.hit_rate * 100).round(1),
                              analyst_hours=lambda r: r.analyst_hours.round(0),
                              fraud_amount=lambda r: r.fraud_amount.round(0))
    rule_tbl = rules.rename(columns={"primary_rule": "Primary rule", "alerts": "Alerts", "tp": "True positives",
                                     "hit_rate": "Hit rate %", "fraud_amount": "Fraud $ in window",
                                     "analyst_hours": "Analyst hours (SIM)"}).to_html(index=False, classes="tbl", border=0)
    tuning_tbl = d["tuning"].to_html(index=False, classes="tbl", border=0)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    page = TEMPLATE.format(
        year=d["year"], tiles=tiles, findings=findings, stamp=stamp,
        alerts_weekly=div("alerts_weekly"), hit_rate_weekly=div("hit_rate_weekly"), fraud_weekly=div("fraud_weekly"),
        rule_scatter=div("rule_scatter"), tuning=div("tuning"), rule_tbl=rule_tbl, tuning_tbl=tuning_tbl,
        sla_weekly=div("sla_weekly"), backlog=div("backlog"), capacity=div("capacity"), roster=div("roster"),
        dispute_reasons=div("dispute_reasons"), reg_clock=div("reg_clock"),
    )
    (DOCS / "index.html").write_text(page, encoding="utf-8")
    log.info("  dashboard written: %s", DOCS / "index.html")


TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Card Fraud &amp; Disputes Ops MI</title>
<script src="https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2.35.2/plotly.min.js"></script>
<style>
:root{{--bg:#f9f9f9;--card:#fff;--ink:#191919;--ink2:#666;--line:#e7e7e7;--accent:#257de0}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,"Segoe UI",sans-serif}}
header{{padding:20px 24px 0;max-width:1240px;margin:0 auto}} h1{{font-size:22px;margin:0 0 4px}}
.sub{{color:var(--ink2);font-size:13px;margin:0 0 14px;line-height:1.5}}
.badge{{display:inline-block;background:#fff4d6;color:#7a5200;border-radius:4px;padding:1px 6px;font-size:12px;font-weight:600}}
nav{{display:flex;gap:4px;border-bottom:1px solid var(--line);max-width:1240px;margin:0 auto;padding:0 24px;overflow-x:auto}}
nav button{{background:none;border:0;padding:10px 14px;font:inherit;font-size:14px;color:var(--ink2);cursor:pointer;border-bottom:2px solid transparent;white-space:nowrap}}
nav button.on{{color:var(--ink);border-bottom-color:var(--accent);font-weight:600}}
main{{max-width:1240px;margin:0 auto;padding:16px 24px 40px}} section{{display:none}} section.on{{display:block}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:16px}}
.tile{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}}
.tl{{font-size:12px;color:var(--ink2)}} .tv{{font-size:26px;font-weight:600;margin:4px 0}} .ts{{font-size:12px;color:var(--ink2)}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,520px),1fr));gap:12px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 10px;min-width:0;overflow-x:auto}}
.full{{grid-column:1/-1}} ul.find{{margin:0;padding-left:18px;line-height:1.6;font-size:14px}}
h2{{font-size:15px;margin:6px 4px 8px}} .note{{font-size:12px;color:var(--ink2);margin:6px 4px}}
table.tbl{{border-collapse:collapse;font-size:13px;width:100%;font-variant-numeric:tabular-nums}}
table.tbl th{{text-align:left;color:var(--ink2);font-weight:600;border-bottom:1px solid #c2c2c2;padding:6px 8px}}
table.tbl td{{border-bottom:1px solid var(--line);padding:6px 8px}}
footer{{max-width:1240px;margin:0 auto;padding:0 24px 30px;color:var(--ink2);font-size:12px}}
a{{color:var(--accent)}}
@media (max-width:600px){{header,main,nav,footer{{padding-left:16px;padding-right:16px}} .tv{{font-size:22px}}}}
</style></head><body>
<header><h1>Card Fraud &amp; Disputes Operations MI</h1>
<p class="sub">Alert-to-resolution analytics for a US consumer card portfolio. Reporting year {year} (calendar year; rules tuned on 2018). Weekly charts use ISO weeks.
Transactions, alerts and fraud labels are <b>real synthetic data</b> (IBM TabFormer); analyst operations, claims and dispute handling are
<span class="badge">SIMULATED</span>. Source: BigQuery marts. <a href="https://github.com/e-saidha/card-fraud-disputes-ops-mi">Code &amp; method on GitHub</a></p></header>
<nav><button class="on" data-t="t1">1 · Executive summary</button><button data-t="t2">2 · Detection effectiveness</button><button data-t="t3">3 · Operations &amp; disputes</button></nav>
<main>
<section id="t1" class="on"><div class="tiles">{tiles}</div>
<div class="grid"><div class="card full"><h2>Key findings</h2><ul class="find">{findings}</ul></div>
<div class="card">{alerts_weekly}</div><div class="card">{hit_rate_weekly}</div><div class="card full">{fraud_weekly}</div></div></section>
<section id="t2"><div class="grid"><div class="card full">{rule_scatter}<p class="note">Each alert is owned by its highest-weight rule. Hit rate = share of alerts whose card had a fraud-labelled transaction within 24h. Hover for analyst hours.</p></div>
<div class="card full"><h2>Rule performance {year}</h2>{rule_tbl}</div>
<div class="card">{tuning}</div><div class="card"><h2>Tuning configurations (2018 tuning year, 2019 out-of-sample)</h2>{tuning_tbl}</div></div></section>
<section id="t3"><div class="grid"><div class="card">{sla_weekly}</div><div class="card">{backlog}</div>
<div class="card">{capacity}</div><div class="card">{roster}</div>
<div class="card">{dispute_reasons}</div><div class="card">{reg_clock}<p class="note">Reg Z: two complete billing cycles, max 90 days (12 CFR 1026.13(c)(2)). Reg E: 10 business days, or 45 days with provisional credit within 10 business days (12 CFR 1005.11(c)). Internal: 45-day target for disputes with no regulatory clock.</p></div></div></section>
</main><footer>Generated {stamp} by <code>python run_pipeline.py</code>. All figures from BigQuery reporting marts after data controls passed.</footer>
<script>
document.querySelectorAll('nav button').forEach(b=>b.addEventListener('click',()=>{{
 document.querySelectorAll('nav button,section').forEach(e=>e.classList.remove('on'));
 b.classList.add('on');document.getElementById(b.dataset.t).classList.add('on');
 window.dispatchEvent(new Event('resize'));}}));
</script></body></html>
"""
