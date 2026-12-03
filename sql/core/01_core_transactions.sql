-- =====================================================================
-- CORE: transaction fact + behavioural features used by the detection rules
-- Grain: one row per transaction. Every feature looks only at the PAST
-- (or the same timestamp) - nothing a real-time system could not know.
--   cnt_1h          txns on the card in (t-3600s, t]        (velocity)
--   err_prior_24h   auth-error txns on the card in (t-24h, t], excluding this one
--   b_n/b_avg/b_std cardholder purchases over calendar days d-90 .. d-1
--   b_night_share   share of those purchases made 00:00-04:59
--   new_mcc/new_geo first calendar day the cardholder used this MCC / state-or-country
-- =====================================================================
DROP TABLE IF EXISTS {core}.core_transactions;  -- partition spec cannot change in place
CREATE TABLE {core}.core_transactions
PARTITION BY RANGE_BUCKET(txn_yyyymm, GENERATE_ARRAY(201701, 202101, 1))
CLUSTER BY card_key
OPTIONS (description = 'Transaction fact with rule features. Contains the fraud LABEL - rules read v_txn_features (label-free).') AS
WITH user_day AS (            -- one row per cardholder-day with any activity
  SELECT
    user_id, txn_date,
    COUNTIF(amount > 0)                                    AS n,
    SUM(IF(amount > 0, CAST(amount AS FLOAT64), 0))        AS s,
    SUM(IF(amount > 0, POW(CAST(amount AS FLOAT64), 2), 0)) AS ss,
    COUNTIF(amount > 0 AND EXTRACT(HOUR FROM txn_ts) < 5)  AS night
  FROM {staging}.stg_transactions
  GROUP BY user_id, txn_date
),
baseline AS (                 -- trailing 90 calendar days, excluding the current day
  SELECT
    user_id, txn_date,
    IFNULL(SUM(n)     OVER w, 0) AS b_n,
    IFNULL(SUM(s)     OVER w, 0) AS b_s,
    IFNULL(SUM(ss)    OVER w, 0) AS b_ss,
    IFNULL(SUM(night) OVER w, 0) AS b_night
  FROM user_day
  WINDOW w AS (PARTITION BY user_id ORDER BY UNIX_DATE(txn_date) RANGE BETWEEN 90 PRECEDING AND 1 PRECEDING)
)
SELECT
  t.*,
  EXTRACT(HOUR FROM t.txn_ts)                                                  AS txn_hour,
  COUNT(*) OVER card_1h                                                        AS cnt_1h,
  SUM(IF(t.has_auth_error, 1, 0)) OVER card_24h - IF(t.has_auth_error, 1, 0)   AS err_prior_24h,
  b.b_n,
  SAFE_DIVIDE(b.b_s, b.b_n)                                                    AS b_avg,
  SQRT(GREATEST(SAFE_DIVIDE(b.b_ss - POW(b.b_s, 2) / NULLIF(b.b_n, 0), b.b_n - 1), 0)) AS b_std,
  SAFE_DIVIDE(b.b_night, b.b_n)                                                AS b_night_share,
  t.txn_date = MIN(t.txn_date) OVER (PARTITION BY t.user_id, t.mcc)            AS new_mcc,
  t.merchant_state IS NOT NULL
    AND t.txn_date = MIN(t.txn_date) OVER (PARTITION BY t.user_id, t.merchant_state) AS new_geo
FROM {staging}.stg_transactions t
JOIN baseline b USING (user_id, txn_date)
WINDOW
  card_1h  AS (PARTITION BY t.card_key ORDER BY t.txn_epoch RANGE BETWEEN 3599  PRECEDING AND CURRENT ROW),
  card_24h AS (PARTITION BY t.card_key ORDER BY t.txn_epoch RANGE BETWEEN 86399 PRECEDING AND CURRENT ROW);

-- Label-free view: the ONLY input the detection rules are allowed to read.
CREATE OR REPLACE VIEW {core}.v_txn_features AS
SELECT * EXCEPT (is_fraud) FROM {core}.core_transactions;
