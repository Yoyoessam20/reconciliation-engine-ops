# Architecture

**All data is synthetic.** No real business, supplier or payment is represented. This is a portfolio project, inspired by production systems but not ready for production.

## Data flow

```
generate_data.py --> data/recon.db          replaceable input (four source systems)
                 --> data/ground_truth.csv  answer key, never read by the engine

reconcile.py     --> data/findings.csv      rules v1, one-off output
evaluate.py      --> data/evaluation.txt
export_powerbi.py --> powerbi/*.csv         reads data/ only

ops.py run       recon.db -> memory copy -> validate -> match -> state/ops.db
                                                             -> state/ops.log.jsonl
ops.py export    state/ops.db -> powerbi/cases.csv
health.py        reads state/ops.db
```

`export_powerbi.py` and `cases.csv` are separate paths. The first scores the current synthetic dataset against its answer key; the second reports the history of cases.

## Modules

| File | Responsibility |
|---|---|
| `schema.sql` | Source system tables |
| `generate_data.py` | Synthetic data with labeled anomalies |
| `reconcile.py` | Rules version 1 (default) |
| `rules_v2.py` | Rules version 2 (opt-in) |
| `validation.py` | Leaves out records that cannot be computed with |
| `runs.py` | One recorded run: copy, validate, match, save |
| `cases.py` | Case identity, status changes, notes |
| `amounts.py` | Money and category per finding, in integer cents |
| `case_export.py` | `cases.csv` |
| `export_powerbi.py` | Dashboard files |
| `opsdb.py` | `ops.db` schema, migrations, transactions |
| `oplog.py`, `health.py` | Structured log and health check |
| `ops.py` | Command line |
| `evaluate.py`, `evaluate_extended.py`, `compare_rules.py`, `stress.py`, `generated_scenarios.py`, `baseline.py` | Evaluation |

## Source database (`recon.db`)

Four systems with no foreign keys between them: `proc_` (orders), `wh_` (deliveries and returns), `ap_` (invoices), `bank_` (payments), plus `branches`, `suppliers` and `products`. Records link through codes and typed reference text. Money is integer cents.

## Operations database (`ops.db`)

| Table | One row per | Main columns | Can change? |
|---|---|---|---|
| `schema_migrations` | applied migration | version, checksum | added only |
| `runs` | run | status, rules version, as-of date, rules/input/results hashes, counts, duration, error and traceback | until the run finishes |
| `cases` | distinct finding | Case ID, fingerprint, status, first run | status only |
| `run_findings` | finding in a run | case, type, record, detail, evidence (JSON), branch, amount in cents, category | never |
| `case_events` | creation, status change or note | actor, time, from, to, note | never |
| `rejected_records` | record left out of a run | table, record, reason, payload | never |

- Triggers block the forbidden changes. They stop accidents, not someone who can write the file.
- A run's findings, its new cases and its success are saved in one transaction. Rejected records are saved earlier, so a run that fails during matching still shows them.
- A status change and its event are saved together.
- Migrations are numbered, checksummed and applied in a transaction. A database newer than the code is refused. Never edit a released migration.

| Migration | Adds |
|---|---|
| 1 `initial` | all tables and triggers |
| 2 `amounts` | `branch_code`, `amount_cents`, `amount_category` on `run_findings` |

Findings recorded before migration 2 keep NULL amounts. History is not rewritten; `cases.csv` shows `not_recorded` until a later run reports the case again.

### Case identity and workflow

The Case ID (`CASE-000001`) follows a fingerprint of the finding type and the record's business fields, not its row number. Identical records are numbered by occurrence. If the business fields change, a new case opens.

```
OPEN -> INVESTIGATING -> RESOLVED
                      -> FALSE_POSITIVE
RESOLVED, FALSE_POSITIVE -> OPEN   (needs a note)
```

Nothing changes status by itself. A case that stops appearing keeps its status.

## Commands

| Command | Does |
|---|---|
| `python generate_data.py` | Build `data/recon.db` and the answer key |
| `python reconcile.py` | Match and write `data/findings.csv` |
| `python evaluate.py` | Score on the development and check seeds |
| `python export_powerbi.py` | Write the dashboard files |
| `python ops.py run [--rules v2] [--input PATH]` | Recorded run |
| `python ops.py runs` | Last 20 runs |
| `python ops.py rejected RUN_ID` | Records left out of a run |
| `python ops.py cases [--status OPEN] [--limit N]` | List cases |
| `python ops.py show CASE_ID` | Finding, evidence and history |
| `python ops.py status CASE_ID STATUS [--note TEXT]` | Change status |
| `python ops.py note CASE_ID TEXT` | Add a note |
| `python ops.py export [--output PATH]` | Write `cases.csv` |
| `python health.py` | Health summary |

`ops.py` takes `--ops PATH` and `--user NAME` before the command. The user name is recorded as typed; there is no sign-in.

## Money

All amounts are integer cents from the database to the CSV files. Decimal text such as `amount_diff` is built with integer division. No amount is called a loss:

| Category | Meaning | Finding types |
|---|---|---|
| `overpaid` | more was paid than the invoice supports | duplicate payment; payment above the invoice |
| `underpaid` | less was paid than invoiced | payment below the invoice |
| `at_risk` | billed but not supported; payment not assessed | price, quantity, not received, duplicate invoice, printed total too high |
| `owed` | goods received, not yet billed | received not billed |
| `unverified` | no document to check against | payment or invoice without a match; printed total too low; credit note problems |

- An `at_risk` invoice may already have been paid. The category does not say either way.
- Two findings can involve the same money, so do not add categories together.
- The categories rest on the findings, so a false alarm carries a wrong amount.

## Validation

Only `ops.py run` validates, on the memory copy. `recon.db` is never changed.

| Rejected | Kept, because it may be a real problem |
|---|---|
| Dates that are not real `YYYY-MM-DD` dates | Unknown or blank payee, supplier or product |
| Amounts and quantities that are not whole numbers | Invoice total that disagrees with its lines |
| Zero or negative payments and order or delivery quantities | Invoice with no lines |
| Zero invoice quantities, negative unit prices | Negative invoice quantities (credit notes) |
| Lines with no order or invoice | |

One bad line rejects its whole order or invoice. Leaving a record out can create new findings, such as a payment with no invoice, so read the rejected records before acting on such a run.

## Logs and health

`state/ops.log.jsonl` has one JSON object per line: `run_started`, `records_rejected`, `run_succeeded`, `run_failed`, `command_failed`. It holds IDs, counts and error messages, not source rows. It is not rotated, and a log that cannot be written does not fail a run.

`health.py` changes nothing and exits with:

| Code | Meaning |
|---|---|
| 0 OK | the latest run succeeded |
| 1 WARNING | records rejected in the latest success, or a run `RUNNING` for over 10 minutes |
| 2 FAIL | no database or success yet, latest run failed, database damaged, or schema version differs |

A run that raises an error is stored as `FAILED`. A run whose process is killed stays `RUNNING`.

## Reproducibility

Each run stores hashes of the rules (including validation), the input as read, and the results. The same input and rules give the same results hash and Case IDs. Rules v2 judges the grace period against the latest date in the data, never today's date.

## Evaluation method

A finding is correct only if both its type and record match the answer key.

| Set | Use |
|---|---|
| Development seed 42 | visible while rules were written |
| Check seeds 101-505 | fixed before first run, not tuned against |
| Holdout seeds 7001-7005 | four harder data profiles; two were later used in debugging |
| Scenario seeds 8001-8005 | returns, empty invoices, grace period |
| `test_scenarios.py` | hand-written review cases, not frozen rules |

[evaluation_log.md](evaluation_log.md) records what has been seen. Version 1 reference results are frozen in `benchmarks/v1/`; `test_baseline.py` reproduces them.

## Backups

`state/` is not in Git and is the only copy of case history. Copy the folder while no command is running.
