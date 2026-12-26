# Final project audit (2026-12-26)

**All data is synthetic.** The project is inspired by production systems and is not production-ready.

## Verification

| Check | Result |
|---|---|
| Complete test suite (`python -m unittest discover`) | 124 tests pass |
| Pipeline from data generation to Power BI files, in a clean copy | every step succeeded |
| `ops.db` after regenerating `recon.db` | identical file hash |
| Two runs on the same input | same input and results hashes, same cases |
| Money by category, `findings_detail.csv` vs `cases.csv` | equal |
| Old Power BI columns and values | unchanged |
| `reconcile.py` and version 1 benchmark vs tag `baseline-v1` | unchanged |

Tested on one Windows machine with Python 3.14.11. Nothing was opened in Power BI Desktop.

## Money in the default dataset

| Category | Findings | Amount |
|---|---|---|
| at risk | 102 | 1,073,959.42 |
| unverified | 40 | 626,904.64 |
| overpaid | 30 | 547,597.44 |
| owed | 20 | 479,009.87 |
| underpaid | 10 | 30,350.65 |

These are not losses and are not meant to be added together.

## Requirements of the upgrade

| Requirement | State |
|---|---|
| Case IDs, statuses, notes, timestamped history, preserved evidence | Done |
| Run IDs, hashes, rules version, historical runs kept | Done |
| Duration, success and failure, rejected records, logs, health | Done |
| Investigate `quantity_overbilled` false alarms | Traced on seed 42; check seeds not traced; rules not changed |
| Investigate `UNASSIGNED` records | Not a defect: payments with no invoice |
| Investigate amount versus loss | Done: five money categories |
| Reduce generator and rule bias | Partly: harder profiles and holdout seeds, but one author wrote data, rules and labels |
| Standard library only, safe migrations, integer money in exports, tests | Done |
| Existing benchmarks preserved | Done |

## Remaining limitations

**Accuracy**
- No real data has been used. Scores are not evidence of real-world accuracy.
- Version 1, the default, gets 28.3% precision on holdout data with instalments. Version 2 gets 80.4% and is opt-in.
- Instalments where no part has a usable reference are still false alarms.
- Matching is greedy, and some ties depend on row order. Swapped-digit references are not handled.
- Credit notes are inferred from negative quantities; there is no credit-note table.
- The `unfamiliar_typos` and `instalments` holdout profiles were used in debugging.

**Operations**
- No sign-in or permissions. Database triggers do not stop someone who can write the file.
- No backup, log rotation or scheduling. Concurrent use was not tested.
- A killed process leaves its run `RUNNING`.
- Correcting a record's business fields opens a new case and leaves the old one.
- Validation catches impossible dates and numbers only.
- `reconcile.py` and `evaluate.py` still overwrite their output files; history is kept only by `ops.py run`.

**Reporting**
- `finding_id` (F001) is a position in one export, not a stable ID. Use the Case ID.
- Under version 2, an extra payment after instalments has no branch.
- Findings recorded before amounts were stored show `not_recorded` until reported again.
- The synthetic generator uses rounding of decimal factors to create prices. Matching and exports use integer cents.

**Delivery**
- The work is merged into the local branch `main`. It is not pushed: no remote repository is configured.
