# Reconciliation Engine

**All data in this project is synthetic.** Every company, supplier, product and payment is invented.

A Python and SQL engine that reconciles purchase orders, inventory movements, supplier invoices and bank payments across five retail branches, with a data generator and a ground-truth evaluation.

It is a portfolio project, inspired by production systems but **not production-ready**.

## Setup

1. Install Python. Tested with Python 3.14.11 and SQLite 3.50.4 on Windows; SQLite 3.37 or newer is required. Older Python versions and other systems are untested.
2. Get the project folder and open a terminal in it.
3. There is nothing to install: only the standard library is used.

## Quick start

Build the data, reconcile, score and export:

```
python generate_data.py
python reconcile.py
python evaluate.py
python export_powerbi.py
```

Record a run, work on a case and check health:

```
python ops.py run
python ops.py cases --status OPEN
python ops.py status CASE-000001 INVESTIGATING --note "asked the supplier"
python ops.py export
python health.py
```

Run all tests (about four minutes):

```
python -m unittest discover
```

| Output | Contents |
|---|---|
| `data/` | `recon.db`, `ground_truth.csv`, `findings.csv`, `evaluation.txt`. Rebuilt at will |
| `state/` | `ops.db` and the log. History: back it up |
| `powerbi/` | dashboard files and `cases.csv`; see [the guide](powerbi/README.md) |

**The CSV files committed in `powerbi/` are synthetic sample outputs.** They were generated from the default synthetic dataset so the dashboard can be built without running the pipeline. They are not real business data, and `python export_powerbi.py` overwrites them.

The engine never reads the ground truth. Full design, database tables, commands, money categories, validation and health checks are in [docs/architecture.md](docs/architecture.md). Verification results and open limitations are in [docs/final_audit.md](docs/final_audit.md).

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

## Runs, cases and money

- `ops.py` records each run in `state/ops.db`, which regenerating `recon.db` never touches. It uses rules v1 unless you pass `--rules v2`.
- A case goes `OPEN` to `INVESTIGATING` to `RESOLVED` or `FALSE_POSITIVE`. Reopening needs a note. Nothing closes by itself.
- Invalid records are left out of a recorded run and listed with `python ops.py rejected RUN_ID`.
- Money is integer cents and is labeled `overpaid`, `underpaid`, `at_risk`, `owed` or `unverified`. None of it is a confirmed loss.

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
- **Simple transactions.** One invoice per order and a single currency. Version 1, the default, also assumes one payment per invoice and ignores returns.
- **Mostly one anomaly per order.** Combined errors are tested only by the `combined_errors` profile.
- **Assumed thresholds.** The tolerances and date windows are chosen values, not taken from a real business.
- **Greedy matching.** An early wrong link is never revisited.
- **False alarms.** On the check seeds all are `quantity_overbilled`. On seed 42 the cause was a delivery without a reference linked to the wrong order; the check seeds were not traced.
- **Small scale.** Tested on about 3,000 orders per dataset.
- **No users or permissions.** The actor name is whatever is typed, and history can be altered by anyone who can write the file.
- **One machine.** Concurrent use was not tested.
- **Changed records open new cases.** Correcting a record's business fields leaves the old case behind.
- **Instalment duplicates have no branch (rules v2).** An extra payment after instalments is exported as `UNASSIGNED`.
- **The Power BI report itself is not included.** The guide describes how to build it and has not been checked in Power BI Desktop.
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
> The weak spot I measured is quantity checks: about 1 in 11 of those alerts was a false alarm. I tested harder data afterwards: instalments dropped precision to 28% under the first rules, and a second rules version raised it to 80%. It's still synthetic, so the next step would be real examples."

**A problem I hit:** Small deliveries without a usable reference could take the order line belonging to a larger delivery. Offering exact-quantity matches first fixed the cases I found.
