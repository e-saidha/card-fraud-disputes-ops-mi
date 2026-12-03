# Rebuild the dashboard in Tableau Public (under an hour)

You will rebuild the same 3 pages as the [Plotly dashboard](https://e-saidha.github.io/card-fraud-disputes-ops-mi/) from the CSV extracts in [`outputs/tableau/`](outputs/tableau/). No prior Tableau experience assumed.

## 0. Setup (5 min)
1. Install **Tableau Public** (free desktop app): public.tableau.com → *Create* → *Download Tableau Public*.
2. Download these files from `outputs/tableau/`: `kpi_weekly.csv`, `rule_performance_monthly.csv`, `ops_daily.csv`, `dispute_detail.csv`, `capacity_scenarios.csv`.
3. Open Tableau → *Connect* → *Text file* → pick `kpi_weekly.csv`. In the data source page, click **Add** (top left) → *Text file* to add each other CSV as a **separate data source** (don't join them; they have different grains).
4. Check data types (the icon above each column): `week_start`, `date`, `received_date`, `month` = **Date**; rates (`alert_hit_rate`, `pct_within_sla`, …) = **Number (decimal)**. Right-click a rate → *Default Properties → Number Format → Percentage*.

## 1. Page 1 – Executive summary (15 min)
**KPI tiles** (one sheet each, then place them on the dashboard in a row):
- New sheet → drag `alerts` to *Text* on the Marks card → right-click → *Measure → Sum*. Filter `week_start` → *Years* → 2019. Title it "Alerts raised 2019".
- Repeat for `gross_fraud_loss` (Sum, currency format) and `fraud_amount_prevented`.
- Weighted rates need a calculated field (*Analysis → Create Calculated Field*):
  - `SLA % = SUM([cases_created]*[pct_within_sla]) / SUM([cases_created])`
  - `Hit rate = SUM([true_positive_alerts]) / SUM([alerts])`
  - `Loss bps = SUM([gross_fraud_loss]) / SUM([spend]) * 10000`

**Trends:**
- *Alerts per week*: `week_start` to Columns (right-click → *Exact date*, continuous), `SUM(alerts)` to Rows, Marks = Bar.
- *Hit rate per week*: same but `Hit rate` on Rows, Marks = Line. Add a target: *Analytics* pane → drag **Reference Line** → Constant 0.05.
- *Fraud lost vs prevented*: `week_start` on Columns; drag `Measure Values` to Rows and keep only `gross_fraud_loss` and `fraud_amount_prevented`; `Measure Names` to Color; Marks = Bar (stacked by default).

## 2. Page 2 – Detection effectiveness (15 min)
Use `rule_performance_monthly.csv`.
- *Volume vs hit rate*: `SUM(alerts)` to Columns, calculated field `Rule hit rate = SUM([true_positives])/SUM([alerts])` to Rows, `primary_rule` to **Label** and **Detail**. Filter `year` = 2019. Right-click the x-axis → *Edit Axis → Logarithmic*. Add a 5% reference line.
- *Rule table*: `primary_rule` to Rows; `Measure Values` to Text with `alerts`, `true_positives`, `Rule hit rate`, `fraud_amount_in_window`, `analyst_hours`.
- Optional: `month` on Columns + `Rule hit rate` on Rows + `primary_rule` on Color for a trend per rule (max 3–4 rules for readability).

## 3. Page 3 – Operations & disputes (15 min)
- *SLA per week* (`kpi_weekly`): `week_start` × `SLA %` line, reference line 0.95.
- *Backlog ageing*: `week_start` on Columns; Measure Values = `backlog_0_4h`, `backlog_4_8h`, `backlog_8_24h`, `backlog_24h_plus`; Measure Names on Color; stacked bars. Use a single blue palette light→dark (*Color → Edit Colors → Blue sequential*) because age is ordered.
- *Capacity vs demand*: `week_start` × Measure Values (`productive_hours`, `demand_hours`), Marks = Line. Keep **one** axis (both are hours).
- *Queue scenarios* (`capacity_scenarios.csv`): `roster` on Rows, `pct_within_sla` on Columns, `discipline` on Color, Marks = Bar; reference line at 95.
- *Regulatory clock* (`dispute_detail.csv`): calculated field `Days spare = [days_allowed] - [days_to_resolve]`. Right-click it → *Create → Bins* (size 5). Bins on Columns, `CNT(dispute_id)` on Rows, `regulatory_clock` on Color. Reference line at 0 labelled "deadline". Anything left of 0 is a breach.
- *Disputes by reason*: `reason_group` on Rows, `CNT(dispute_id)` on Columns, sorted descending.

## 4. Assemble and publish (10 min)
1. *Dashboard → New Dashboard* for each page (size: *Automatic*). Drag sheets in: tiles across the top, charts below in a 2-column grid.
2. Add a **Text** object to each page: "Transactions and fraud labels: IBM TabFormer synthetic data. Analyst operations and disputes: SIMULATED."
3. Add a `week_start` (or year) filter and *Apply to Worksheets → All using this data source*.
4. *File → Save to Tableau Public*, sign in, and copy the link into the README.

**Checks before sharing:** tiles match the Plotly dashboard (2019 alerts, hit rate, loss bps, SLA %); rates are weighted (calculated fields above), not averages of weekly percentages; one axis per chart; "SIMULATED" visible on pages 1 and 3.
