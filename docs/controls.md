# Data controls, sign-off and the deliberate-failure demo

Code: [`src/controls.py`](../src/controls.py) · Log table: `fraud_ops_controls.control_log` · Status table: `fraud_ops_controls.report_status`

## The 13 checks (run before every publish)
| ID | Check | Severity | What it evidences |
|---|---|---|---|
| C01 | Source → raw row count | CRITICAL | BigQuery holds exactly the rows the local slice kept (vs `data/profile/source_profile.json`) |
| C02 | Raw → staging rows (staging + rejects = raw) | CRITICAL | No row silently dropped while typing |
| C03 | Raw → staging amount | CRITICAL | Dollar total after cleaning `$` strings = source profile ($221,298,744.15) |
| C04 | Staging → core rows | CRITICAL | No fan-out or loss from feature joins |
| C05 | Staging → core amount | CRITICAL | Same dollars in the fact table |
| C06 | Every alert has exactly one case | CRITICAL | 1:1 alert-to-case: nothing unworked or double-counted |
| C07 | No orphan disputes | CRITICAL | Every dispute links to a real transaction |
| C08 | No duplicate keys | CRITICAL | txn_id, alert_id, case_id, dispute_id unique |
| C09 | Valid date ranges | CRITICAL | Txns inside the slice; cases closed after creation; disputes received after the txn and resolved after receipt |
| C10 | KPI tie-back: alerts | CRITICAL | Σ weekly alerts in the mart = alert table |
| C11 | KPI tie-back: spend | CRITICAL | Σ weekly spend in the mart = core transactions |
| C12 | Rules are label-free | CRITICAL | Static scan: the rule SQL never references `is_fraud` or the labelled table |
| C13 | Fraud outcome completeness | WARNING | Every labelled fraud txn has an outcome |

**Lifecycle:** each run writes `DRAFT` → all critical checks pass → `CHECKED` → `--approve "Name"` → `APPROVED`. A critical failure leaves the report in `DRAFT`, writes the reason to `report_status`, exits with code 1, and produces **no** pack, CSVs or dashboard.

## Deliberate failure: proof the gate works
`python run_pipeline.py --week 2019-26 --inject-failure` duplicates one case into a corrupted copy of the cases table and points the linkage checks at it. Captured output from the final verified run:

```text
Run 20261203T121928-a1fe6c for week 2019-W26
INJECTING FAILURE: duplicating one case into {controls}.core_cases_corrupted
C01 Source -> raw row count                       PASS     expected=5,168,913.00 actual=5,168,913.00
C02 Raw -> staging row reconciliation             PASS     expected=5,168,913.00 actual=5,168,913.00
C03 Raw -> staging amount reconciliation          PASS     expected=221,298,744.15 actual=221,298,744.15
C04 Staging -> core row reconciliation            PASS     expected=5,168,913.00 actual=5,168,913.00
C05 Staging -> core amount reconciliation         PASS     expected=221,298,744.15 actual=221,298,744.15
C06 Every alert has exactly one case              ** FAIL ** expected=19,492.00 actual=19,491.00
C07 No orphan disputes                            PASS     expected=0.00 actual=0.00
C08 No duplicate keys                             ** FAIL ** expected=0.00 actual=1.00
C09 Valid date ranges                             PASS     expected=0.00 actual=0.00
C10 KPI tie-back: weekly alerts = core alerts     PASS     expected=19,453.00 actual=19,453.00
C11 KPI tie-back: weekly spend = core spend       PASS     expected=164,013,255.02 actual=164,013,255.02
C12 Detection rules are label-free                PASS     expected=0.00 actual=0.00
C13 Fraud outcome completeness                    PASS     expected=4,578.00 actual=4,578.00
PUBLISHING BLOCKED - status remains DRAFT. Failed: C06 Every alert has exactly one case, C08 No duplicate keys
See <gcp-project>.fraud_ops_controls.control_log for run_id=20261203T121928-a1fe6c
exit=1
```
Two independent checks caught the same defect (C06 linkage, C08 uniqueness). Status stayed DRAFT, and nothing was published.

## Real issues the controls work surfaced during development
1. **The BigQuery sandbox silently dropped historical partitions.** Date-partitioning staging on `txn_date` produced an empty table: the sandbox applies a 60-day *partition* expiry, so every 2017–2019 partition expired on creation. I found it when the first row counts came back at zero. Fix: integer-range partitioning on `txn_yyyymm`. C02 (raw = staging + rejects) now fails loudly if it ever happens again.
2. **A control was wrong, not the data.** C09 first failed on 158 disputes "received before their transaction". The control compared a received *date* (midnight) with a transaction *timestamp*, so same-day claims looked early. Fixed to compare dates with dates. Lesson: controls need testing too.
3. **Non-deterministic simulation.** Re-running the pipeline changed the dispute counts slightly (715 vs 704), because BigQuery returned the simulation's input rows in a different order, which shifted the seeded random draws. Every simulation input query now has an `ORDER BY`. `python -m src.verify` re-runs the simulation and matches BigQuery exactly.

## Final verified run
Full rebuild from empty datasets (`python run_pipeline.py --rebuild --week 2019-26 --sample`): **13/13 PASS**, 3.6 GB processed in BigQuery. Independent recomputation: [verification.md](verification.md) (23/23 match).
