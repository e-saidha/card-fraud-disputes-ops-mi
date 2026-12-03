# Resume bullets

**Card Fraud & Disputes Operations MI — Alert-to-Resolution Analytics** | SQL, Python, BigQuery | [github.com/e-saidha/card-fraud-disputes-ops-mi](https://github.com/e-saidha/card-fraud-disputes-ops-mi)

Every number comes from the repo outputs; sources are in [metrics_sheet.md](metrics_sheet.md). "(simulated)" marks numbers that depend on the simulated operations layer.

## Version A — Fraud & Dispute Analyst (USCB Operations)
- Built a fraud-monitoring rule engine in BigQuery SQL (7 rules: velocity, spend spikes, new geography/MCC, card-not-present) over 5.2M card transactions; tuning cut alert volume 80% while still catching 255 of 269 fraud cards (95%).
- Modelled alert-to-case and dispute workflows against Reg Z / Reg E deadlines (verified on CFPB source) and tracked fraud-ops KPIs: hit rate, fraud loss in bps, SLA, backlog ageing, recoveries vs write-offs.
- Showed that prioritising the case queue by expected loss lifts 8-hour SLA from 63% to 75% at zero cost and cuts the wait on genuine fraud by 68% (simulated); sized the shift coverage needed to reach 95%.
- Flagged a detection rule with a 0% hit rate in both years for retirement, and documented the fraud-catch vs false-positive trade-off across 4 tuning configurations.

## Version B — Data & Analytics (Group Economic Crime COO)
- Built a BigQuery data warehouse (raw → staging → core → marts) with SQL and Python that rebuilds from scratch with one command, turning 5.2M card transactions into weekly fraud and disputes MI.
- Automated a weekly Excel MI pack (executive summary, week-over-week movements, RAG, auto-generated commentary) plus Tableau-ready CSV extracts and a 3-page interactive dashboard on GitHub Pages.
- Designed 13 automated data controls (row/amount reconciliation, 1:1 alert-to-case, orphan/duplicate keys, KPI tie-backs) with a DRAFT → CHECKED → APPROVED sign-off that blocks publishing; proved it with an injected failure.
- Recomputed 23 headline metrics independently in pandas (23/23 match BigQuery); ran a Lean queue analysis showing a zero-cost re-prioritisation lifts SLA from 63% to 75% (simulated).

## Version C — Combined
- Built an end-to-end fraud and disputes MI system on a BigQuery warehouse (SQL, Python): 5.2M card transactions → rule-based alerts → cases → disputes tracked against Reg Z / Reg E deadlines.
- Tuned 7 fraud-detection rules on one year and validated on the next: 80% fewer alerts while still catching 255 of 269 fraud cards (93% of fraud cards out of sample).
- Automated a weekly MI pack and dashboard behind 13 data controls with DRAFT → CHECKED → APPROVED sign-off that blocks publishing on failure; 23 headline metrics independently re-verified.
- Ran a Lean queue analysis: risk-based case prioritisation lifts 8-hour SLA from 63% to 75% and cuts the wait on genuine fraud by 68% at zero cost (simulated); sized analyst coverage for 95%.

## Alternate bullet — use ONLY after you have built the Tableau dashboard
- Rebuilt the fraud and disputes MI dashboard in Tableau Public (executive summary, detection effectiveness, operations and regulatory clock) from automated BigQuery extracts, alongside the weekly Excel MI pack.

## Skills to add to your resume
SQL (BigQuery: window functions, partitioning/clustering) · Python (pandas) · data warehousing (layered ELT) · MI reporting & automated report generation · KPI design · data reconciliation & controls · fraud monitoring & rule tuning · disputes / chargebacks · Reg Z & Reg E · SLA & capacity planning · Lean process improvement · Plotly dashboards · Excel (openpyxl automation) · Tableau (only once built) · Git/GitHub

### Honesty notes for interviews
- Transactions and fraud labels come from IBM TabFormer, a **synthetic** dataset. Say "synthetic card data", not "bank data".
- SLA, wait-time and dispute-timing figures come from a **simulation**. Say so if asked; [interview_notes.md](interview_notes.md) has the answers.
