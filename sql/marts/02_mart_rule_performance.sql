-- =====================================================================
-- MART: detection effectiveness per rule and month (primary rule = owner of the alert)
-- Answers "which rules earn their analyst time?" - volume vs hit rate.
-- =====================================================================
CREATE OR REPLACE TABLE {mart}.mart_rule_performance AS
SELECT
  DATE_TRUNC(a.alert_date, MONTH)                           AS month,
  EXTRACT(YEAR FROM a.alert_date)                           AS year,
  a.primary_rule,
  COUNT(*)                                                  AS alerts,
  COUNTIF(o.is_true_positive)                               AS true_positives,
  ROUND(SAFE_DIVIDE(COUNTIF(o.is_true_positive), COUNT(*)), 4) AS hit_rate,
  ROUND(SUM(o.fraud_amount_in_window), 2)                   AS fraud_amount_in_window,
  ROUND(AVG(a.risk_score), 1)                               AS avg_risk_score,
  ROUND(SUM(IF(c.status = 'WORKED', c.handling_minutes, 0)) / 60, 1) AS analyst_hours
FROM {core}.core_alerts a
JOIN {core}.core_alert_outcomes o USING (alert_id)
JOIN {core}.core_cases c USING (alert_id)
GROUP BY 1, 2, 3;

-- Rule co-firing: how often each rule fires on an alert at all (not only as primary)
CREATE OR REPLACE TABLE {mart}.mart_rule_firing AS
SELECT EXTRACT(YEAR FROM a.alert_date) AS year, rule,
       COUNT(*) AS alerts_with_rule, COUNTIF(o.is_true_positive) AS true_positives,
       ROUND(SAFE_DIVIDE(COUNTIF(o.is_true_positive), COUNT(*)), 4) AS hit_rate
FROM {core}.core_alerts a, UNNEST(SPLIT(a.rules_fired, '|')) AS rule
JOIN {core}.core_alert_outcomes o USING (alert_id)
GROUP BY 1, 2;
