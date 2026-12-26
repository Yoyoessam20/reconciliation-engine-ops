# Power BI dashboard

**All data is synthetic** (200 planted anomalies baseline). No real business is represented.

## Refresh the CSVs

From the project folder:

```
python generate_data.py
python reconcile.py
python evaluate.py
python export_powerbi.py
python ops.py run
python ops.py export
```

| File | One row per | Used for |
|---|---|---|
| `findings_detail.csv` | finding | cards, chart, slicer, table |
| `findings_by_branch_type.csv` | branch, type, tier | ready-made summary, not needed below |
| `amounts_by_category.csv` | money category, branch | ready-made money summary, not needed below |
| `eval_summary.csv` | seed group | precision and recall cards |
| `cases.csv` | case (from `python ops.py export`) | case follow-up page |

## Money

Use the `_cents` columns. They are whole numbers, so sums are exact. `amount_diff` and `total_amount_diff` are the same values as decimal text, kept for older reports.

`amount_category` says what an amount means: `overpaid`, `underpaid`, `at_risk` (billed but not supported; payment not assessed), `owed` (received, not billed) or `unverified` (no document to check against). None is a confirmed loss. Do not add categories together: two findings can involve the same money.

**`tier`** comes from the answer key. A real system would not have it.

## Build the page

1. **Load.** Home > Get data > Text/CSV. Load `findings_detail.csv`, then `eval_summary.csv`. No relationship between them is needed; delete one if Power BI creates it.
2. **Check types** (Transform data): set `amount_diff_cents` to *Whole number* and remove the `amount_diff` column, so no money is loaded as a decimal. `precision`, `recall` and `f1` are Decimal number (they are ratios, not money). If your Windows region uses a comma as the decimal mark, use *Change type > Using locale > English (United States)*. Close & Apply.
3. **Measures.** Right-click a table > New measure, one at a time:

   ```
   Total findings = COUNTROWS(findings_detail)
   False alarms = COUNTROWS(FILTER(findings_detail, findings_detail[tier] = "false_alarm")) + 0
   Baseline precision = CALCULATE(MAX(eval_summary[precision]), eval_summary[seed_group] = "check")
   Baseline recall = CALCULATE(MAX(eval_summary[recall]), eval_summary[seed_group] = "check")
   Amount cents = SUM(findings_detail[amount_diff_cents]) + 0
   Amount = VAR c = [Amount cents] RETURN FORMAT(QUOTIENT(c, 100), "#,0") & "." & FORMAT(MOD(c, 100), "00")
   ```

   `Amount` is text built with integer arithmetic. Use it in cards and tables, and `Amount cents` for sorting and charts. Format the two baseline measures as Percentage with one decimal.
4. **Note.** Insert > Text box across the top, large and bold: `SYNTHETIC DATA: 200 planted anomalies baseline. Not real-world accuracy.`
5. **KPI cards.** Add four Card visuals: the two counts and the two baselines. Title the last two `Precision (5 check seeds)` and `Recall (5 check seeds)`. The first two describe the development dataset (seed 42).
6. **Money.** Add a Table with `amount_category` and the `Amount` measure. Turn **Totals off**, because categories must not be added.
7. **Chart.** Add a Stacked bar chart: Y-axis `anomaly_type`, X-axis `finding_id` (Count), Legend `tier`.
8. **Slicer.** Add a Slicer with field `branch`. `UNASSIGNED` holds payments that match no invoice, so they have no branch.
9. **Table.** Add a Table with `finding_id`, `branch`, `amount_category`, `reason`, `tier`, `Amount`, `Amount cents`. Sort by `Amount cents`, descending, and turn Totals off.
10. **Check.** With no branch selected: 202 findings, 2 false alarms, 99.0% precision, 99.9% recall. Selecting a branch changes everything except the baseline cards. With no branch selected, the money table reads:

    | `amount_category` | `Amount` |
    |---|---|
    | at_risk | 1,073,959.42 |
    | unverified | 626,904.64 |
    | overpaid | 547,597.44 |
    | owed | 479,009.87 |
    | underpaid | 30,350.65 |

The expected numbers apply to the default seed and unchanged settings.

## Cases page (optional)

Load `cases.csv` and set `amount_cents` to *Whole number*. Filter `in_latest_run` to 1 before showing amounts: older cases keep the values of the last run that reported them. A blank amount means it was recorded before amounts were stored. Its `branch` and `amount_category` read `not_recorded`.
