"""The money involved in a finding, in integer cents (SYNTHETIC data).

No amount here is a confirmed loss. Each has one category:

  overpaid    more money left the bank than the invoice supports
  underpaid   less was paid than invoiced
  at_risk     billed but not supported; whether it was paid is not assessed
  owed        goods received that the supplier has not billed
  unverified  no document to check the money against

Call describe() after the engine has run: it reads the engine's match tables.
Tables are named main.* because rules version 2 hides rows behind temp views.
"""
import re

from reconcile import PRICE_TOLERANCE_PERCENT

CATEGORIES = ("overpaid", "underpaid", "at_risk", "owed", "unverified")
UNASSIGNED = "UNASSIGNED"       # payments carry no branch of their own

# The engine's own figures, so instalments and credit notes are already counted.
MISMATCH = re.compile(r"paid (\d+)(?: in \d+ payments)?, invoiced (-?\d+)")

# An order may list a product twice; joining the raw lines would count money twice.
ORDER_PRICES = """(SELECT po_number, sku, max(unit_price_cents) AS unit_price_cents
                   FROM main.proc_po_lines GROUP BY po_number, sku)"""


def dollars(cents):
    """1234567 -> '12345.67', using integers only."""
    whole, rest = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{whole}.{rest:02d}"


def _row(db, query, *parameters):
    return db.execute(query, parameters).fetchone()


def _invoice(db, invoice_id):
    return _row(db, "SELECT branch_code, total_cents FROM main.ap_invoices WHERE invoice_id = ?",
                invoice_id)


def _payment(db, paid_invoice, finding):
    kind, record = finding["anomaly_type"], finding["record_id"]
    if kind == "payment_amount_mismatch":
        paid, invoiced = map(int, MISMATCH.fullmatch(finding["detail"]).groups())
        branch = _invoice(db, finding["related_record_id"])[0]
        return branch, abs(paid - invoiced), "overpaid" if paid > invoiced else "underpaid"
    amount, = _row(db, "SELECT amount_cents FROM main.bank_payments WHERE payment_id = ?", record)
    invoice = paid_invoice.get(int(record))
    branch = UNASSIGNED if invoice is None else _invoice(db, invoice)[0]
    return branch, amount, "overpaid" if kind == "duplicate_payment" else "unverified"


def _unbilled(db, po_number):
    branch, = _row(db, "SELECT branch_code FROM main.proc_purchase_orders WHERE po_number = ?",
                   po_number)
    cents, = _row(db, f"""
        SELECT sum(r.quantity * o.unit_price_cents) FROM movement_match r
        JOIN {ORDER_PRICES} o ON o.po_number = r.po_number AND o.sku = r.sku
        WHERE r.po_number = ? AND r.rule <> 'credit_note' AND NOT EXISTS (
            SELECT 1 FROM invoice_match m JOIN ap_invoice_lines l USING (invoice_id)
            WHERE m.po_number = r.po_number AND l.sku = r.sku)""", po_number)
    return branch, cents, "owed"


def describe(db, paid_invoice, finding):
    """Return (branch, cents, category). cents is None if it cannot be computed.

    paid_invoice maps payment_id to invoice_id (from the engine's payment_links).
    """
    kind, record = finding["anomaly_type"], finding["record_id"]
    if finding["table_name"] == "bank_payments":
        return _payment(db, paid_invoice, finding)
    if finding["table_name"] == "proc_purchase_orders":
        return _unbilled(db, record)

    branch, total = _invoice(db, record)
    lines, = _row(db, "SELECT sum(quantity * unit_price_cents) FROM ap_invoice_lines "
                      "WHERE invoice_id = ?", record)
    if total < 0:       # a credit note: money due to us, so never "at risk"
        cents = abs(total - lines) if kind == "invoice_total_error" else abs(total)
        return branch, cents, "unverified"
    if kind == "invoice_without_po":
        return branch, total, "unverified"
    if kind == "duplicate_invoice":
        return branch, total, "at_risk"
    if kind == "invoice_total_error":
        return branch, abs(total - lines), "at_risk" if total > lines else "unverified"
    if kind == "price_overcharge":
        excess, = _row(db, f"""
            SELECT sum(l.quantity * (l.unit_price_cents - o.unit_price_cents))
            FROM invoice_match m JOIN ap_invoice_lines l USING (invoice_id)
            JOIN {ORDER_PRICES} o ON o.po_number = m.po_number AND o.sku = l.sku
            WHERE m.invoice_id = ? AND l.unit_price_cents * 100
                  > o.unit_price_cents * {100 + PRICE_TOLERANCE_PERCENT}""", record)
        return branch, excess, "at_risk"

    # quantity_overbilled: short lines. billed_not_received: lines with nothing received.
    short, = _row(db, f"""
        WITH received AS (SELECT po_number, sku, sum(quantity) AS quantity
                          FROM movement_match GROUP BY po_number, sku)
        SELECT sum((l.quantity - coalesce(r.quantity, 0)) * l.unit_price_cents)
        FROM invoice_match m JOIN ap_invoice_lines l USING (invoice_id)
        LEFT JOIN received r ON r.po_number = m.po_number AND r.sku = l.sku
        WHERE m.invoice_id = ? AND l.quantity > coalesce(r.quantity, 0)
          AND r.quantity IS {'NULL' if kind == 'billed_not_received' else 'NOT NULL'}""", record)
    return branch, short, "at_risk"


def payment_index(engine):
    return {payment: invoice for invoice, payments in engine.payment_links.items()
            for payment in payments}
