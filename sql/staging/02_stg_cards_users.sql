-- =====================================================================
-- STAGING: cards and cardholders
-- Card type drives the regulatory regime for disputes:
--   Credit           -> Regulation Z (12 CFR 1026.13)
--   Debit / Prepaid  -> Regulation E (12 CFR 1005.11)
-- PAN and CVV were dropped before load (never moved, even though synthetic).
-- =====================================================================
CREATE OR REPLACE TABLE {staging}.stg_cards AS
SELECT
  SAFE_CAST(user AS INT64)                                   AS user_id,
  SAFE_CAST(card_index AS INT64)                             AS card_id,
  CONCAT(user, '-', card_index)                              AS card_key,
  card_brand,
  card_type,
  CASE WHEN card_type = 'Credit' THEN 'REG_Z' ELSE 'REG_E' END AS reg_regime,
  has_chip = 'YES'                                           AS has_chip,
  SAFE_CAST(REPLACE(credit_limit, '$', '') AS NUMERIC)       AS credit_limit,
  SAFE.PARSE_DATE('%m/%Y', acct_open_date)                   AS acct_open_month,
  card_on_dark_web = 'Yes'                                   AS card_on_dark_web,
  -- Statement closing day 1-28, derived deterministically from the card key (SIMULATED)
  MOD(ABS(FARM_FINGERPRINT(CONCAT(user, '-', card_index))), 28) + 1 AS statement_close_day
FROM {raw}.raw_cards;

CREATE OR REPLACE TABLE {staging}.stg_users AS
SELECT
  user_id,
  SAFE_CAST(current_age AS INT64)                            AS current_age,
  gender,
  state                                                      AS home_state,
  SAFE_CAST(REPLACE(yearly_income_person, '$', '') AS NUMERIC) AS yearly_income,
  SAFE_CAST(fico_score AS INT64)                             AS fico_score,
  SAFE_CAST(num_credit_cards AS INT64)                       AS num_credit_cards
FROM {raw}.raw_users;
