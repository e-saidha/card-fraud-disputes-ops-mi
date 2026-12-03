-- =====================================================================
-- MART: disputes - regulatory clock detail and monthly summary
-- regulatory_clock: REG_Z (credit, 12 CFR 1026.13), REG_E (debit/prepaid, 12 CFR 1005.11)
-- or INTERNAL (no regulatory clock; 45-day internal target - SIMULATED policy)
-- =====================================================================
CREATE OR REPLACE TABLE {mart}.mart_dispute_detail AS
SELECT
  dispute_id, dispute_type, reason, reason_group, detected_by, card_type, reg_regime, regulatory_clock,
  DATE(received_date) AS received_date, FORMAT_DATE('%G-W%V', DATE(received_date)) AS iso_week,
  DATE(ack_date) AS ack_date, DATE(ack_due_date) AS ack_due_date,
  DATE(provisional_credit_date) AS provisional_credit_date,
  DATE(resolved_date) AS resolved_date, DATE(deadline_date) AS deadline_date,
  DATE_DIFF(DATE(deadline_date), DATE(received_date), DAY) AS days_allowed,
  days_to_resolve, within_deadline, breach_reason, late_notice,
  n_txns, disputed_amount, customer_wins, credit_amount, recovered_amount, write_off_amount
FROM {core}.core_disputes;

CREATE OR REPLACE TABLE {mart}.mart_dispute_monthly AS
SELECT DATE_TRUNC(received_date, MONTH) AS month, reason_group, regulatory_clock,
       COUNT(*) AS disputes, COUNTIF(within_deadline) AS within_deadline,
       ROUND(SAFE_DIVIDE(COUNTIF(within_deadline), COUNT(*)), 4) AS pct_within_deadline,
       ROUND(AVG(days_to_resolve), 1) AS avg_days_to_resolve,
       ROUND(SUM(disputed_amount), 2) AS disputed_amount, ROUND(SUM(credit_amount), 2) AS credits,
       ROUND(SUM(recovered_amount), 2) AS recoveries, ROUND(SUM(write_off_amount), 2) AS write_offs
FROM {mart}.mart_dispute_detail
GROUP BY 1, 2, 3;
