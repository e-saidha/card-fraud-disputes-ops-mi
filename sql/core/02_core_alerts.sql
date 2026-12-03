-- =====================================================================
-- CORE: rule engine -> alerts            (reads v_txn_features: NO fraud label)
-- 1. Score every purchase against 7 interpretable rules (weights in config.yaml).
-- 2. Flag a purchase when risk_score >= {score_threshold}.
-- 3. Consolidate: a flag on a card with another flag in the previous
--    {consolidation_hours}h joins that open alert instead of raising a new one,
--    so analysts work one alert per burst of suspicious activity.
-- =====================================================================
CREATE OR REPLACE TABLE {core}.core_alerts
CLUSTER BY card_key
OPTIONS (description = 'One row per alert raised by the rule engine (label-free).') AS
WITH scored AS (
  SELECT
    txn_id, card_key, user_id, card_id, txn_ts, txn_epoch, txn_date, amount, channel, merchant_state, mcc, is_foreign,
    amount > 0 AND cnt_1h >= {R01_VELOCITY__min_txns_1h}                                     AS r01,
    amount > 0 AND b_n >= {R02_AMOUNT_SPIKE__min_history_txns} AND amount >= {R02_AMOUNT_SPIKE__min_amount}
      AND amount > b_avg * {R02_AMOUNT_SPIKE__multiple_of_avg}
      AND amount > b_avg + {R02_AMOUNT_SPIKE__z_score} * b_std                               AS r02,
    amount > 0 AND new_mcc AND amount >= {R03_NEW_MCC__min_amount}                           AS r03,
    amount > 0 AND new_geo AND amount >= {R04_NEW_GEO__min_amount}                           AS r04,
    amount > 0 AND is_card_not_present AND amount >= {R05_CNP_HIGH__min_amount}              AS r05,
    amount > 0 AND err_prior_24h >= {R06_AUTH_ERRORS__min_errors_24h}                        AS r06,
    amount > 0 AND txn_hour < {R07_ODD_HOUR__end_hour} AND amount >= {R07_ODD_HOUR__min_amount}
      AND b_n >= 20 AND b_night_share < {R07_ODD_HOUR__max_night_share}                      AS r07
  FROM {core}.v_txn_features
  WHERE txn_date >= '{alert_start}'
),
weighted AS (
  SELECT *,
    IF(r01, {R01_VELOCITY__weight}, 0) + IF(r02, {R02_AMOUNT_SPIKE__weight}, 0) + IF(r03, {R03_NEW_MCC__weight}, 0)
    + IF(r04, {R04_NEW_GEO__weight}, 0) + IF(r05, {R05_CNP_HIGH__weight}, 0) + IF(r06, {R06_AUTH_ERRORS__weight}, 0)
    + IF(r07, {R07_ODD_HOUR__weight}, 0)
    + IF(is_foreign AND (r01 OR r02 OR r03 OR r04 OR r05 OR r06 OR r07), {cross_border_bonus}, 0) AS raw_score
  FROM scored
),
flagged AS (
  SELECT *,
    LEAST(raw_score, 100) AS risk_score,
    ARRAY_TO_STRING(ARRAY(SELECT x FROM UNNEST([
      IF(r01, 'R01_VELOCITY', NULL), IF(r02, 'R02_AMOUNT_SPIKE', NULL), IF(r03, 'R03_NEW_MCC', NULL),
      IF(r04, 'R04_NEW_GEO', NULL), IF(r05, 'R05_CNP_HIGH', NULL), IF(r06, 'R06_AUTH_ERRORS', NULL),
      IF(r07, 'R07_ODD_HOUR', NULL)]) AS x WHERE x IS NOT NULL), '|') AS rules_fired,
    -- primary rule = highest-weight rule that fired (ties -> lowest rule number)
    CASE
      WHEN r05 THEN 'R05_CNP_HIGH'   WHEN r02 THEN 'R02_AMOUNT_SPIKE' WHEN r04 THEN 'R04_NEW_GEO'
      WHEN r03 THEN 'R03_NEW_MCC'    WHEN r01 THEN 'R01_VELOCITY'     WHEN r06 THEN 'R06_AUTH_ERRORS'
      ELSE 'R07_ODD_HOUR' END AS primary_rule,
    txn_epoch - LAG(txn_epoch) OVER (PARTITION BY card_key ORDER BY txn_epoch, txn_id) AS secs_since_prev_flag
  FROM weighted
  WHERE raw_score >= {score_threshold}
),
grouped AS (                 -- running alert number per card for consolidation
  SELECT *,
    SUM(IF(secs_since_prev_flag IS NULL OR secs_since_prev_flag > {consolidation_hours} * 3600, 1, 0))
      OVER (PARTITION BY card_key ORDER BY txn_epoch, txn_id) AS alert_seq
  FROM flagged
)
SELECT
  CONCAT('A', CAST(ARRAY_AGG(txn_id ORDER BY txn_epoch, txn_id LIMIT 1)[OFFSET(0)] AS STRING)) AS alert_id,
  card_key,
  ANY_VALUE(user_id)                                                   AS user_id,
  ANY_VALUE(card_id)                                                   AS card_id,
  ARRAY_AGG(txn_id ORDER BY txn_epoch, txn_id LIMIT 1)[OFFSET(0)]      AS txn_id,       -- triggering txn
  MIN(txn_ts)                                                          AS alert_ts,
  DATE(MIN(txn_ts))                                                    AS alert_date,
  ARRAY_AGG(amount ORDER BY txn_epoch, txn_id LIMIT 1)[OFFSET(0)]      AS amount,
  ARRAY_AGG(risk_score ORDER BY txn_epoch, txn_id LIMIT 1)[OFFSET(0)]  AS risk_score,
  ARRAY_AGG(primary_rule ORDER BY txn_epoch, txn_id LIMIT 1)[OFFSET(0)] AS primary_rule,
  ARRAY_AGG(rules_fired ORDER BY txn_epoch, txn_id LIMIT 1)[OFFSET(0)] AS rules_fired,
  ARRAY_AGG(channel ORDER BY txn_epoch, txn_id LIMIT 1)[OFFSET(0)]     AS channel,
  LOGICAL_OR(is_foreign)                                               AS any_cross_border,
  COUNT(*)                                                             AS n_flagged_txns,
  SUM(amount)                                                          AS flagged_amount
FROM grouped
GROUP BY card_key, alert_seq;
