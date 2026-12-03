# Card Fraud & Disputes Operations MI — Alert-to-Resolution Analytics

**A reporting system a card fraud & disputes operations team would run:** transactions → rule-based alerts → investigated cases → customer disputes, with SLA and regulatory-deadline tracking, data controls with sign-off before publishing, an automated weekly MI pack, a dashboard, and a quantified Lean improvement.

**[Live dashboard](https://e-saidha.github.io/card-fraud-disputes-ops-mi/)** · [Sample weekly MI pack (Excel)](outputs/sample_pack/MI_Pack_2019-W26.xlsx) · [KPI dictionary](KPI_DICTIONARY.md) · [Queue improvement analysis](docs/queue_analysis.md) · [Controls](docs/controls.md) · [Verification](docs/verification.md)

Stack: **BigQuery** (sandbox, SQL) · **Python** (pandas, google-cloud-bigquery, openpyxl, plotly) · GitHub Pages · Tableau-ready CSV extracts.

---

## 1. Business context
A US consumer card issuer's fraud operations team must (a) **monitor accounts** with detection rules, (b) **work alerts** within an SLA before more fraud lands on the card, (c) **resolve customer disputes** inside the **Reg Z / Reg E** deadlines, and (d) report **KPIs** to ops managers, senior leadership and auditors. Reported numbers must be **reconciled and signed off** before anyone sees them.

This project builds that end to end and asks one improvement question: *with the same team, does working the queue by expected loss instead of first-in-first-out protect customers better, and what roster reaches a 95% SLA?*

## 2. Key results (calendar year 2019, rules tuned on 2018)

| Area | Result | Data |
|---|---|---|
| Detection | **8,606 alerts** (23.6/day) on 1.72M transactions; **5.8% hit rate**; **93.0%** of fraud cards caught (227/244) | REAL |
| Rule tuning | Scoring rules instead of "any rule alerts" cut alert volume **80%** (53,552 → 10,886 in 2018) while still catching **255 of 269** fraud cards (262 with no scoring) | REAL |
| Rule governance | R07 odd-hour rule: **0% hit rate** in both years → candidate to retire; R05 high-value CNP: 0.1% | REAL |
| Fraud outcome | **$135k** of fraud attempts prevented by card blocks vs **$30.6k** lost before the block (**3.72 bps** of $82.2m spend); **85.8%** of fraud $ detected by the bank before the customer reported it | REAL txns, SIMULATED timing |
| Operations | Current roster closes **62.8%** of alerts within the 8h SLA; risk-prioritised queue → **74.6%**, median wait on genuine fraud **1.6h → 0.5h (−68%)** at zero cost | SIMULATED |
| Capacity | 95% SLA needs **coverage, not headcount**: + weekend late + night shift (21 vs 12 analyst-shifts/week) → ~100% within SLA | SIMULATED |
| Disputes | **98.4%** of regulated disputes resolved within the Reg Z / Reg E deadline | SIMULATED |
| Controls | **13 automated checks** every run; injected duplicate case caught (C06, C08) and publishing blocked | — |
| Verification | **23/23 headline numbers** recomputed independently in pandas match BigQuery | — |

![Fraud lost vs prevented](docs/img/fraud_weekly.png)

## 3. Architecture

```mermaid
flowchart LR
  K[Kaggle TabFormer CSV<br/>24.4M txns] -->|download_data.py| L[Local chunked slice<br/>2017-2019 + profile.json]
  L -->|load job| R[(raw<br/>text as-is)]
  R -->|SQL| S[(staging<br/>typed, cleaned, rejects)]
  S -->|SQL window features| C1[(core_transactions<br/>+ label-free view)]
  C1 -->|7 rules, scoring,<br/>consolidation| A[(core_alerts)]
  A -->|score vs label| O[(alert_outcomes<br/>rule hit rates)]
  O --> SIM[[Python: SIMULATED ops<br/>queue, blocks, claims, disputes]]
  SIM -->|load job| C2[(core_cases · fraud_outcomes<br/>disputes · capacity)]
  C2 --> M[(marts: KPI weekly · rules<br/>ops daily · disputes)]
  M --> CTL{13 controls<br/>control_log}
  CTL -->|fail: DRAFT, blocked| X[No publish]
  CTL -->|pass: CHECKED / APPROVED| P[Excel MI pack<br/>Tableau CSVs<br/>Plotly dashboard]
```

Warehouse layers are BigQuery datasets `fraud_ops_raw → fraud_ops_staging → fraud_ops_core → fraud_ops_mart`, plus `fraud_ops_controls` (control log, report status).

**Sandbox-aware design:** no DML (everything is `CREATE OR REPLACE … AS SELECT` or a load job, and the control log is appended by load job); tables expire after 60 days, so `--rebuild` recreates the whole warehouse from the raw files; large tables are **integer-range partitioned by year-month** and clustered by card. Date partitioning was tried first, but the sandbox's 60-day *partition* expiry silently dropped every 2017–2019 partition (see [controls](docs/controls.md)). A full rebuild processes about 3 GB.

## 4. Data
**Real (synthetic but labelled):** Kaggle [*Credit Card Transactions*](https://www.kaggle.com/datasets/ealtman2019/credit-card-transactions) by ealtman2019 (IBM TabFormer): 24,386,900 transactions 1991–2020, 2,000 cardholders, 6,146 cards (2,057 credit, 3,511 debit, 578 prepaid debit). Kept **2017-01-01 → 2019-12-31: 5,168,913 transactions, 4,833 fraud-labelled**. 2017 = baseline history only, **2018 = tuning year**, **2019 = reporting year**. 2020 is excluded because it carries no fraud labels.
Cleaning: `"$-77.00"` → NUMERIC, negative amounts flagged as refunds (never alerted), multi-value `Errors?` split into 7 flags, `Yes/No` → boolean, `Merchant State` holding a country name → `is_foreign`. PAN and CVV are dropped before load.

**Detection rules** ([SQL](sql/core/02_core_alerts.sql), [tuning](docs/rule_tuning.md)). Each fired rule adds its weight, cross-border adds +30, and a transaction alerts at score ≥ 50. Flags within 24h on the same card join the open alert.

| Rule | Logic (label-free) | Weight |
|---|---|---|
| R01 Velocity | ≥ 4 transactions on the card in the last hour | 20 |
| R02 Amount spike | ≥ $200 and > 3× the cardholder's 90-day mean and > mean + 3σ | 30 |
| R03 New MCC | first day the cardholder ever used this merchant category | 25 |
| R04 New geography | first day the cardholder transacted in this state/country | 30 |
| R05 High-value CNP | online and ≥ $500 | 50 |
| R06 Auth errors | bad PIN/CVV/card number/expiry/zip on the card in the prior 24h | 20 |
| R07 Odd hour | 00:00–04:59, ≥ $50, cardholder's night share < 5% | 20 |

### SIMULATED assumptions (all in [`config.yaml`](config.yaml), seed 20240917)
| Assumption | Value | Rationale |
|---|---|---|
| Analyst roster | early 07–15 (1 weekday / 1 weekend), late 15–23 (1 / 0), no night shift | Lean team; leaves realistic weekend/overnight gaps to analyse |
| Share of shift on the alert queue | 45% | Analysts also take inbound calls, disputes, admin. Calibrated to ~86% average utilisation |
| Handling time | lognormal, mean 14 min (false positive), 30 min (confirmed fraud: contact + block + reissue) | Typical alert review vs fraud case with customer contact |
| Alert SLA | 8 elapsed hours | Same-shift response; overnight alerts must be cleared early next morning |
| Case disposition | from the label: true positive → CONFIRMED_FRAUD and card blocked at case close | Analysts assumed accurate; isolates queue effects |
| Customer contact | 85% reached on first attempt | Card is blocked regardless |
| Missed-fraud reporting lag | lognormal, median 6 days from first missed fraud | Customer notices on app/statement |
| Non-fraud disputes | 4 per 10,000 purchases ≥ $10; reasons GNR 30%, amount differs 20%, cancelled recurring 20%, duplicate 15%, not as described 15% | Low-single-digit dispute rate per 10k |
| Customer win rate by reason | 70 / 60 / 65 / 90 / 45% | Duplicates are easy to evidence; quality disputes are not |
| Recoveries | fraud: 25% recovered by chargeback; customer-won disputes: 85% recovered from merchant | Fraud chargebacks are often lost (e.g. chip liability) |
| Dispute handling | acknowledgement median 2 days; resolution median 4 days (fraud) / 24 days (non-fraud); Reg E provisional credit median 4 business days | Produces a small, realistic breach tail |
| Billing cycle | statement closes on a card-specific day (1–28) | Needed for the Reg Z "two complete billing cycles" clock |

**Sensitivity** ([docs/sensitivity.md](docs/sensitivity.md)): SLA is highly non-linear. The base case sits near a tipping point: 20% longer handling, or 35% instead of 45% of shift time on the queue, and the backlog never clears (SLA ~63% → ~12%). Detection results don't move. **Absolute SLA % are model outputs, not facts about any real team.**

### Regulatory timelines (verified on consumerfinance.gov)
| Regime | Applies to | Rule applied in the model | Source |
|---|---|---|---|
| Reg Z §1026.13 | Credit cards | Notice received within **60 days** after the first statement reflecting the error ((b)(1)); written acknowledgement within **30 days** unless resolved within that time ((c)(1)); resolution within **two complete billing cycles, in no event later than 90 days** ((c)(2)). Billing errors include unauthorized use (a)(1) and goods not accepted/not delivered as agreed (a)(3); quality disputes on accepted goods are excluded (Comment 13(a)(3)-1.ii) | [CFPB 1026.13](https://www.consumerfinance.gov/rules-policy/regulations/1026/13/) |
| Reg E §1005.11 | Debit + prepaid debit cards | Notice within **60 days** of the statement ((b)(1)); determine within **10 business days** ((c)(1)), or up to **45 days** if provisional credit is given within 10 business days ((c)(2)). The 90-day extension for POS debit card transactions ((c)(3)(ii)) is **not** used, to stay conservative. Errors = unauthorized or incorrect EFTs ((a)(1)); merchant disputes are not Reg E errors → internal 45-day target | [CFPB 1005.11](https://www.consumerfinance.gov/rules-policy/regulations/1005/11/) |
| Liability context | — | Reg Z cardholder liability for unauthorized use ≤ $50 (§1026.12(b)); Reg E $50 / $500 tiers (§1005.6(b)). Not used in calculations; the model assumes zero-liability crediting | [1026.12](https://www.consumerfinance.gov/rules-policy/regulations/1026/12/), [1005.6](https://www.consumerfinance.gov/rules-policy/regulations/1005/6/) |

Simplifications: business days ignore federal holidays; duplicate and incorrect-amount charges are treated as billing errors / incorrect EFTs; prepaid debit uses standard Reg E timing.

## 5. KPIs
Full definitions, formulas and grain: **[KPI_DICTIONARY.md](KPI_DICTIONARY.md)**. Detection: alert volume, hit rate, fraud caught by bank vs reported by customer, fraud loss in bps. Operations: backlog, ageing buckets, % within SLA, AHT, productivity, capacity vs demand. Disputes: volume by reason, % within regulatory deadline, days to resolve, recoveries vs write-offs.

## 6. Controls & sign-off
13 checks run before every publish and are logged to `fraud_ops_controls.control_log` (check, expected, actual, difference, PASS/FAIL, run_id, timestamp). Report status moves **DRAFT → CHECKED → APPROVED** (`--approve "Name"`), recorded in `report_status`. Any CRITICAL failure keeps the report in DRAFT and **blocks publishing** (exit code 1). Checks: source→raw rows; raw→staging rows and $; staging→core rows and $; every alert has exactly one case; no orphan disputes; no duplicate keys; valid date ranges; weekly KPI alerts and spend tie back to core; rules are label-free; fraud outcome completeness. **Deliberate failure demo and real catches: [docs/controls.md](docs/controls.md).**

## 7. Automated weekly MI pack
`python run_pipeline.py --week 2019-26` → refresh marts → controls → Excel pack: cover with status, approver, run ID and template version; executive summary with week-over-week movements, 13-week average, RAG and auto-generated commentary; detection by rule; daily operations; disputes and the regulatory clock; 13-week trend; control results. Plus CSV extracts for Tableau. Sample: [outputs/sample_pack/MI_Pack_2019-W26.xlsx](outputs/sample_pack/MI_Pack_2019-W26.xlsx). It was a bad week (SLA 12.6%, utilisation 102%, four days over capacity), and the commentary flags it.

## 8. Dashboard
**[e-saidha.github.io/card-fraud-disputes-ops-mi](https://e-saidha.github.io/card-fraud-disputes-ops-mi/)**, 3 tabs: executive summary · detection effectiveness (per-rule hit rate vs volume, tuning trade-off) · operations & disputes (SLA, backlog ageing, capacity vs demand, roster scenarios, regulatory clock). Tableau rebuild guide: [TABLEAU_GUIDE.md](TABLEAU_GUIDE.md).

| | |
|---|---|
| ![Rule effectiveness](docs/img/rule_scatter.png) | ![Tuning trade-off](docs/img/tuning.png) |
| ![SLA by roster](docs/img/roster.png) | ![Regulatory clock](docs/img/reg_clock.png) |

## 9. Improvement analysis (Lean)
Full write-up: **[docs/queue_analysis.md](docs/queue_analysis.md)**. Same alerts and simulated handling times; only queue order or roster changes.
- **Re-sequence by expected loss (amount × the rule's 2018 hit rate):** SLA 62.8% → 74.6%; median wait on genuine fraud 1.6h → 0.5h; preventable loss (real fraud transactions on the card between alert and block) $5,676 → $5,388. Trade-off: the p95 wait for low-risk alerts rises from 23h to 35h.
- **An ageing guard was tested and rejected:** under a sustained backlog it reverts to FIFO.
- **Capacity:** the gap is weekend-evening and overnight coverage. Adding a weekend late shift and a night shift (21 vs 12 analyst-shifts/week) reaches ~100% SLA; a second weekday analyst alone reaches 94.6%. Once capacity is adequate, FIFO matches or beats risk order.

## 10. How to run
```bash
pip install -r requirements.txt
gcloud auth application-default login && gcloud config set project <your-project>   # sandbox is fine
python scripts/download_data.py                        # needs a Kaggle API token in ~/.kaggle
python run_pipeline.py --rebuild --week 2019-26        # full rebuild from scratch, ~25 min
python run_pipeline.py --week 2019-40                  # any later week: refresh marts, controls, pack
python run_pipeline.py --week 2019-40 --approve "A. Manager"   # sign-off -> APPROVED
python run_pipeline.py --week 2019-40 --inject-failure  # proves the control gate (exit 1)
python -m src.verify                                   # independent pandas recomputation
```
Repo map: `sql/` (staging, core, marts) · `src/` (ingest, transform, simulate, controls, report, dashboard, queue_analysis, tuning, sensitivity, reference, verify) · `outputs/` (sample pack, Tableau CSVs) · `docs/` (dashboard + analysis write-ups).

## 11. Limitations
- **TabFormer is synthetic.** 2019 fraud is almost entirely cross-border (Italian merchants) and arrives in slow bursts. That flatters the "new geography" rule and makes the preventable-loss pool small in dollars. Real fraud is more diverse and adaptive.
- **The operations layer is simulated.** SLA, backlog, dispute timing and recoveries depend on assumptions, and the sensitivity shows SLA is very sensitive to them. Use the method, not the absolute numbers.
- Analysts are assumed to disposition correctly; there is no second-line QA, chargeback representment cycle or network deadlines.
- "True positive" uses a 24h label window on the card, a proxy for what an analyst would confirm.
- Business-day calendars ignore holidays; the Reg E 90-day POS extension is not used.
- The data has no customer-friction measures (declines, calls), so the false-positive cost is shown only as analyst time.
