"""Cases: a stable identity for each finding, a status and an append-only history."""
import hashlib
import json

from opsdb import now, transaction

# A closed case can only be reopened, and reopening needs a note.
TRANSITIONS = {
    "OPEN": {"INVESTIGATING"},
    "INVESTIGATING": {"RESOLVED", "FALSE_POSITIVE"},
    "RESOLVED": {"OPEN"},
    "FALSE_POSITIVE": {"OPEN"},
}

# Business fields that identify a record. Row numbers are deliberately left out.
IDENTITY = {
    "ap_invoices": ("invoice_id", ["supplier_code", "invoice_number", "branch_code",
                                   "invoice_date", "total_cents", "po_reference"]),
    "bank_payments": ("payment_id", ["payment_date", "payee_name", "amount_cents",
                                     "reference_text"]),
    "proc_purchase_orders": ("po_number", ["po_number", "supplier_code", "branch_code",
                                           "order_date"]),
}


class Fingerprints:
    """Fingerprints for every source record that could become a case."""

    def __init__(self, source):
        lines = {}
        for invoice_id, *line in source.execute(
                "SELECT invoice_id, sku, quantity, unit_price_cents FROM main.ap_invoice_lines "
                "ORDER BY invoice_id, sku, quantity, unit_price_cents"):
            lines.setdefault(invoice_id, []).append(line)
        self.records = {}
        for table, (key, fields) in IDENTITY.items():
            seen = {}
            query = f"SELECT {key}, {', '.join(fields)} FROM main.{table} ORDER BY {key}"
            for record_id, *values in source.execute(query):
                if table == "ap_invoices":
                    values.append(lines.get(record_id, []))
                identity = json.dumps(values)
                # Identical records are told apart by the order in which they occur.
                seen[identity] = seen.get(identity, 0) + 1
                self.records[table, str(record_id)] = (identity, seen[identity])

    def of(self, finding):
        table = finding["table_name"]
        identity, occurrence = self.records[table, str(finding["record_id"])]
        text = json.dumps([finding["anomaly_type"], table, identity, occurrence])
        return hashlib.sha256(text.encode()).hexdigest()


def _event(db, case_id, actor, kind, before=None, after=None, note=None):
    db.execute("INSERT INTO case_events (case_id, occurred_at, actor, event_type, "
               "from_status, to_status, note) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (case_id, now(), actor, kind, before, after, note))


def find_or_create(db, fingerprint, anomaly_type, run_id):
    """Call inside a transaction. A recurring finding keeps its case and status."""
    row = db.execute("SELECT case_id FROM cases WHERE fingerprint = ?", (fingerprint,)).fetchone()
    if row:
        return row[0]
    number = db.execute("SELECT coalesce(max(case_number), 0) + 1 FROM cases").fetchone()[0]
    case_id = f"CASE-{number:06d}"
    db.execute("INSERT INTO cases VALUES (?, ?, ?, ?, 'OPEN', ?, ?)",
               (number, case_id, fingerprint, anomaly_type, now(), run_id))
    _event(db, case_id, "system", "CREATED", after="OPEN", note=f"first seen in run {run_id}")
    return case_id


def _status(db, case_id):
    row = db.execute("SELECT status FROM cases WHERE case_id = ?", (case_id,)).fetchone()
    if not row:
        raise ValueError(f"unknown case {case_id}")
    return row[0]


def set_status(db, case_id, new_status, actor, note=None):
    with transaction(db):
        old = _status(db, case_id)
        if new_status not in TRANSITIONS[old]:
            raise ValueError(f"{case_id}: cannot go from {old} to {new_status}; "
                             f"allowed: {', '.join(sorted(TRANSITIONS[old]))}")
        if new_status == "OPEN" and not (note or "").strip():
            raise ValueError("reopening a case needs a note")
        db.execute("UPDATE cases SET status = ? WHERE case_id = ?", (new_status, case_id))
        _event(db, case_id, actor, "STATUS_CHANGED", old, new_status, note)


def add_note(db, case_id, actor, note):
    if not note.strip():
        raise ValueError("a note cannot be empty")
    with transaction(db):
        _status(db, case_id)
        _event(db, case_id, actor, "NOTE", note=note)
