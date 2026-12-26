# Reconciliation Engine

**All data in this project is synthetic.** Every company, supplier, product and payment is invented.

A Python and SQL engine that reconciles purchase orders, inventory movements, supplier invoices and bank payments across five retail branches, with a data generator and a ground-truth evaluation.

## Run

Requires Python with SQLite 3.37 or newer. No third-party packages.

```
python generate_data.py
python reconcile.py
python evaluate.py
python -m unittest test_generator test_reconcile test_evaluate -v
```

| File | Purpose |
|---|---|
| `schema.sql` | Database tables |
| `generate_data.py` | Synthetic data with 200 labeled anomalies |
| `reconcile.py` | Matching rules and anomaly checks |
| `evaluate.py` | Precision, recall and F1 |

Output goes to `data/`: `recon.db`, `ground_truth.csv`, `findings.csv` and `evaluation.txt`. The engine never reads the ground truth.

## Rules versions

`reconcile.py` is version 1 and is still the default pipeline. `rules_v2.py` adds four approved changes and runs beside it:

- Invoices with no lines are flagged.
- Returned goods reduce what was received, unless a credit note (negative invoice lines) covers them.
- Unbilled goods are reported only when the delivery is more than 14 days old (`GRACE_DAYS`).
- Instalments are added up before judging duplicates or wrong amounts.

```
python compare_rules.py
python -m unittest discover
```

On synthetic holdout data with instalments, precision is 28.3% under version 1 and 80.4% under version 2. The other profiles are unchanged. Version 1 results are frozen in `benchmarks/v1/` (Git tag `baseline-v1`).

The nine differing expectations in `test_scenarios.py` are **proposed review cases, not frozen production rules**. Version 2 addresses four of them.

## Runs and cases

`ops.py` records each run and turns findings into cases in `state/ops.db`. It is separate from `recon.db`, so regenerating data never touches history. It uses rules v1 unless you pass `--rules v2`.

```
python ops.py run
python ops.py runs
python ops.py cases --status OPEN
python ops.py show CASE-000001
python ops.py status CASE-000001 INVESTIGATING --note "asked the supplier"
python ops.py note CASE-000001 "credit note promised"
```

- A case goes `OPEN` to `INVESTIGATING` to `RESOLVED` or `FALSE_POSITIVE`. Reopening needs a note. Nothing closes by itself.
- A Case ID follows the record's business fields, not its row number. If those fields change, a new case is opened.
- Run findings and case events are append-only, enforced by database triggers. This stops accidental edits, not someone with access to the file.
- A run that raises an error is stored as `FAILED` with its details. A run whose process is killed stays `RUNNING`.
- `state/` is not in Git. Back it up yourself.

### Input validation, logs and health

```
python health.py
python ops.py rejected RUN_ID
```

`ops.py run` leaves out records it cannot compute with, stores each one in `rejected_records` with the reason, and says so. `recon.db` is not changed.

| Rejected | Kept, because it may be a real problem |
|---|---|
| Dates that are not real `YYYY-MM-DD` dates | Unknown or blank payee, supplier or product |
| Amounts and quantities that are not whole numbers | Invoice total that disagrees with its lines |
| Zero or negative payments and order or delivery quantities | Invoice with no lines |
| Zero invoice quantities, negative unit prices | Negative invoice quantities (credit notes) |
| Lines with no order or invoice | |

- One bad line rejects its whole order or invoice.
- Leaving a record out can cause new findings, such as a payment with no invoice. Check the rejected records before acting on findings from such a run.
- Only `ops.py run` validates. `reconcile.py`, `evaluate.py` and the Power BI export work as before.
- Runs recorded before validation was added show 0 rejected because nothing was checked.
- `health.py` exits with 0 (OK), 1 (WARNING) or 2 (FAIL), and changes nothing.
- The log is `state/ops.log.jsonl`, one JSON object per line. It is not rotated.

## Design

The four source systems (`proc_`, `wh_`, `ap_`, `bank_`) share no foreign keys. Records link through codes and typed reference text. About 14% of correct references are mistyped or blank, so a messy link alone is not an anomaly.

## Matching

Rules run strictest first.

| Link | Rules, in order |
|---|---|
| Invoice to order | exact reference, cleaned reference, same items and quantities |
| Delivery to order line | exact reference, cleaned reference, same item and date |
| Payment to invoice | reference and amount, amount and date, reference only, close amount and date |

## Tolerance

| Difference | Allowed |
|---|---|
| Invoice unit price vs. order | up to 1% above (cheaper is never flagged) |
| Payment vs. invoice total | up to $1.00 either way |
| Quantities, invoice total vs. its lines | none |

## Anomalies

Ten types, each with 8 obvious, 7 subtle and 5 hidden cases.

| Type | Record labeled |
|---|---|
| `price_overcharge` | invoice |
| `quantity_overbilled` | invoice |
| `billed_not_received` | invoice |
| `received_not_billed` | purchase order |
| `invoice_without_po` | invoice |
| `duplicate_invoice` | the later invoice |
| `invoice_total_error` | invoice |
| `duplicate_payment` | the later payment |
| `payment_amount_mismatch` | payment |
| `payment_without_invoice` | payment |

**Obvious** is a large or plain error with exact references. **Subtle** is a small error or near-match. **Hidden** also has a mistyped or blank reference. For `invoice_without_po` and `payment_without_invoice`, the tiers describe how plausible the fake reference looks: unmistakably foreign, realistic, or blank.

## Results (synthetic data)

A finding is correct only if both its type and record match the ground truth.

| Data | Planted | Found | False alarms | Precision | Recall | F1 |
|---|---|---|---|---|---|---|
| Development seed 42 | 200 | 200 | 2 | 99.0% | 100.0% | 99.5% |
| Check seeds 101, 202, 303, 404, 505 (pooled) | 1,000 | 999 | 10 | 99.0% | 99.9% | 99.5% |

On the check seeds:

| Type | Precision | Recall |
|---|---|---|
| `quantity_overbilled` | 90.9% | 100.0% |
| `billed_not_received` | 100.0% | 99.0% |
| The other eight types | 100.0% | 100.0% |

| Difficulty | Recall |
|---|---|
| Obvious | 400/400 (100.0%) |
| Subtle | 350/350 (100.0%) |
| Hidden | 249/250 (99.6%) |

Precision is not split by difficulty, because a false alarm has no tier.

## Known limits

**These scores are not evidence of real-world accuracy.**

- **Same author on both sides.** The matching rules were written by the author of the generator, so they fit its typo patterns and date ranges.
- **Tuned on the development seed.** The repeat-payment window and the delivery matching order were changed after seeing test failures and early output. The check seeds were not used for tuning, but they come from the same generator.
- **Simple transactions.** One invoice per order, one payment per invoice, no partial payments, no goods returns and a single currency.
- **One anomaly per order.** Combined errors are not tested.
- **Assumed thresholds.** The tolerances and date windows are chosen values, not taken from a real business.
- **Greedy matching.** An early wrong link is never revisited.
- **False alarms not yet traced.** All are `quantity_overbilled`; the cause is unconfirmed.
- **Small scale.** Tested on about 3,000 orders per dataset.
- **Instalments without reliable references (rules v2).** They are not added up and still raise false alarms. See `docs/evaluation_log.md`.
- **Credit notes are a temporary assumption (rules v2).** There is no credit-note table: an invoice whose line quantities are all negative is treated as one, linked to its order by reference. A credit note with a missing or mistyped reference is flagged. Credited prices are not checked.
- **Input validation is narrow.** It catches impossible dates and numbers only, not wrong but believable values, future dates or unknown codes.
- **Some holdout data is no longer unseen.** See `docs/evaluation_log.md`.

## Interview summary

**In one line:** I built a reconciliation engine that matches orders, deliveries, invoices and payments from four unlinked sources and flags ten kinds of discrepancy, all on synthetic data.

**Problem:** The four systems share no keys, and typed references can be wrong or missing. Records have to be matched before anything can be checked.

**Decisions:**
- Kept the sources separate, so matching is part of the problem.
- Used a rule cascade rather than weighted scoring, so each link follows a stated rule.
- Allowed small price and payment differences, so harmless variance is not flagged.
- Planted anomalies at three difficulty levels and kept the answer key away from the engine.

**Result:** 99.0% precision and 99.9% recall across 1,000 planted anomalies in five check datasets.

**What I would say about that result:**

> "The point for the business is to stop paying for things it shouldn't: overcharges, goods that never arrived, or the same invoice twice. Instead of checking every record by hand, a finance team gets a short list to review.
>
> The 99% is a baseline, not a promise. The data is synthetic, and I built both the data and the rules, so the engine already knows the kinds of mistakes to expect. Real data would be messier.
>
> The weak spot I measured is quantity checks: about 1 in 11 of those alerts was a false alarm. I also expect trouble with partial payments, several errors on one order, and new kinds of typos. I haven't tested those yet, so that's what I'd do next."

**A problem I hit:** Small deliveries without a usable reference could take the order line belonging to a larger delivery. Offering exact-quantity matches first fixed the cases I found.
