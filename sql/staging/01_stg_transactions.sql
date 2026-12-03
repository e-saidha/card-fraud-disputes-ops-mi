-- =====================================================================
-- STAGING: typed, cleaned card transactions
-- Source  : {raw}.raw_transactions (text exactly as in the Kaggle CSV)
-- Grain   : one row per source transaction (txn_id = source data-row number)
-- Cleaning: "$1,234.50"/"$-77.00" -> NUMERIC; Y/M/D + HH:MM -> DATETIME (local time);
--           "Use Chip" -> channel; multi-value "Errors?" -> one flag per error type;
--           negative amounts flagged as refunds/reversals; foreign merchants flagged.
-- Rows that fail a typed cast go to stg_transaction_rejects (controls reconcile both).
-- Partitioned by year-month (INTEGER range), clustered by user/card: rule SQL scans by card
-- over time. NB: DATE partitioning is not used because the BigQuery sandbox applies a
-- 60-day partition expiry, which silently drops 2017-2019 date partitions on creation
-- (caught by control C02 during development - see docs/controls.md).
-- =====================================================================
DROP TABLE IF EXISTS {staging}.stg_transactions;  -- partition spec cannot change in place
CREATE TABLE {staging}.stg_transactions
PARTITION BY RANGE_BUCKET(txn_yyyymm, GENERATE_ARRAY(201701, 202101, 1))
CLUSTER BY user_id, card_id
OPTIONS (description = 'Typed card transactions 2017-2019 (TabFormer slice)') AS
WITH typed AS (
  SELECT
    src_row_id                                                        AS txn_id,
    SAFE_CAST(user AS INT64)                                          AS user_id,
    SAFE_CAST(card AS INT64)                                          AS card_id,
    SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M',
      FORMAT('%s-%s-%s %s', year, LPAD(month, 2, '0'), LPAD(day, 2, '0'), time)) AS txn_ts,
    SAFE_CAST(REPLACE(REPLACE(amount, '$', ''), ',', '') AS NUMERIC)  AS amount,
    UPPER(SPLIT(use_chip, ' ')[SAFE_OFFSET(0)])                       AS channel,      -- CHIP / SWIPE / ONLINE
    merchant_name                                                     AS merchant_id,  -- tokenised id in source
    merchant_city,
    merchant_state,                                                   -- US state, a country name, or NULL (online)
    SAFE_CAST(SAFE_CAST(zip AS FLOAT64) AS INT64)                     AS merchant_zip,
    SAFE_CAST(mcc AS INT64)                                           AS mcc,
    errors                                                            AS errors_raw,
    is_fraud = 'Yes'                                                  AS is_fraud      -- LABEL: scoring only
  FROM {raw}.raw_transactions
)
SELECT
  txn_id, user_id, card_id,
  CONCAT(CAST(user_id AS STRING), '-', CAST(card_id AS STRING))       AS card_key,
  txn_ts,
  DATE(txn_ts)                                                        AS txn_date,
  EXTRACT(YEAR FROM txn_ts) * 100 + EXTRACT(MONTH FROM txn_ts)       AS txn_yyyymm,
  UNIX_SECONDS(TIMESTAMP(txn_ts))                                     AS txn_epoch,    -- for RANGE windows
  amount,
  amount < 0                                                          AS is_refund,
  channel,
  channel = 'ONLINE'                                                  AS is_card_not_present,
  merchant_id, merchant_city, merchant_state, merchant_zip, mcc,
  merchant_state IS NOT NULL AND merchant_state NOT IN (
    'AL','AK','AZ','AR','CA','CO','CT','DE','DC','FL','GA','HI','ID','IL','IN','IA','KS','KY','LA','ME',
    'MD','MA','MI','MN','MS','MO','MT','NE','NV','NH','NJ','NM','NY','NC','ND','OH','OK','OR','PA','RI',
    'SC','SD','TN','TX','UT','VT','VA','WA','WV','WI','WY','AA','AE','AP')  AS is_foreign,
  errors_raw,
  IFNULL(REGEXP_CONTAINS(errors_raw, r'Bad PIN'), FALSE)              AS err_bad_pin,
  IFNULL(REGEXP_CONTAINS(errors_raw, r'Bad CVV'), FALSE)              AS err_bad_cvv,
  IFNULL(REGEXP_CONTAINS(errors_raw, r'Bad Card Number'), FALSE)      AS err_bad_card_number,
  IFNULL(REGEXP_CONTAINS(errors_raw, r'Bad Expiration'), FALSE)       AS err_bad_expiration,
  IFNULL(REGEXP_CONTAINS(errors_raw, r'Bad Zipcode'), FALSE)          AS err_bad_zipcode,
  IFNULL(REGEXP_CONTAINS(errors_raw, r'Insufficient Balance'), FALSE) AS err_insufficient_balance,
  IFNULL(REGEXP_CONTAINS(errors_raw, r'Technical Glitch'), FALSE)     AS err_technical_glitch,
  IFNULL(REGEXP_CONTAINS(errors_raw, r'Bad (PIN|CVV|Card Number|Expiration|Zipcode)'), FALSE) AS has_auth_error,
  is_fraud
FROM typed
WHERE user_id IS NOT NULL AND card_id IS NOT NULL AND txn_ts IS NOT NULL AND amount IS NOT NULL;

-- Rows that failed typing (expected: zero). Kept so raw = staging + rejects is provable.
CREATE OR REPLACE TABLE {staging}.stg_transaction_rejects AS
SELECT r.*
FROM {raw}.raw_transactions r
WHERE SAFE_CAST(r.user AS INT64) IS NULL
   OR SAFE_CAST(r.card AS INT64) IS NULL
   OR SAFE_CAST(REPLACE(REPLACE(r.amount, '$', ''), ',', '') AS NUMERIC) IS NULL
   OR SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M',
        FORMAT('%s-%s-%s %s', r.year, LPAD(r.month, 2, '0'), LPAD(r.day, 2, '0'), r.time)) IS NULL;
