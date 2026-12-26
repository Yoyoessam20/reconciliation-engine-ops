"""Export Power BI-ready CSVs from existing outputs. ALL DATA IS SYNTHETIC.

Read-only with respect to data/. Run generate_data.py, reconcile.py and
evaluate.py first.
"""
import csv
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

from reconcile import PRICE_TOLERANCE_PERCENT, Reconciler

HERE = Path(__file__).parent
DATA = HERE / "data"
OUTPUT = HERE / "powerbi"


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_csv(name, rows):
    with (OUTPUT / name).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def key(row):
    return row["anomaly_type"], row["table_name"], str(row["record_id"])


def replay(findings):
    """Rebuild the engine's record links, which findings.csv does not store."""
    source = sqlite3.connect(DATA / "recon.db")
    db = sqlite3.connect(":memory:")
    source.backup(db)
    source.close()
    engine = Reconciler(db)
    if {key(f) for f in engine.run()} != {key(f) for f in findings}:
        raise SystemExit("findings.csv is out of date. Run: python reconcile.py")
    paid_invoice = {payment: invoice for invoice, payments in engine.payment_links.items()
                    for payment in payments}
    return db, paid_invoice


def value(db, query, *parameters):
    return db.execute(query, parameters).fetchone()[0]


def describe(db, paid_invoice, finding):
    """Return (branch, money involved in cents) for one finding."""
    kind, record = finding["anomaly_type"], finding["record_id"]

    if finding["table_name"] == "bank_payments":
        amount = value(db, "SELECT amount_cents FROM bank_payments WHERE payment_id = ?", record)
        invoice = paid_invoice.get(int(record))
        if invoice is None:        # payments carry no branch of their own
            return "UNASSIGNED", amount
        branch, total = db.execute(
            "SELECT branch_code, total_cents FROM ap_invoices WHERE invoice_id = ?",
            (invoice,)).fetchone()
        return branch, abs(amount - total) if kind == "payment_amount_mismatch" else amount

    if finding["table_name"] == "proc_purchase_orders":
        branch = value(db, "SELECT branch_code FROM proc_purchase_orders WHERE po_number = ?",
                       record)
        unbilled = value(db, """
            SELECT sum(r.quantity * o.unit_price_cents) FROM movement_match r
            JOIN proc_po_lines o ON o.po_number = r.po_number AND o.sku = r.sku
            WHERE r.po_number = ? AND NOT EXISTS (
                SELECT 1 FROM invoice_match m JOIN ap_invoice_lines l USING (invoice_id)
                WHERE m.po_number = r.po_number AND l.sku = r.sku)""", record)
        return branch, unbilled

    branch, total = db.execute(
        "SELECT branch_code, total_cents FROM ap_invoices WHERE invoice_id = ?",
        (record,)).fetchone()
    if kind in ("duplicate_invoice", "invoice_without_po"):
        return branch, total
    if kind == "invoice_total_error":
        lines = value(db, "SELECT sum(quantity * unit_price_cents) FROM ap_invoice_lines "
                          "WHERE invoice_id = ?", record)
        return branch, abs(total - lines)
    if kind == "price_overcharge":
        excess = value(db, f"""
            SELECT sum(l.quantity * (l.unit_price_cents - o.unit_price_cents))
            FROM invoice_match m JOIN ap_invoice_lines l USING (invoice_id)
            JOIN proc_po_lines o ON o.po_number = m.po_number AND o.sku = l.sku
            WHERE m.invoice_id = ? AND l.unit_price_cents * 100
                  > o.unit_price_cents * {100 + PRICE_TOLERANCE_PERCENT}""", record)
        return branch, excess

    # quantity_overbilled: short lines. billed_not_received: lines with nothing received.
    none_received = kind == "billed_not_received"
    short = value(db, f"""
        WITH received AS (SELECT po_number, sku, sum(quantity) AS quantity
                          FROM movement_match GROUP BY po_number, sku)
        SELECT sum((l.quantity - coalesce(r.quantity, 0)) * l.unit_price_cents)
        FROM invoice_match m JOIN ap_invoice_lines l USING (invoice_id)
        LEFT JOIN received r ON r.po_number = m.po_number AND r.sku = l.sku
        WHERE m.invoice_id = ? AND l.quantity > coalesce(r.quantity, 0)
          AND r.quantity IS {'NULL' if none_received else 'NOT NULL'}""", record)
    return branch, short


def detail_rows():
    findings = read_csv(DATA / "findings.csv")
    # The tier comes from the answer key and is used for reporting only.
    tiers = {key(t): t["difficulty"] for t in read_csv(DATA / "ground_truth.csv")}
    db, paid_invoice = replay(findings)
    rows = []
    for number, finding in enumerate(findings, 1):
        branch, cents = describe(db, paid_invoice, finding)
        rows.append({
            "finding_id": f"F{number:03d}", "branch": branch,
            "anomaly_type": finding["anomaly_type"],
            "tier": tiers.get(key(finding), "false_alarm"),
            "reason_code": finding["anomaly_type"].upper(), "reason": finding["detail"],
            "table_name": finding["table_name"], "record_id": finding["record_id"],
            "matched_by": finding["matched_by"], "amount_diff": f"{cents / 100:.2f}",
            "data_origin": "SYNTHETIC"})
    db.close()
    return rows


def summary_rows(details):
    groups = defaultdict(lambda: [0, 0])
    for row in details:
        group = groups[row["branch"], row["anomaly_type"], row["tier"]]
        group[0] += 1
        group[1] += round(float(row["amount_diff"]) * 100)
    return [{"branch": b, "anomaly_type": a, "tier": t, "findings_count": count,
             "total_amount_diff": f"{cents / 100:.2f}"}
            for (b, a, t), (count, cents) in sorted(groups.items())]


def evaluation_rows():
    """Read the pooled ALL line of each section; ratios are recomputed from counts."""
    text = (DATA / "evaluation.txt").read_text(encoding="utf-8")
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


def main():
    OUTPUT.mkdir(exist_ok=True)
    details = detail_rows()
    write_csv("findings_detail.csv", details)
    write_csv("findings_by_branch_type.csv", summary_rows(details))
    write_csv("eval_summary.csv", evaluation_rows())
    print("*** ALL DATA IS SYNTHETIC ***")
    print(f"{len(details)} findings exported to {OUTPUT}")


if __name__ == "__main__":
    main()
