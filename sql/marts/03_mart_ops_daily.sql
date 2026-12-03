-- =====================================================================
-- MART: daily operations - backlog and ageing at end of day, SLA, capacity vs demand
-- =====================================================================
CREATE OR REPLACE TABLE {mart}.mart_ops_daily AS
WITH days AS (
  SELECT d AS date, DATETIME_ADD(DATETIME(DATE_ADD(d, INTERVAL 1 DAY)), INTERVAL -1 SECOND) AS eod
  FROM UNNEST(GENERATE_DATE_ARRAY('{alert_start}', '{last_week_end}')) AS d
),
backlog AS (
  SELECT d.date,
         COUNT(c.case_id)                                                         AS backlog_cases,
         COUNTIF(DATETIME_DIFF(d.eod, c.created_ts, MINUTE) >= {sla_hours} * 60)  AS backlog_past_sla
  FROM days d
  LEFT JOIN {core}.core_cases c
    ON c.created_ts <= d.eod AND (c.closed_ts IS NULL OR c.closed_ts > d.eod)
  GROUP BY 1
),
created AS (
  SELECT DATE(created_ts) AS date, COUNT(*) AS cases_created, COUNTIF(within_sla) AS within_sla,
         COUNTIF(status = 'WORKED') AS worked, COUNTIF(disposition = 'CONFIRMED_FRAUD') AS confirmed_fraud
  FROM {core}.core_cases GROUP BY 1
)
SELECT d.date, FORMAT_DATE('%G-W%V', d.date) AS iso_week, FORMAT_DATE('%a', d.date) AS weekday,
       IFNULL(cr.cases_created, 0) AS cases_created, IFNULL(cr.worked, 0) AS cases_worked,
       IFNULL(cr.confirmed_fraud, 0) AS confirmed_fraud,
       ROUND(SAFE_DIVIDE(cr.within_sla, cr.cases_created), 4) AS pct_within_sla,
       b.backlog_cases, b.backlog_past_sla,
       cap.analysts_on_shift, ROUND(cap.productive_hours, 2) AS productive_hours,
       ROUND(cap.demand_hours, 2) AS demand_hours, cap.utilisation
FROM days d
LEFT JOIN created cr USING (date)
LEFT JOIN backlog b USING (date)
LEFT JOIN {core}.core_capacity_daily cap ON DATE(cap.date) = d.date
ORDER BY d.date;
