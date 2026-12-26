# Power BI dashboard

**All data is synthetic** (200 planted anomalies baseline). No real business is represented.

## Refresh the CSVs

From the project folder:

```
python generate_data.py
python reconcile.py
python evaluate.py
python export_powerbi.py
```

| File | One row per | Used for |
|---|---|---|
| `findings_detail.csv` | finding | cards, chart, slicer, table |
| `findings_by_branch_type.csv` | branch, type, tier | ready-made summary, not needed below |
| `eval_summary.csv` | seed group | precision and recall cards |

**`amount_diff`** is the money involved in a finding, not a confirmed loss: the price, quantity, total or payment gap, or the whole amount for duplicates and unsupported documents. Two findings can involve the same money.

**`tier`** comes from the answer key. A real system would not have it.

## Build the page

1. **Load.** Home > Get data > Text/CSV. Load `findings_detail.csv`, then `eval_summary.csv`. No relationship between them is needed; delete one if Power BI creates it.
2. **Check types** (Transform data): `amount_diff` is Decimal number; `precision`, `recall` and `f1` are Decimal number. If your Windows region uses a comma as the decimal mark, use *Change type > Using locale > English (United States)*. Close & Apply.
3. **Measures.** Right-click a table > New measure, one at a time:

   ```
   Total findings = COUNTROWS(findings_detail)
   False alarms = COUNTROWS(FILTER(findings_detail, findings_detail[tier] = "false_alarm")) + 0
   Baseline precision = CALCULATE(MAX(eval_summary[precision]), eval_summary[seed_group] = "check")
   Baseline recall = CALCULATE(MAX(eval_summary[recall]), eval_summary[seed_group] = "check")
   ```

   Format the two baseline measures as Percentage with one decimal.
4. **Note.** Insert > Text box across the top, large and bold: `SYNTHETIC DATA: 200 planted anomalies baseline. Not real-world accuracy.`
5. **KPI cards.** Add four Card visuals, one per measure. Title the last two `Precision (5 check seeds)` and `Recall (5 check seeds)`. The first two describe the development dataset (seed 42).
6. **Chart.** Add a Stacked bar chart: Y-axis `anomaly_type`, X-axis `finding_id` (Count), Legend `tier`.
7. **Slicer.** Add a Slicer with field `branch`. `UNASSIGNED` holds payments that match no invoice, so they have no branch.
8. **Table.** Add a Table with `finding_id`, `branch`, `reason_code`, `reason`, `tier`, `amount_diff`. Set `amount_diff` to *Don't summarize*. Click its header to sort descending. In Filters, set `finding_id` to Top N = 20, by value `amount_diff` (Sum).
9. **Check.** With no branch selected: 202 findings, 2 false alarms, 99.0% precision, 99.9% recall. Selecting a branch changes the first two cards, chart and table. The baseline cards stay fixed.

The expected numbers apply to the default seed and unchanged settings.
