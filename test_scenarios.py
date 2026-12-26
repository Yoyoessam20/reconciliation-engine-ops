"""Hand-written business scenarios on SYNTHETIC records, independent of the generator.

Each case states what a finance user would expect (PROPOSED, not yet approved as
a rule) and what rules version 1 really does. The test pins version 1 behaviour,
so no rule can change unnoticed. A case where the two differ is a known gap.

IMPORTANT: the 9 differing expectations are PROPOSED REVIEW CASES, not frozen
production rules. Rules version 2 addresses four of them (see test_rules_v2.py).
"""
import unittest

import test_reconcile

# Two more orders for SKU2: 51 units (PO-000012) and, later, 94 units (PO-000123).
TWO_ORDERS = """
INSERT INTO proc_purchase_orders VALUES ('PO-000012', 'S001', 'BR01', '2026-01-02');
INSERT INTO proc_purchase_orders VALUES ('PO-000123', 'S001', 'BR01', '2026-01-07');
INSERT INTO proc_po_lines VALUES ('PO-000012', 1, 'SKU2', 51, 1000);
INSERT INTO proc_po_lines VALUES ('PO-000123', 1, 'SKU2', 94, 1000);
INSERT INTO wh_movements VALUES (2, 'BR01', '2026-01-06', 'receipt', 'SKU2', 32, 'PO-000012');
INSERT INTO wh_movements VALUES (3, 'BR01', '2026-01-10', 'receipt', 'SKU2', 19, NULL);
INSERT INTO wh_movements VALUES (4, 'BR01', '2026-01-10', 'receipt', 'SKU2', 50, 'PO-000123');
INSERT INTO wh_movements VALUES (5, 'BR01', '2026-01-11', 'receipt', 'SKU2', 44, 'PO-000132');
INSERT INTO ap_invoices VALUES
    (2, 'S001-00002', 'S001', 'BR01', '2026-01-12', '2026-02-11', 'PO-000012', 51000);
INSERT INTO ap_invoices VALUES
    (3, 'S001-00003', 'S001', 'BR01', '2026-01-13', '2026-02-12', 'PO-000123', 94000);
INSERT INTO ap_invoice_lines VALUES (2, 1, 'SKU2', 51, 1000);
INSERT INTO ap_invoice_lines VALUES (3, 1, 'SKU2', 94, 1000);
INSERT INTO bank_payments VALUES
    (2, '2026-02-08', 'Amber Foods Supplies', 51000, 'S001-00002');
INSERT INTO bank_payments VALUES
    (3, '2026-02-09', 'Amber Foods Supplies', 94000, 'S001-00003');
"""

# name: (change to one clean order, proposed expectation, version 1 result)
SCENARIOS = {
    "cheaper than ordered": (
        """UPDATE ap_invoice_lines SET unit_price_cents = 900;
           UPDATE ap_invoices SET total_cents = 9000;
           UPDATE bank_payments SET amount_cents = 9000;""", [], []),
    "unfamiliar payment reference, right amount": (
        "UPDATE bank_payments SET reference_text = 'INV-S001-00001 JAN';", [], []),
    "letter O typed for zero": (
        "UPDATE ap_invoices SET po_reference = 'PO-OOOOO1';", [], []),
    "goods returned after billing, no credit": (
        """INSERT INTO wh_movements VALUES
               (2, 'BR01', '2026-01-08', 'return', 'SKU1', 4, 'PO-000001');""",
        ["quantity_overbilled"], []),
    "delivered yesterday, invoice not due yet": (
        """INSERT INTO proc_purchase_orders VALUES
               ('PO-000002', 'S001', 'BR01', '2026-11-25');
           INSERT INTO proc_po_lines VALUES ('PO-000002', 1, 'SKU2', 5, 1000);
           INSERT INTO wh_movements VALUES
               (2, 'BR01', '2026-11-29', 'receipt', 'SKU2', 5, 'PO-000002');""",
        [], ["received_not_billed"]),
    "invoice with no lines": (
        """INSERT INTO proc_purchase_orders VALUES
               ('PO-000002', 'S001', 'BR01', '2026-03-01');
           INSERT INTO proc_po_lines VALUES ('PO-000002', 1, 'SKU2', 5, 1000);
           INSERT INTO ap_invoices VALUES
               (2, 'S001-00002', 'S001', 'BR01', '2026-03-05', '2026-04-04', NULL, 999999);""",
        ["invoice_without_po"], []),
    "paid in two instalments": (
        """UPDATE bank_payments SET amount_cents = 5000;
           INSERT INTO bank_payments VALUES
               (2, '2026-02-02', 'Amber Foods Supplies', 5000, 'S001-00001');""",
        [], ["duplicate_payment", "payment_amount_mismatch"]),
    "one order billed on two invoices": (
        """UPDATE ap_invoice_lines SET quantity = 5;
           UPDATE ap_invoices SET total_cents = 5000;
           UPDATE bank_payments SET amount_cents = 5000;
           INSERT INTO ap_invoices VALUES (2, 'S001-00002', 'S001', 'BR01', '2026-01-07',
               '2026-02-06', 'PO-000001', 5000);
           INSERT INTO ap_invoice_lines VALUES (2, 1, 'SKU1', 5, 1000);""",
        [], ["duplicate_invoice"]),
    "same invoice number resubmitted with a new price": (
        """INSERT INTO ap_invoices VALUES (2, 'S001-00001', 'S001', 'BR01', '2026-01-09',
               '2026-02-08', 'PO-000001', 12000);
           INSERT INTO ap_invoice_lines VALUES (2, 1, 'SKU1', 10, 1200);""",
        ["duplicate_invoice"], ["invoice_without_po"]),
    "delivery that matches no order": (
        """INSERT INTO wh_movements VALUES
               (2, 'BR01', '2026-01-05', 'receipt', 'SKU9', 50, NULL);""",
        ["unmatched_delivery"], []),
    "fewer units billed than delivered": (
        """UPDATE ap_invoice_lines SET quantity = 8;
           UPDATE ap_invoices SET total_cents = 8000;
           UPDATE bank_payments SET amount_cents = 8000;""",
        ["received_not_billed"], []),
    "transposed delivery reference competing with a blank one": (
        TWO_ORDERS, [], ["quantity_overbilled", "quantity_overbilled"]),
}

KNOWN_GAPS = 9


class ScenarioTest(unittest.TestCase):
    def test_version_1_behaviour_is_unchanged(self):
        for name, (change, _, current) in SCENARIOS.items():
            with self.subTest(name):
                case = test_reconcile.ReconcileTest()
                case.setUp()
                try:
                    self.assertEqual(case.found(change), current)
                finally:
                    case.tearDown()

    def test_known_gap_count(self):
        gaps = [n for n, (_, expected, current) in SCENARIOS.items() if expected != current]
        self.assertEqual(len(gaps), KNOWN_GAPS, gaps)


if __name__ == "__main__":
    unittest.main()
