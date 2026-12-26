"""Reconcile the four source systems (SYNTHETIC data) with a cascade of SQL rules.

SQL proposes candidate matches, strictest rule first; Python only accepts them
so that nothing is used twice. The engine never reads the ground truth.
"""
import csv
import sqlite3
from collections import Counter
from pathlib import Path

PRICE_TOLERANCE_PERCENT = 1
PAYMENT_TOLERANCE_CENTS = 100

DUPLICATE_WINDOW_DAYS = 15
INVOICE_WINDOW_DAYS = 40        # order date -> invoice date
RECEIPT_WINDOW_DAYS = 20        # order date -> goods receipt
PAYMENT_WINDOW_DAYS = 14        # either side of the due date
CLOSE_AMOUNT_PERCENT = 5        # "nearly the right amount" for unreferenced payments
CLOSE_AMOUNT_CENTS = 5000
REPEAT_PAYMENT_DAYS = 45        # a second payment can trail well past the due date

HERE = Path(__file__).parent


def compact(column):
    return f"upper(replace(replace({column}, '-', ''), ' ', ''))"


def po_key(column):
    """PO-000123, po123 and PO 000123 all become 123."""
    return f"CAST(substr({compact(column)}, 3) AS INTEGER)"


def invoice_key(column):
    """S007-00123, s00700123 and S007 123 all become S007-123."""
    return (f"substr({compact(column)}, 1, 4) || '-' || "
            f"CAST(substr({compact(column)}, 5) AS INTEGER)")


# A later invoice with the same supplier, branch and identical lines.
DUPLICATE_INVOICES = f"""
WITH signature AS (
    SELECT invoice_id, group_concat(sku || ':' || quantity || ':' || unit_price_cents) AS lines
    FROM (SELECT * FROM ap_invoice_lines ORDER BY invoice_id, sku)
    GROUP BY invoice_id)
SELECT later.invoice_id, min(first.invoice_id)
FROM ap_invoices later
JOIN signature ls ON ls.invoice_id = later.invoice_id
JOIN ap_invoices first ON first.supplier_code = later.supplier_code
    AND first.branch_code = later.branch_code AND first.invoice_id < later.invoice_id
JOIN signature fs ON fs.invoice_id = first.invoice_id AND fs.lines = ls.lines
WHERE julianday(later.invoice_date) - julianday(first.invoice_date)
      BETWEEN 0 AND {DUPLICATE_WINDOW_DAYS}
GROUP BY later.invoice_id
"""

# Every billed SKU must be on the order, whichever rule links them.
INVOICE_PO = """
SELECT i.invoice_id, p.po_number
FROM ap_invoices i
JOIN proc_purchase_orders p ON p.supplier_code = i.supplier_code AND {condition}
WHERE NOT EXISTS (
    SELECT 1 FROM ap_invoice_lines l
    LEFT JOIN proc_po_lines o ON o.po_number = p.po_number AND o.sku = l.sku
    WHERE l.invoice_id = i.invoice_id AND (o.sku IS NULL {line_condition}))
ORDER BY abs(julianday(i.invoice_date) - julianday(p.order_date)), i.invoice_id
"""

INVOICE_RULES = [
    ("exact_reference", "i.po_reference = p.po_number", ""),
    ("cleaned_reference", f"{po_key('i.po_reference')} = {po_key('p.po_number')}", ""),
    ("same_items_and_quantities",
     f"p.branch_code = i.branch_code AND julianday(i.invoice_date) - julianday(p.order_date) "
     f"BETWEEN 0 AND {INVOICE_WINDOW_DAYS}", "OR o.quantity <> l.quantity"),
]

MOVEMENT_PO = """
SELECT m.movement_id, o.po_number, o.sku, m.quantity, o.quantity
FROM wh_movements m
JOIN proc_po_lines o ON o.sku = m.sku
JOIN proc_purchase_orders p ON p.po_number = o.po_number AND p.branch_code = m.branch_code
WHERE m.movement_type = 'receipt' AND {condition}
ORDER BY (o.quantity = m.quantity) DESC,
         julianday(m.movement_date) - julianday(p.order_date), m.movement_id
"""

MOVEMENT_RULES = [
    ("exact_reference", "m.po_reference = o.po_number"),
    ("cleaned_reference", f"{po_key('m.po_reference')} = {po_key('o.po_number')}"),
    ("same_item_and_date",
     f"julianday(m.movement_date) - julianday(p.order_date) BETWEEN 0 AND {RECEIPT_WINDOW_DAYS}"),
]

PAYMENT_INVOICE = """
SELECT b.payment_id, i.invoice_id
FROM bank_payments b
CROSS JOIN payer s ON s.payment_id = b.payment_id
CROSS JOIN ap_invoices i ON i.supplier_code = s.supplier_code
WHERE i.invoice_id NOT IN (SELECT invoice_id FROM duplicates) AND {condition}
ORDER BY abs(b.amount_cents - i.total_cents),
         abs(julianday(i.due_date) - julianday(b.payment_date)), b.payment_id
"""

PAYERS = """
CREATE TEMP TABLE payer AS
SELECT b.payment_id, s.supplier_code
FROM bank_payments b
JOIN suppliers s ON upper(b.payee_name) IN
     (upper(s.supplier_name), upper(replace(s.supplier_name, ' Supplies', '')));
CREATE INDEX temp.ix_payer ON payer (payment_id);
"""

_EXACT = "b.reference_text = i.invoice_number"
_CLEANED = f"{invoice_key('b.reference_text')} = {invoice_key('i.invoice_number')}"
_AMOUNT_OK = f"abs(b.amount_cents - i.total_cents) <= {PAYMENT_TOLERANCE_CENTS}"
_AMOUNT_CLOSE = (f"abs(b.amount_cents - i.total_cents) <= "
                 f"max({CLOSE_AMOUNT_CENTS}, i.total_cents * {CLOSE_AMOUNT_PERCENT} / 100)")
_NEAR_DUE = (f"abs(julianday(b.payment_date) - julianday(i.due_date)) "
             f"<= {PAYMENT_WINDOW_DAYS}")

# Amount-backed rules run first: a mistyped reference can hit another real invoice.
PAYMENT_RULES = [
    ("exact_reference_and_amount", f"{_EXACT} AND {_AMOUNT_OK}"),
    ("cleaned_reference_and_amount", f"{_CLEANED} AND {_AMOUNT_OK}"),
    ("amount_and_date", f"{_AMOUNT_OK} AND {_NEAR_DUE}"),
    ("reference_only", f"({_EXACT} OR {_CLEANED})"),
    ("close_amount_and_date", f"{_AMOUNT_CLOSE} AND {_NEAR_DUE}"),
]


# The engine works on an in-memory copy, so indexes never touch the source file.
INDEXES = """
CREATE INDEX IF NOT EXISTS ix_po_line_sku ON proc_po_lines (sku);
CREATE INDEX IF NOT EXISTS ix_po_supplier ON proc_purchase_orders (supplier_code);
CREATE INDEX IF NOT EXISTS ix_invoice_supplier ON ap_invoices (supplier_code, branch_code);
"""


class Reconciler:
    def __init__(self, connection):
        self.db = connection
        self.db.executescript(INDEXES)
        self.findings = []

    def flag(self, kind, table, record_id, detail, related="", matched_by=""):
        self.findings.append({
            "anomaly_type": kind, "table_name": table, "record_id": record_id,
            "related_record_id": related, "matched_by": matched_by, "detail": detail})

    def find_duplicate_invoices(self):
        self.db.execute("CREATE TEMP TABLE duplicates (invoice_id INTEGER PRIMARY KEY)")
        for later, first in self.db.execute(DUPLICATE_INVOICES).fetchall():
            self.db.execute("INSERT INTO duplicates VALUES (?)", (later,))
            self.flag("duplicate_invoice", "ap_invoices", later, "identical lines billed twice",
                      related=first)

    def match_invoices(self):
        self.db.execute("""CREATE TEMP TABLE invoice_match
                           (invoice_id INTEGER PRIMARY KEY, po_number TEXT UNIQUE, rule TEXT)""")
        duplicates = {row[0] for row in self.db.execute("SELECT invoice_id FROM duplicates")}
        matched, claimed = set(), set()
        for rule, condition, line_condition in INVOICE_RULES:
            query = INVOICE_PO.format(condition=condition, line_condition=line_condition)
            for invoice_id, po_number in self.db.execute(query).fetchall():
                if invoice_id in duplicates | matched or po_number in claimed:
                    continue
                matched.add(invoice_id)
                claimed.add(po_number)
                self.db.execute("INSERT INTO invoice_match VALUES (?, ?, ?)",
                                (invoice_id, po_number, rule))

    def match_movements(self):
        self.db.execute("""CREATE TEMP TABLE movement_match
                           (movement_id INTEGER PRIMARY KEY, po_number TEXT, sku TEXT,
                            quantity INTEGER, rule TEXT)""")
        matched, received = set(), Counter()
        for rule, condition in MOVEMENT_RULES:
            query = MOVEMENT_PO.format(condition=condition)
            for movement_id, po_number, sku, quantity, ordered in self.db.execute(query).fetchall():
                # An order line cannot receive more than was ordered.
                if movement_id in matched or received[po_number, sku] + quantity > ordered:
                    continue
                matched.add(movement_id)
                received[po_number, sku] += quantity
                self.db.execute("INSERT INTO movement_match VALUES (?, ?, ?, ?, ?)",
                                (movement_id, po_number, sku, quantity, rule))

    def check_invoices(self):
        for invoice_id, printed, summed in self.db.execute("""
                SELECT i.invoice_id, i.total_cents, sum(l.quantity * l.unit_price_cents)
                FROM ap_invoices i JOIN ap_invoice_lines l USING (invoice_id)
                WHERE i.invoice_id NOT IN (SELECT invoice_id FROM duplicates)
                GROUP BY i.invoice_id
                HAVING i.total_cents <> sum(l.quantity * l.unit_price_cents)"""):
            self.flag("invoice_total_error", "ap_invoices", invoice_id,
                      f"printed {printed}, lines add to {summed}")

        for (invoice_id,) in self.db.execute("""
                SELECT invoice_id FROM ap_invoices
                WHERE invoice_id NOT IN (SELECT invoice_id FROM duplicates)
                  AND invoice_id NOT IN (SELECT invoice_id FROM invoice_match)"""):
            self.flag("invoice_without_po", "ap_invoices", invoice_id, "no matching order")

        for invoice_id, rule in self.db.execute(f"""
                SELECT DISTINCT m.invoice_id, m.rule FROM invoice_match m
                JOIN ap_invoice_lines l USING (invoice_id)
                JOIN proc_po_lines o ON o.po_number = m.po_number AND o.sku = l.sku
                WHERE l.unit_price_cents * 100
                      > o.unit_price_cents * {100 + PRICE_TOLERANCE_PERCENT}"""):
            self.flag("price_overcharge", "ap_invoices", invoice_id,
                      "unit price above order", matched_by=rule)

        for invoice_id, kind, rule in self.db.execute("""
                WITH received AS (SELECT po_number, sku, sum(quantity) AS quantity
                                  FROM movement_match GROUP BY po_number, sku)
                SELECT DISTINCT m.invoice_id,
                       CASE WHEN r.quantity IS NULL THEN 'billed_not_received'
                            ELSE 'quantity_overbilled' END,
                       m.rule
                FROM invoice_match m
                JOIN ap_invoice_lines l USING (invoice_id)
                LEFT JOIN received r ON r.po_number = m.po_number AND r.sku = l.sku
                WHERE l.quantity > coalesce(r.quantity, 0)"""):
            self.flag(kind, "ap_invoices", invoice_id, "billed more than received",
                      matched_by=rule)

    def check_receipts(self):
        for (po_number,) in self.db.execute("""
                SELECT DISTINCT r.po_number FROM movement_match r
                WHERE NOT EXISTS (
                    SELECT 1 FROM invoice_match m JOIN ap_invoice_lines l USING (invoice_id)
                    WHERE m.po_number = r.po_number AND l.sku = r.sku)"""):
            self.flag("received_not_billed", "proc_purchase_orders", po_number,
                      "goods received, never invoiced")

    def check_payments(self):
        self.db.executescript(PAYERS)
        paid_by, matched = {}, {}
        for rule, condition in PAYMENT_RULES:
            query = PAYMENT_INVOICE.format(condition=condition)
            for payment_id, invoice_id in self.db.execute(query).fetchall():
                if payment_id not in matched and invoice_id not in paid_by:
                    matched[payment_id] = (invoice_id, rule)
                    paid_by[invoice_id] = [payment_id]

        # A leftover payment that fits an already paid invoice is a second payment.
        query = PAYMENT_INVOICE.format(
            condition=f"({_EXACT} OR {_CLEANED} OR {_AMOUNT_OK} AND "
                      f"julianday(b.payment_date) - julianday(i.due_date) "
                      f"BETWEEN -{PAYMENT_WINDOW_DAYS} AND {REPEAT_PAYMENT_DAYS})")
        extras = set()
        for payment_id, invoice_id in self.db.execute(query).fetchall():
            if payment_id not in matched and payment_id not in extras and invoice_id in paid_by:
                extras.add(payment_id)
                paid_by[invoice_id].append(payment_id)

        self.payment_links = paid_by    # read by export_powerbi.py

        for invoice_id, payments in paid_by.items():
            first, *later = sorted(payments)    # IDs follow payment date
            for payment_id in later:
                self.flag("duplicate_payment", "bank_payments", payment_id,
                          "invoice already paid", related=first)
            amount, total = self.db.execute(
                "SELECT b.amount_cents, i.total_cents FROM bank_payments b, ap_invoices i "
                "WHERE b.payment_id = ? AND i.invoice_id = ?", (first, invoice_id)).fetchone()
            if abs(amount - total) > PAYMENT_TOLERANCE_CENTS:
                self.flag("payment_amount_mismatch", "bank_payments", first,
                          f"paid {amount}, invoiced {total}", related=invoice_id,
                          matched_by=matched.get(first, ("", ""))[1])

        for (payment_id,) in self.db.execute("SELECT payment_id FROM bank_payments"):
            if payment_id not in matched and payment_id not in extras:
                self.flag("payment_without_invoice", "bank_payments", payment_id,
                          "no invoice fits")

    def run(self):
        self.find_duplicate_invoices()
        self.match_invoices()
        self.match_movements()
        self.check_invoices()
        self.check_receipts()
        self.check_payments()
        return self.findings


def main(folder=HERE / "data"):
    database = folder / "recon.db"
    if not database.exists():
        raise SystemExit("No database found. Run: python generate_data.py")
    source = sqlite3.connect(database)
    connection = sqlite3.connect(":memory:")
    source.backup(connection)
    source.close()
    findings = Reconciler(connection).run()
    connection.close()

    with (folder / "findings.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(findings[0]) if findings else
                                ["anomaly_type", "table_name", "record_id"])
        writer.writeheader()
        writer.writerows(findings)

    print("*** ALL DATA IS SYNTHETIC ***")
    for kind, count in sorted(Counter(f["anomaly_type"] for f in findings).items()):
        print(f"{kind:26}{count:>5}")
    print(f"{'total findings':26}{len(findings):>5}  -> {folder / 'findings.csv'}")


if __name__ == "__main__":
    main()
