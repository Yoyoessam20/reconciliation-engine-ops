# Evaluation log: which data has been seen

All data is synthetic. A dataset that influenced a code change no longer counts as unseen.

| Data | What was looked at | Influenced code? |
|---|---|---|
| Development seed 42 | Individual records | **Yes**, version 1 and 2 |
| Seeds 1001-1005 | Individual records, during the audit | **Yes**, informed the choice of rules |
| Check seeds 101-505 | Totals only | No |
| Holdout 7001-7005, `same_generator` | Totals only | No |
| Holdout 7001-7005, `combined_errors` | Totals only | No |
| Holdout 7001-7005, `unfamiliar_typos` | Totals only | **Yes**. False alarms rose from 71 to 97 in the first version 2 build, which led to the fix for full payments with wrong references |
| Holdout 7001-7005, `instalments` | Totals only | **Yes**. Same fix (272 to 243 false alarms) |
| Seed 9001, `instalments` | Individual records | Used to describe remaining false alarms |
| Scenario seeds 8001-8005 | Totals only, after version 2 was finished | No |
| Seeds 9001, 9002 | Unit tests | Not scored |

## Stored results

| File | Contents |
|---|---|
| `benchmarks/v1/` | Version 1 reference results (Git tag `baseline-v1`) and holdout scores (`extended.txt`) |
| `benchmarks/rules_v2/generated.txt` | Versions 1 and 2 on returns, empty invoices and the grace period |

## Remaining false alarms under version 2

**Instalments without a reliable reference.** On holdout data, 243 false alarms remain (precision 80.4%). In the seed 9001 diagnosis, every extra one came from an invoice paid in two parts where neither part had an exact reference.

- If **one** part has a usable reference, the other is found by amount within 30 days, when only one payment fits.
- If **neither** does, the parts are not added up. They appear as `payment_without_invoice`, or one as `payment_amount_mismatch` when its amount is close to the invoice total.
- A mistyped reference pointing to another invoice can also mislead the grouping.

A finding of these three payment types therefore needs a person to check for instalments.

## Reading the scenario results

The labels in `generated_scenarios.py` were written by the author of the rules. High version 2 scores show the rules behave as described at volume, not that the descriptions are right. The false alarms left in those runs (41 for returns, 12 in each other profile) have not been traced.
