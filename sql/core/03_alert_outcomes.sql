-- =====================================================================
-- CORE: score alerts against the fraud LABEL (after the fact).
-- This is the only place the label meets the alerts. An alert is a TRUE
-- POSITIVE if its card has a fraud-labelled transaction in
-- [alert_ts, alert_ts + {outcome_window_hours}h] - i.e. what an analyst
-- reviewing the card would confirm.
-- Also: historical hit rate per rule from the TUNING year only, used to
-- price expected loss when prioritising the queue (no look-ahead into 2019).
-- =====================================================================
CREATE OR REPLACE TABLE {core}.core_alert_outcomes AS
WITH fraud AS (
  SELECT card_key, txn_id, txn_epoch, amount
  FROM {core}.core_transactions
  WHERE is_fraud AND txn_date >= '{alert_start}'
)
SELECT
  a.alert_id,
  COUNT(f.txn_id) > 0                                   AS is_true_positive,
  COUNT(f.txn_id)                                       AS fraud_txns_in_window,
  IFNULL(SUM(f.amount), 0)                              AS fraud_amount_in_window,
  LOGICAL_OR(f.txn_id = a.txn_id) IS TRUE               AS trigger_txn_is_fraud
FROM {core}.core_alerts a
LEFT JOIN fraud f
  ON f.card_key = a.card_key
 AND f.txn_epoch BETWEEN UNIX_SECONDS(TIMESTAMP(a.alert_ts))
                     AND UNIX_SECONDS(TIMESTAMP(a.alert_ts)) + {outcome_window_hours} * 3600
GROUP BY a.alert_id;

CREATE OR REPLACE TABLE {core}.core_rule_hit_rates AS
SELECT
  a.primary_rule,
  COUNT(*)                                              AS tuning_alerts,
  COUNTIF(o.is_true_positive)                           AS tuning_true_positives,
  SAFE_DIVIDE(COUNTIF(o.is_true_positive), COUNT(*))    AS tuning_hit_rate
FROM {core}.core_alerts a
JOIN {core}.core_alert_outcomes o USING (alert_id)
WHERE EXTRACT(YEAR FROM a.alert_ts) = {tuning_year}
GROUP BY a.primary_rule;
