"""Small hand-built SYNTHETIC cases, independent of the data generator."""
import sqlite3
import unittest
from pathlib import Path

from reconcile import Reconciler

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        """One clean order: 10 units at 1000 cents, received, billed and paid."""
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(SCHEMA)
        self.db.executescript("""
            INSERT INTO suppliers VALUES ('S001', 'Amber Foods Supplies', 30);
            INSERT INTO proc_purchase_orders VALUES ('PO-000001', 'S001', 'BR01', '2026-01-01');
            INSERT INTO proc_po_lines VALUES ('PO-000001', 1, 'SKU1', 10, 1000);
            INSERT INTO wh_movements VALUES
                (1, 'BR01', '2026-01-05', 'receipt', 'SKU1', 10, 'PO-000001');
            INSERT INTO ap_invoices VALUES
                (1, 'S001-00001', 'S001', 'BR01', '2026-01-06', '2026-02-05',
                 'PO-000001', 10000);
            INSERT INTO ap_invoice_lines VALUES (1, 1, 'SKU1', 10, 1000);
            INSERT INTO bank_payments VALUES
                (1, '2026-02-01', 'Amber Foods Supplies', 10000, 'S001-00001');
        """)

    def tearDown(self):
        self.db.close()

    def found(self, change=""):
        self.db.executescript(change)
        return sorted(f["anomaly_type"] for f in Reconciler(self.db).run())

    def test_clean_order_has_no_findings(self):
        self.assertEqual(self.found(), [])

    def test_messy_references_alone_are_not_anomalies(self):
        self.assertEqual(self.found("""
            UPDATE wh_movements SET po_reference = NULL;
            UPDATE ap_invoices SET po_reference = 'po 1';
            UPDATE bank_payments SET reference_text = 's0011', payee_name = 'AMBER FOODS';
        """), [])

    def test_differences_inside_tolerance_are_ignored(self):
        self.assertEqual(self.found("""
            UPDATE ap_invoice_lines SET unit_price_cents = 1010;
            UPDATE ap_invoices SET total_cents = 10100;
            UPDATE bank_payments SET amount_cents = 10200;
        """), [])

    def test_price_above_tolerance(self):
        self.assertEqual(self.found("""
            UPDATE ap_invoice_lines SET unit_price_cents = 1011;
            UPDATE ap_invoices SET total_cents = 10110;
            UPDATE bank_payments SET amount_cents = 10110;
        """), ["price_overcharge"])

    def test_short_delivery(self):
        self.assertEqual(self.found("UPDATE wh_movements SET quantity = 9;"),
                         ["quantity_overbilled"])

    def test_nothing_delivered(self):
        self.assertEqual(self.found("DELETE FROM wh_movements;"), ["billed_not_received"])

    def test_missing_invoice_and_payment(self):
        self.assertEqual(self.found("""
            DELETE FROM ap_invoice_lines; DELETE FROM ap_invoices; DELETE FROM bank_payments;
        """), ["received_not_billed"])

    def test_wrong_printed_total(self):
        self.assertEqual(self.found("""
            UPDATE ap_invoices SET total_cents = 10001;
        """), ["invoice_total_error"])

    def test_duplicate_invoice(self):
        self.assertEqual(self.found("""
            INSERT INTO ap_invoices VALUES
                (2, 'S001 1', 'S001', 'BR01', '2026-01-09', '2026-02-08', NULL, 10000);
            INSERT INTO ap_invoice_lines VALUES (2, 1, 'SKU1', 10, 1000);
        """), ["duplicate_invoice"])

    def test_duplicate_payment(self):
        self.assertEqual(self.found("""
            INSERT INTO bank_payments VALUES
                (2, '2026-02-20', 'Amber Foods Supplies', 10000, NULL);
        """), ["duplicate_payment"])

    def test_wrong_amount(self):
        self.assertEqual(self.found("UPDATE bank_payments SET amount_cents = 10101;"),
                         ["payment_amount_mismatch"])

    def test_payment_to_unknown_payee(self):
        self.assertEqual(self.found("""
            INSERT INTO bank_payments VALUES (2, '2026-03-01', 'Unknown Co', 500, 'FEE');
        """), ["payment_without_invoice"])


if __name__ == "__main__":
    unittest.main()
