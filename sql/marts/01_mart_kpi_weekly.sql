-- =====================================================================
-- MART: weekly KPI table - one row per ISO week (Mon-Sun). Feeds the MI pack,
-- dashboard and Tableau extract. Definitions: KPI_DICTIONARY.md
-- Weeks: 2018-W01 (2018-01-01) .. 2019-W52 (2019-12-23..29).
-- Each KPI is attributed to the week of its own event date:
--   detection -> transaction / alert week; operations -> case created week
--   (backlog = position at the Sunday 23:59:59 week end); disputes -> received week.
-- =====================================================================
CREATE OR REPLACE TABLE {mart}.mart_kpi_weekly AS
WITH weeks AS (
  SELECT week_start, DATE_ADD(week_start, INTERVAL 6 DAY) AS week_end,
         DATETIME_ADD(DATETIME(DATE_ADD(week_start, INTERVAL 7 DAY)), INTERVAL -1 SECOND) AS week_end_ts,
         FORMAT_DATE('%G-W%V', week_start) AS iso_week
  FROM UNNEST(GENERATE_DATE_ARRAY('{alert_start}', '{last_week_start}', INTERVAL 1 WEEK)) AS week_start
),
txn AS (
  SELECT DATE_TRUNC(txn_date, ISOWEEK) AS week_start,
         COUNT(*)                                    AS txn_count,
         SUM(IF(amount > 0, amount, 0))              AS spend,
         COUNTIF(is_fraud)                           AS fraud_txns,
         SUM(IF(is_fraud, amount, 0))                AS fraud_amount
  FROM {core}.core_transactions
  WHERE txn_date BETWEEN '{alert_start}' AND '{last_week_end}'
  GROUP BY 1
),
fraud AS (
  SELECT DATE_TRUNC(DATE(txn_ts), ISOWEEK) AS week_start,
         SUM(IF(detected_by = 'BANK', amount, 0))              AS fraud_amount_bank_detected,
         SUM(IF(detected_by = 'CUSTOMER', amount, 0))          AS fraud_amount_customer_reported,
         SUM(IF(outcome = 'PREVENTED', amount, 0))             AS fraud_amount_prevented,
         SUM(IF(outcome != 'PREVENTED', amount, 0))            AS gross_fraud_loss,
         SUM(IF(in_exposure_window, amount, 0))                AS exposure_window_loss
  FROM {core}.core_fraud_outcomes
  GROUP BY 1
),
alerts AS (
  SELECT DATE_TRUNC(a.alert_date, ISOWEEK) AS week_start,
         COUNT(*)                                    AS alerts,
         COUNTIF(o.is_true_positive)                 AS true_positive_alerts
  FROM {core}.core_alerts a JOIN {core}.core_alert_outcomes o USING (alert_id)
  GROUP BY 1
),
cases AS (
  SELECT DATE_TRUNC(DATE(created_ts), ISOWEEK) AS week_start,
         COUNT(*)                                             AS cases_created,
         COUNTIF(status = 'WORKED')                           AS cases_worked,
         COUNTIF(status LIKE 'AUTO_CLOSED%')                  AS cases_auto_closed,
         COUNTIF(within_sla)                                  AS cases_within_sla,
         COUNTIF(disposition = 'CONFIRMED_FRAUD')             AS cases_confirmed_fraud,
         AVG(IF(status = 'WORKED', handling_minutes, NULL))   AS avg_handling_minutes,
         SUM(IF(status = 'WORKED', handling_minutes, 0)) / 60 AS handling_hours
  FROM {core}.core_cases GROUP BY 1
),
backlog AS (                -- open cases at each week end, with ageing buckets
  SELECT w.week_start,
         COUNT(c.case_id)                                                                    AS backlog_cases,
         COUNTIF(DATETIME_DIFF(w.week_end_ts, c.created_ts, MINUTE) < 4 * 60)               AS backlog_0_4h,
         COUNTIF(DATETIME_DIFF(w.week_end_ts, c.created_ts, MINUTE) BETWEEN 4 * 60 AND 8 * 60 - 1)  AS backlog_4_8h,
         COUNTIF(DATETIME_DIFF(w.week_end_ts, c.created_ts, MINUTE) BETWEEN 8 * 60 AND 24 * 60 - 1) AS backlog_8_24h,
         COUNTIF(DATETIME_DIFF(w.week_end_ts, c.created_ts, MINUTE) >= 24 * 60)             AS backlog_24h_plus
  FROM weeks w
  LEFT JOIN {core}.core_cases c
    ON c.created_ts <= w.week_end_ts AND (c.closed_ts IS NULL OR c.closed_ts > w.week_end_ts)
  GROUP BY 1
),
capacity AS (
  SELECT DATE_TRUNC(DATE(date), ISOWEEK) AS week_start,
         SUM(productive_hours) AS productive_hours, SUM(demand_hours) AS demand_hours
  FROM {core}.core_capacity_daily GROUP BY 1
),
disputes AS (
  SELECT DATE_TRUNC(DATE(received_date), ISOWEEK) AS week_start,
         COUNT(*)                                            AS disputes_received,
         COUNTIF(dispute_type = 'FRAUD')                     AS fraud_claims,
         COUNTIF(dispute_type = 'NON_FRAUD')                 AS non_fraud_disputes,
         COUNTIF(regulatory_clock != 'INTERNAL')             AS disputes_on_reg_clock,
         COUNTIF(regulatory_clock != 'INTERNAL' AND within_deadline) AS disputes_reg_within_deadline,
         COUNTIF(within_deadline)                            AS disputes_within_deadline,
         AVG(days_to_resolve)                                AS avg_days_to_resolve,
         SUM(credit_amount)                                  AS dispute_credits,
         SUM(recovered_amount)                               AS dispute_recoveries,
         SUM(write_off_amount)                               AS dispute_write_offs
  FROM {core}.core_disputes GROUP BY 1
)
SELECT
  w.iso_week, w.week_start, w.week_end,
  -- Detection
  t.txn_count, ROUND(t.spend, 2) AS spend, t.fraud_txns, ROUND(t.fraud_amount, 2) AS fraud_amount,
  IFNULL(a.alerts, 0) AS alerts, IFNULL(a.true_positive_alerts, 0) AS true_positive_alerts,
  ROUND(SAFE_DIVIDE(a.true_positive_alerts, a.alerts), 4)                 AS alert_hit_rate,
  ROUND(SAFE_DIVIDE(a.alerts, t.txn_count) * 1000, 3)                     AS alerts_per_1k_txns,
  ROUND(IFNULL(f.fraud_amount_bank_detected, 0), 2)                       AS fraud_amount_bank_detected,
  ROUND(IFNULL(f.fraud_amount_customer_reported, 0), 2)                   AS fraud_amount_customer_reported,
  ROUND(SAFE_DIVIDE(f.fraud_amount_bank_detected,
        f.fraud_amount_bank_detected + f.fraud_amount_customer_reported), 4) AS bank_detected_share,
  ROUND(IFNULL(f.fraud_amount_prevented, 0), 2)                           AS fraud_amount_prevented,
  ROUND(IFNULL(f.gross_fraud_loss, 0), 2)                                 AS gross_fraud_loss,
  ROUND(SAFE_DIVIDE(IFNULL(f.gross_fraud_loss, 0), t.spend) * 10000, 3)   AS fraud_loss_bps,
  ROUND(IFNULL(f.exposure_window_loss, 0), 2)                             AS exposure_window_loss,
  -- Operations
  IFNULL(c.cases_created, 0) AS cases_created, IFNULL(c.cases_worked, 0) AS cases_worked,
  IFNULL(c.cases_auto_closed, 0) AS cases_auto_closed, IFNULL(c.cases_confirmed_fraud, 0) AS cases_confirmed_fraud,
  ROUND(SAFE_DIVIDE(c.cases_within_sla, c.cases_created), 4)              AS pct_within_sla,
  ROUND(c.avg_handling_minutes, 1)                                        AS avg_handling_minutes,
  b.backlog_cases, b.backlog_0_4h, b.backlog_4_8h, b.backlog_8_24h, b.backlog_24h_plus,
  ROUND(cap.productive_hours, 1) AS productive_hours, ROUND(cap.demand_hours, 1) AS demand_hours,
  ROUND(SAFE_DIVIDE(cap.demand_hours, cap.productive_hours), 3)           AS capacity_utilisation,
  ROUND(SAFE_DIVIDE(c.cases_worked, cap.productive_hours), 2)             AS cases_per_productive_hour,
  -- Disputes
  IFNULL(d.disputes_received, 0) AS disputes_received, IFNULL(d.fraud_claims, 0) AS fraud_claims,
  IFNULL(d.non_fraud_disputes, 0) AS non_fraud_disputes,
  IFNULL(d.disputes_on_reg_clock, 0) AS disputes_on_reg_clock,
  ROUND(SAFE_DIVIDE(d.disputes_reg_within_deadline, d.disputes_on_reg_clock), 4) AS pct_reg_within_deadline,
  ROUND(SAFE_DIVIDE(d.disputes_within_deadline, d.disputes_received), 4)  AS pct_all_within_target,
  ROUND(d.avg_days_to_resolve, 1)                                         AS avg_days_to_resolve,
  ROUND(IFNULL(d.dispute_credits, 0), 2) AS dispute_credits,
  ROUND(IFNULL(d.dispute_recoveries, 0), 2) AS dispute_recoveries,
  ROUND(IFNULL(d.dispute_write_offs, 0), 2) AS dispute_write_offs
FROM weeks w
LEFT JOIN txn t USING (week_start)
LEFT JOIN fraud f USING (week_start)
LEFT JOIN alerts a USING (week_start)
LEFT JOIN cases c USING (week_start)
LEFT JOIN backlog b USING (week_start)
LEFT JOIN capacity cap USING (week_start)
LEFT JOIN disputes d USING (week_start)
ORDER BY w.week_start;
