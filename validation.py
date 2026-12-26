"""Set aside records the matching rules cannot compute with (SYNTHETIC data).

Deliberately narrow: only impossible dates and numbers. Anything that could be a
real business problem (unknown payee, wrong total, invoice with no lines) stays
in, because removing it would hide a finding.

One bad line rejects its whole document: half an order or invoice would raise
findings about data that was never really missing.

Only the in-memory copy is changed. recon.db is never touched.
"""
import json

DATE = "coalesce(date({0}) <> {0}, 1)"              # also catches 2026-02-30 and NULL
WHOLE = "(typeof({0}) <> 'integer' OR {0} {1})"


def _date(column):
    return DATE.format(column), f"{column} is not a valid YYYY-MM-DD date"


def _number(column, bad, meaning):
    return WHOLE.format(column, bad), f"{column} must be {meaning}"


# table -> (key column, checks)
RECORDS = {
    "proc_purchase_orders": ("po_number", [_date("order_date")]),
    "ap_invoices": ("invoice_id", [_date("invoice_date"), _date("due_date"),
                                   ("typeof(total_cents) <> 'integer'",
                                    "total_cents must be a whole number")]),
    "wh_movements": ("movement_id", [_date("movement_date"),
                                     _number("quantity", "<= 0", "a whole number above 0")]),
    "bank_payments": ("payment_id", [_date("payment_date"),
                                     _number("amount_cents", "<= 0", "a whole number above 0")]),
}

# line table -> (document table, shared key, checks)
LINES = {
    "proc_po_lines": ("proc_purchase_orders", "po_number", [
        _number("quantity", "<= 0", "a whole number above 0"),
        _number("unit_price_cents", "< 0", "a whole number, 0 or more")]),
    "ap_invoice_lines": ("ap_invoices", "invoice_id", [
        # Negative quantities are credit notes under rules version 2.
        _number("quantity", "= 0", "a whole number other than 0"),
        _number("unit_price_cents", "< 0", "a whole number, 0 or more")]),
}


def _bad_rows(db, table, columns, checks):
    for condition, reason in checks:
        for row in db.execute(f"SELECT rowid, {columns} FROM main.{table} "
                              f"WHERE {condition} ORDER BY rowid"):
            yield row, reason


def validate(db):
    """Remove invalid rows from db and return one rejection per removed row."""
    reasons = {}        # (table, rowid) -> [reason, ...]
    documents = {}      # (table, key) -> [reason, ...]

    def reject(table, rowid, reason):
        reasons.setdefault((table, rowid), []).append(reason)

    for table, (key, checks) in RECORDS.items():
        for (rowid, record_key), reason in _bad_rows(db, table, key, checks):
            reject(table, rowid, reason)
            documents.setdefault((table, record_key), []).append(reason)

    for table, (parent, key, checks) in LINES.items():
        for (rowid, record_key, number), reason in _bad_rows(
                db, table, f"{key}, line_number", checks):
            reject(table, rowid, reason)
            documents.setdefault((parent, record_key), []).append(f"line {number}: {reason}")
        orphan = f"{key} NOT IN (SELECT {key} FROM main.{parent})"
        for (rowid, _), _ in _bad_rows(db, table, "1", [(orphan, "")]):
            reject(table, rowid, f"no matching record in {parent}")

    for (table, record_key), found in documents.items():
        key = RECORDS[table][0]
        rowid = db.execute(f"SELECT rowid FROM main.{table} WHERE {key} = ?",
                           (record_key,)).fetchone()
        if rowid and (table, rowid[0]) not in reasons:
            reasons[table, rowid[0]] = found
        for line_table, (parent, line_key, _) in LINES.items():
            if parent != table:
                continue
            for (line_rowid,) in db.execute(
                    f"SELECT rowid FROM main.{line_table} WHERE {line_key} = ?", (record_key,)):
                if (line_table, line_rowid) not in reasons:
                    reject(line_table, line_rowid, f"its record in {parent} was rejected")

    rejections = []
    for (table, rowid), found in sorted(reasons.items()):
        cursor = db.execute(f"SELECT * FROM main.{table} WHERE rowid = ?", (rowid,))
        row = dict(zip((c[0] for c in cursor.description), cursor.fetchone()))
        if table in LINES:
            record_id = f"{row[LINES[table][1]]}/{row['line_number']}"
        else:
            record_id = str(row[RECORDS[table][0]])
        rejections.append({"table_name": table, "record_id": record_id,
                           "reason": "; ".join(found),
                           "payload": json.dumps(row, sort_keys=True, default=repr)})
    for table, rowid in reasons:
        db.execute(f"DELETE FROM main.{table} WHERE rowid = ?", (rowid,))
    db.commit()
    return rejections
