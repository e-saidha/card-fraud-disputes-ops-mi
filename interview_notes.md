# Interview notes – Card Fraud & Disputes Operations MI

## 60-second walkthrough
"I built the reporting system a card fraud and disputes operations team would run, end to end, on a BigQuery warehouse. I took 5.2 million synthetic US card transactions from IBM's TabFormer dataset (2017–2019) and wrote seven interpretable detection rules in SQL: velocity, amount spikes against the cardholder's own baseline, first-time merchant category or geography, high-value card-not-present, authentication errors and odd hours. The rules never see the fraud label. I tuned them on 2018 and reported on 2019 out of sample. Scoring the rules instead of alerting on any single one cut alert volume by 80% while still catching 255 of 269 fraud cards, only 7 fewer than alerting on every rule hit. On top of that I simulated the operations: an analyst queue with shifts and handling times, card blocks, customer fraud claims, and non-fraud disputes running on the Reg Z and Reg E clocks, which I verified on the CFPB site. Every run executes 13 data controls before anything is published: reconciliations, 1:1 alert-to-case, orphan and duplicate checks, and KPI tie-backs. Publishing is blocked if a critical check fails, and I proved that with an injected failure. The output is an automated weekly Excel MI pack with auto-generated commentary, plus a three-page dashboard. The headline insight is Lean: re-ordering the queue by expected loss raises 8-hour SLA from 63% to 75% at zero cost, and closing the gap to 95% is about which hours are covered: adding a weekend late shift and a night shift fixes it."

## The architecture in plain English
1. **Get the data:** a script downloads the Kaggle file (2.3 GB). Python reads it in chunks, keeps 2017–2019, and records a "profile" (row count, dollar total, fraud count). The profile is what everything is later reconciled to.
2. **Raw layer:** the slice is loaded into BigQuery *exactly as text*, `$` signs and all, so nothing is lost before it's audited.
3. **Staging:** SQL turns the text into proper types (amounts, timestamps, error flags, card type → Reg Z or Reg E). Anything that can't be typed goes to a rejects table.
4. **Core:** SQL computes per-transaction behaviour features (how many transactions in the last hour, the cardholder's normal spend, first time in this country). The rules read a view that physically excludes the fraud label. Alerts are consolidated to one per burst per card. A separate step then scores alerts against the label.
5. **Simulated operations:** Python plays out a working queue (shifts, handling times, FIFO or risk order), blocks cards, generates customer claims and disputes with regulatory deadlines, and loads the results back to BigQuery.
6. **Marts:** weekly KPI table, rule performance, daily ops, dispute detail.
7. **Controls and sign-off:** 13 checks write to a control log. Status goes DRAFT → CHECKED → APPROVED, and a critical failure blocks the pack.
8. **Outputs:** Excel MI pack, Tableau CSVs, Plotly dashboard on GitHub Pages.
One command (`python run_pipeline.py --rebuild --week 2019-26`) rebuilds all of it, which matters because BigQuery sandbox tables expire after 60 days.

## 12 tough questions – honest answers

**1. Most of this is simulated. Why should I trust any of it?**
The split is explicit. Transactions, fraud labels, alerts, hit rates and which fraud happened after an alert are real (synthetic but labelled) data. Analyst timing, claims and dispute handling are simulated, with every parameter in `config.yaml`, labelled SIMULATED, and stress-tested in a sensitivity analysis. I don't present simulated SLA percentages as facts about any team. The transferable part is the method: the queue model, the controls, the KPI definitions and the MI process.

**2. How did you make sure the rules don't cheat with the label?**
Three ways. The rule SQL reads `v_txn_features`, a view that excludes `is_fraud`. A static control (C12) fails the run if the rule SQL ever references the label or the labelled table. And thresholds were set on 2018 and reported on 2019. The label is only joined afterwards, in a separate scoring step.

**3. How did you choose thresholds?**
I compared configurations on 2018 by three numbers an ops manager cares about: alerts per day (workload), hit rate (precision) and fraud cards caught (coverage). "Any rule alerts" gave 147 alerts a day at a 1.2% hit rate. Scoring with a threshold of 50 gave 30 a day at 5.6%, catching 255 of 269 fraud cards, only 7 fewer than the 262 caught without scoring. Raising the threshold to 60 halves volume again but loses another 19 fraud cards (87.7% coverage). I picked the knee of the curve. On 2019 out of sample it held: 23.6 a day, 5.8% hit rate, 93% of fraud cards caught.

**4. A 5.8% hit rate means 94% false positives. Is that good?**
For transaction-monitoring alerts, low single-digit to low double-digit precision is normal. The real costs are analyst time and customer friction, which is why I report hit rate per rule and analyst hours per rule. R07 (odd hour) had a 0% hit rate in both years, so I'd propose retiring it. R05 (high-value card-not-present) is close to zero too and would be a candidate for redesign.

**5. Why is detection coverage so high? Isn't that suspicious?**
Yes, and I say so. In TabFormer, 2019 fraud is almost all cross-border, at Italian merchants, so a "first time in this country" rule is unusually powerful. Real fraud is more diverse and adaptive. I never wrote "Italy" into a rule; the rule is generic novelty.

**6. Explain the queue analysis result.**
Same alerts and handling times; only the order changes. Risk order means highest amount × the rule's 2018 hit rate first. It lifts SLA from 62.8% to 74.6% and cuts the median wait on genuine fraud from 1.6h to 0.5h. The trade-off is that low-risk alerts wait longer (p95 23h → 35h). An ageing guard didn't help, because under a sustained backlog almost everything is "ageing", so it collapsed back to FIFO. Once capacity is sufficient, FIFO is as good or better: prioritisation is a lever for a constrained team.

**7. Why is preventable loss so small in dollars?**
The synthetic fraud arrives slowly, about 9 transactions over about 12 days per card, so a block within hours stops most of it whichever queue you use. About $135k of 2019 fraud attempts were "prevented" by blocks against about $31k of loss. I report the dollar difference honestly (about 5%) and lead with SLA and wait time.

**8. How did you size capacity?**
I re-ran the year under 7 rosters × 2 queue orders. The binding constraint isn't headcount, it's coverage: no weekend late shift and no night shift. Adding those (21 analyst-shifts a week vs 12) reaches about 100% SLA. Adding the weekend late shift plus a second weekday analyst, with no night shift, gets to 94.6%. The sensitivity run shows the current setup is near a tipping point: 20% longer handling and the backlog never clears.

**9. What do your controls actually prove?**
That the numbers are complete (row and dollar reconciliation raw→staging→core against the source profile), linked (every alert has exactly one case, no orphan disputes), unique (no duplicate keys), plausible (date ranges), consistent (weekly mart totals tie back to core), and that the rules are label-free. Results go to a control log with run ID, expected, actual and pass/fail. That's the evidence an auditor would ask for.

**10. Did the controls ever catch anything real?**
Twice during development. First, the BigQuery sandbox applies a 60-day *partition* expiry, so date-partitioning 2017–2019 data silently produced an empty staging table. I switched to integer-range partitioning on year-month, and the raw→staging reconciliation (C02) now guards against it. Second, C09 failed on 158 disputes "received before the transaction". The bug was in the control (comparing a date to a timestamp), not the data, which is a good reminder that controls need testing too. I also injected a duplicate case on purpose: C06 and C08 failed, the pack stayed in DRAFT and nothing was published.

**11. How do Reg Z and Reg E show up in the model?**
Credit cards follow Reg Z §1026.13: notice within 60 days of the statement, acknowledgement within 30 days, resolution within two complete billing cycles and never more than 90 days. Debit and prepaid follow Reg E §1005.11: 10 business days, or 45 days if provisional credit is given within 10 business days. I didn't use the 90-day extension for point-of-sale debit, to stay conservative. Merchant disputes (goods not received, not as described) on debit aren't Reg E errors, so they get an internal 45-day target. Quality disputes on accepted goods aren't Reg Z billing errors either.

**12. What would you do differently with real data?**
Use real case-management timestamps instead of simulated ones, and measure analyst capacity from rosters. Add chargeback reason codes and network timelines. Use a proper holdout or champion/challenger for rule changes. Track customer friction (declines, calls) next to fraud. Schedule the pipeline (Cloud Scheduler / Airflow) with alerting on control failures. And re-check the fraud-pattern drift that the 2018→2019 split hints at.

## One-page domain primer

**Card dispute lifecycle.** Customer notices a problem → contacts the bank (the *notice*) → bank acknowledges, investigates, may give provisional credit → bank decides: customer wins (credit stands; bank may raise a **chargeback** to the merchant's bank) or customer loses (charge re-billed with an explanation) → if charged back, the merchant can **represent** (contest) under card-network rules → money is either recovered or written off.

**Chargebacks, at a high level.** A chargeback is the issuer reclaiming a transaction from the acquirer (merchant's bank) under Visa or Mastercard rules, with reason codes (fraud, not received, not as described, duplicate…) and network deadlines. Regulation protects the *consumer*; network rules decide whether the *bank* recovers the money. That's why "credited to customer" and "recovered" are different KPIs.

**Reg Z vs Reg E.**
| | Reg Z (Truth in Lending) – credit cards | Reg E (Electronic Fund Transfers) – debit/prepaid |
|---|---|---|
| Rule | 12 CFR 1026.13 billing errors | 12 CFR 1005.11 error resolution |
| Consumer notice | within 60 days of the first statement showing the error | within 60 days of the statement |
| Bank timeline | acknowledge in 30 days; resolve within 2 complete billing cycles, max 90 days | 10 business days, or 45 days with provisional credit within 10 business days (some cases 20 business / 90 days) |
| Unauthorized-use liability | max $50 (1026.12(b)); issuers usually offer $0 | $50 / $500 / unlimited depending on how fast the consumer reports (1005.6(b)) |
| Merchant disputes | goods not delivered as agreed are billing errors | not "errors"; handled through network chargeback rules |

**False positives vs customer friction.** Every false-positive alert costs analyst time and often a declined card or an outbound call to a genuine customer. Tighter rules catch more fraud but annoy more good customers, so fraud strategy balances the fraud-loss rate against the false-positive ratio and customer complaints.

**Key fraud-ops KPIs.** Fraud loss in bps of spend; detection rate (share of fraud $ or cards caught by the bank vs reported by customers); alert volume and hit rate (or false-positive ratio); time to action and % within SLA; backlog and ageing; AHT and productivity; capacity vs demand; dispute volumes by reason; % within regulatory deadline; recoveries vs write-offs.
