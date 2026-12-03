# KPI Dictionary

Every KPI in the MI pack, dashboard and Tableau extracts, with its exact formula and grain.
Source table: `fraud_ops_mart.mart_kpi_weekly` (one row per ISO week, Mon–Sun) unless stated.
**Data type**: REAL = computed from TabFormer transactions/labels and the rules; SIMULATED = depends on the simulated operations layer (`config.yaml > simulation`).

## Detection

| KPI | Definition | Formula | Grain | Data | Why it matters |
|---|---|---|---|---|---|
| Alert volume | Alerts raised by the rule engine (after 24h consolidation per card) | `COUNT(core_alerts)` by alert week | week / rule | REAL | Drives analyst workload; the first lever in tuning |
| Alerts per 1k transactions | Alert intensity, comparable across volume changes | `alerts / txn_count * 1000` | week | REAL | Spots rule drift independent of seasonality |
| Alert hit rate | Share of alerts that were genuine fraud | `true_positive_alerts / alerts`; TP = card has a fraud-labelled txn in `[alert_ts, alert_ts + 24h]` | week / rule | REAL | Precision of detection; low hit rate = wasted analyst time + customer friction |
| Rule hit rate (tuning) | Hit rate of each primary rule in the tuning year (2018) | `core_rule_hit_rates.tuning_hit_rate` | rule | REAL | Prices expected loss for queue prioritisation without look-ahead |
| Fraud cards caught | Fraud cards with at least one true-positive alert | `COUNT(DISTINCT card) WHERE tp` / fraud cards in year | year | REAL | Coverage: how much fraud the rules see at all |
| Fraud $ detected by bank vs customer-reported | Who identified the fraud first | `SUM(amount) WHERE detected_by='BANK'` / all fraud $; bank first if the bank's block precedes the customer's claim | week (txn) | REAL txns, SIMULATED timing | Proactive detection reduces losses and customer harm |
| Gross fraud loss | Fraud $ authorised before the card was blocked | `SUM(amount) WHERE outcome != 'PREVENTED'` | week (txn) | REAL txns, SIMULATED timing | The P&L number fraud ops is held to |
| Fraud loss (bps of spend) | Loss normalised by portfolio spend | `gross_fraud_loss / spend * 10,000` (spend = purchases, amount > 0) | week | REAL / SIMULATED | Industry-standard comparable loss rate |
| Fraud prevented by block | Fraud attempted on a card after it was blocked (would be declined) | `SUM(amount) WHERE outcome='PREVENTED'` | week (txn) | REAL txns, SIMULATED timing | Value delivered by the alert-to-block process |
| Preventable (exposure-window) loss | Fraud on the card after the first true-positive alert and before the block | `SUM(amount) WHERE in_exposure_window` | week / scenario | REAL txns, SIMULATED timing | What queue speed and queue order can still save |

## Operations (SIMULATED analyst layer)

| KPI | Definition | Formula | Grain | Why it matters |
|---|---|---|---|---|
| Cases created / worked / auto-closed | One case per alert; auto-closed when the card was already blocked | counts by `status` | week / day | Workload and duplicate-alert waste |
| % within SLA | Alerts closed within 8 elapsed hours of being raised | `COUNTIF(closed_ts <= created_ts + 8h) / cases_created` | week / day | Customer protection; core service level |
| Average handling time (AHT) | Analyst minutes per worked case | `AVG(handling_minutes) WHERE status='WORKED'` | week | Capacity planning input |
| Backlog | Open cases at the period end (Sunday 23:59:59 / end of day) | `COUNT(created <= t AND (closed IS NULL OR closed > t))` | week / day | Leading indicator of SLA failure |
| Ageing buckets | Backlog split by age: 0–4h, 4–8h, 8–24h, >24h | `DATETIME_DIFF(t, created_ts)` bucketed | week | Shows whether backlog is fresh or stale |
| Productivity | Worked cases per productive analyst hour | `cases_worked / productive_hours` | week | Efficiency, not just effort |
| Capacity vs demand (utilisation) | Hours of alert work arriving vs productive hours available | `demand_hours / productive_hours`; productive = scheduled × queue-time share | day / week | > 100% means backlog grows; sustained > ~90% means SLA risk |
| Analysts needed for 95% SLA | Smallest tested roster that reaches 95% within SLA | `docs/queue_analysis.md` scenario table | year | Resourcing case |

## Disputes (SIMULATED)

| KPI | Definition | Formula | Grain | Why it matters |
|---|---|---|---|---|
| Disputes received by reason | Fraud claims (bank-detected / customer-reported) and non-fraud disputes (goods not received, amount differs, cancelled recurring, duplicate, not as described) | `COUNT(*)` by `reason_group` | week / month | Demand and root-cause mix |
| % regulated disputes within deadline | Disputes on a Reg Z or Reg E clock resolved compliantly | `COUNTIF(within_deadline) / COUNT(*) WHERE regulatory_clock IN ('REG_Z','REG_E')`; compliant = resolved by deadline AND (Reg Z) acknowledged within 30 days or resolved within them AND (Reg E, if > 10 business days) provisional credit within 10 business days | week / month | Regulatory breach = conduct risk; target 100% |
| Regulatory deadline | Reg Z: end of 2nd complete billing cycle after receipt, max 90 days. Reg E: 10 business days, or 45 days with provisional credit. Internal: 45 days | `deadline_date` | dispute | The clock every case is managed to |
| Days to resolve | Calendar days from receipt to resolution | `resolved_date - received_date` | dispute | Customer experience, cost |
| Credits / recoveries / write-offs | Credited to customer; recovered from merchant via chargeback; remainder written off | `credit_amount`, `recovered_amount`, `credit - recovered` | week / month | Net cost of disputes and fraud |
| Late notice | Claim received > 60 days after the first statement showing the transaction | `received_date > statement_date + 60` | dispute | Affects liability and whether the regulatory process applies |

## Controls

| KPI | Definition | Source |
|---|---|---|
| Controls passed | Checks with `status = PASS` for the run / total | `fraud_ops_controls.control_log` |
| Report status | DRAFT → CHECKED (all critical controls pass) → APPROVED (named sign-off) | `fraud_ops_controls.report_status` |
