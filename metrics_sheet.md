# Metrics sheet — where every resume number comes from

| # | Number used | Exact value | How it was computed | Where to check | Real or simulated |
|---|---|---|---|---|---|
| 1 | 5.2M card transactions | 5,168,913 | Rows kept from the 24,386,900-row Kaggle file for 2017-01-01..2019-12-31 | `data/profile/source_profile.json` (`slice_rows`); control C01; `docs/verification.md` | Real (synthetic dataset) |
| 2 | 7 detection rules | R01–R07 | Rule SQL | `sql/core/02_core_alerts.sql`, `config.yaml > rules` | Real |
| 3 | Alert volume cut 80% | 53,552 → 10,886 (−79.7%) | 2018 tuning year: "any rule alerts" (v0) vs scored threshold 50 (v1), pandas reference implementation | `docs/rule_tuning.md`, `outputs/tableau/rule_tuning.csv` | Real |
| 4 | 255 of 269 fraud cards caught (95%) | 255/269 = 94.8% (v1) vs 262/269 (v0) in 2018 | Fraud cards with ≥ 1 true-positive alert | `docs/rule_tuning.md` | Real |
| 5 | 93% of fraud cards out of sample | 227/244 = 93.0% (2019) | Same metric on the 2019 holdout | `docs/rule_tuning.md` (2019 table) | Real |
| 6 | 4 tuning configurations | v0–v3 | Tuning study | `src/tuning.py`, `docs/rule_tuning.md` | Real |
| 7 | Rule with 0% hit rate in both years | R07_ODD_HOUR: 0/46 (2018), 0/46 (2019) | True positives / alerts by primary rule | `fraud_ops_mart.mart_rule_performance`; dashboard tab 2 | Real |
| 8 | 2019 alerts and hit rate (README) | 8,606 alerts, 500 TP, 5.8% | `core_alerts` ⋈ `core_alert_outcomes`, 2019 | `docs/verification.md` (BigQuery = pandas) | Real |
| 9 | SLA 63% → 75% | 62.8% (FIFO) → 74.6% (RISK) | Share of 2019 alerts closed within 8h; same simulated handling times, only queue order changed | `docs/queue_analysis.md`, `outputs/tableau/queue_discipline_comparison.csv` | **Simulated** |
| 10 | Wait on genuine fraud −68% | median 1.58h → 0.51h | Median pick-up wait for CONFIRMED_FRAUD cases, 2019 | same as #9 | **Simulated** |
| 11 | Coverage for 95% SLA | 21 vs 12 analyst-shifts/week → 100.0% (FIFO) | Smallest tested roster ≥ 95% (R4: + weekend late + night shift) | `docs/queue_analysis.md`, `outputs/tableau/capacity_scenarios.csv` | **Simulated** |
| 12 | 13 automated data controls | C01–C13 (12 critical, 1 warning) | `src/controls.py`; results in `fraud_ops_controls.control_log` | `docs/controls.md` | — |
| 13 | Injected failure caught | C06 + C08 FAIL, status DRAFT, exit 1 | `python run_pipeline.py --week 2019-26 --inject-failure` | `docs/controls.md` | — |
| 14 | 23/23 metrics independently verified | 23 rows, all YES | `python -m src.verify` | `docs/verification.md` | Mixed (labelled per row) |
| 15 | 3-page dashboard | Executive · Detection · Ops & disputes | `src/dashboard.py` | `docs/index.html`, GitHub Pages | Mixed |
| 16 | Fraud loss 3.72 bps; $30.6k lost vs $135k prevented; 85.8% bank-detected (README, dashboard) | calendar 2019: $30,581.50 / $135,173.36 / $82,191,434.59 spend | `core_fraud_outcomes` + `core_transactions`; fraud txns real, block timing simulated | `docs/verification.md` | Real txns / **simulated timing** |
| 17 | 98.4% regulated disputes within deadline (README, dashboard) | calendar 2019: 0.9839 | `mart_dispute_detail` where regulatory_clock != INTERNAL | `docs/verification.md` | **Simulated** |

Rounding used on the resume: 62.8% → "63%", 74.6% → "75%", 79.7% → "80%", 94.8% → "95%".
