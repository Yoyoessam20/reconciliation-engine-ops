"""Export Power BI-ready CSVs from existing outputs. ALL DATA IS SYNTHETIC.

Read-only with respect to data/. Money is integer cents throughout. Run generate_data.py, reconcile.py and
evaluate.py first.
"""
import csv
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

import amounts
from reconcile import Reconciler

HERE = Path(__file__).parent
DATA = HERE / "data"
OUTPUT = HERE / "powerbi"


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_csv(path, columns, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def key(row):
    return row["anomaly_type"], row["table_name"], str(row["record_id"])


def replay(data, findings):
    """Rebuild the engine's record links, which findings.csv does not store."""
    source = sqlite3.connect(data / "recon.db")
    db = sqlite3.connect(":memory:")
    source.backup(db)
    source.close()
    engine = Reconciler(db)
    if {key(f) for f in engine.run()} != {key(f) for f in findings}:
        raise SystemExit("findings.csv is out of date. Run: python reconcile.py")
    return db, amounts.payment_index(engine)


# New columns go last, so anything reading the old ones by position still works.
DETAIL_COLUMNS = ["finding_id", "branch", "anomaly_type", "tier", "reason_code", "reason",
                  "table_name", "record_id", "matched_by", "amount_diff", "data_origin",
                  "amount_diff_cents", "amount_category"]
SUMMARY_COLUMNS = ["branch", "anomaly_type", "tier", "findings_count", "total_amount_diff",
                   "total_amount_diff_cents"]
CATEGORY_COLUMNS = ["amount_category", "branch", "findings_count", "total_amount_cents",
                    "data_origin"]


def detail_rows(data):
    findings = read_csv(data / "findings.csv")
    # The tier comes from the answer key and is used for reporting only.
    tiers = {key(t): t["difficulty"] for t in read_csv(data / "ground_truth.csv")}
    db, paid_invoice = replay(data, findings)
    rows = []
    for number, finding in enumerate(findings, 1):
        branch, cents, category = amounts.describe(db, paid_invoice, finding)
        rows.append({
            "finding_id": f"F{number:03d}", "branch": branch,
            "anomaly_type": finding["anomaly_type"],
            "tier": tiers.get(key(finding), "false_alarm"),
            "reason_code": finding["anomaly_type"].upper(), "reason": finding["detail"],
            "table_name": finding["table_name"], "record_id": finding["record_id"],
            "matched_by": finding["matched_by"], "amount_diff": amounts.dollars(cents),
            "data_origin": "SYNTHETIC", "amount_diff_cents": cents,
            "amount_category": category})
    db.close()
    return rows


def summary_rows(details):
    groups = defaultdict(lambda: [0, 0])
    for row in details:
        group = groups[row["branch"], row["anomaly_type"], row["tier"]]
        group[0] += 1
        group[1] += row["amount_diff_cents"]
    return [{"branch": b, "anomaly_type": a, "tier": t, "findings_count": count,
             "total_amount_diff": amounts.dollars(cents), "total_amount_diff_cents": cents}
            for (b, a, t), (count, cents) in sorted(groups.items())]


def category_rows(details):
    """Categories are never added together: overpaid and owed are different things."""
    groups = defaultdict(lambda: [0, 0])
    for row in details:
        group = groups[row["amount_category"], row["branch"]]
        group[0] += 1
        group[1] += row["amount_diff_cents"]
    return [{"amount_category": c, "branch": b, "findings_count": count,
             "total_amount_cents": cents, "data_origin": "SYNTHETIC"}
            for (c, b), (count, cents) in sorted(groups.items())]


def evaluation_rows(data):
    """Read the pooled ALL line of each section; ratios are recomputed from counts."""
    text = (data / "evaluation.txt").read_text(encoding="utf-8")
    pattern = r"^(DEVELOPMENT|CHECK) seed.*?^ALL\s+(\d+)\s+(\d+)\s+(\d+)"
    rows = []
    for name, planted, found, false in re.findall(pattern, text, re.M | re.S):
        planted, found, false = int(planted), int(found), int(false)
        precision, recall = found / (found + false), found / planted
        rows.append({"seed_group": name.lower(), "precision": f"{precision:.4f}",
                     "recall": f"{recall:.4f}",
                     "f1": f"{2 * precision * recall / (precision + recall):.4f}",
                     "false_alarms": false})
    return rows


def main(data=DATA, output=OUTPUT):
    output.mkdir(parents=True, exist_ok=True)
    details = detail_rows(data)
    write_csv(output / "findings_detail.csv", DETAIL_COLUMNS, details)
    write_csv(output / "findings_by_branch_type.csv", SUMMARY_COLUMNS, summary_rows(details))
    write_csv(output / "amounts_by_category.csv", CATEGORY_COLUMNS, category_rows(details))
    evaluation = evaluation_rows(data)
    write_csv(output / "eval_summary.csv", list(evaluation[0]), evaluation)
    print("*** ALL DATA IS SYNTHETIC ***")
    print(f"{len(details)} findings exported to {output}")


if __name__ == "__main__":
    main()
