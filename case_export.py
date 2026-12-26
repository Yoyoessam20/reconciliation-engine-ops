"""cases.csv: one row per case, read from ops.db only (SYNTHETIC data)."""
import csv
import os
from pathlib import Path

DEFAULT_PATH = Path(__file__).parent / "powerbi" / "cases.csv"

COLUMNS = ["case_id", "status", "branch", "finding_type", "amount_cents", "amount_category",
           "last_update", "table_name", "record_id", "last_seen_run", "rules_version",
           "in_latest_run", "data_origin"]

# One statement, so the file is a single consistent view. Amounts and branch come
# from the latest run that reported the case.
QUERY = """
SELECT c.case_id, c.status,
       coalesce(f.branch_code, 'not_recorded'),
       c.anomaly_type, f.amount_cents,
       coalesce(f.amount_category, 'not_recorded'),
       (SELECT occurred_at FROM case_events e WHERE e.case_id = c.case_id
        ORDER BY event_id DESC LIMIT 1),
       f.table_name, f.record_id, f.run_id, r.rules_version,
       f.run_id IS (SELECT run_id FROM runs WHERE status = 'SUCCESS'
                    ORDER BY rowid DESC LIMIT 1),
       'SYNTHETIC'
FROM cases c
JOIN run_findings f ON f.rowid = (SELECT max(rowid) FROM run_findings WHERE case_id = c.case_id)
JOIN runs r ON r.run_id = f.run_id
ORDER BY c.case_number
"""


def export(db, path=DEFAULT_PATH):
    """Write the file and return the number of cases. ops.db is only read."""
    path = Path(path)
    rows = db.execute(QUERY).fetchall()
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".tmp")
    with partial.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS)
        writer.writerows(rows)
    os.replace(partial, path)       # never leave a half-written file behind
    return len(rows)
