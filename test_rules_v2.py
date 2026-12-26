"""Rules version 2: positive, negative and boundary cases on SYNTHETIC records.

Starting point (from test_reconcile): 10 units at 1000 cents ordered, received on
2026-01-05, billed (10000) and paid in full.

The expectations in test_scenarios.py are PROPOSED REVIEW CASES, not frozen
production rules. Version 2 meets four of the nine that version 1 did not; the
other five are still open for review.
"""
import unittest

import test_reconcile
import test_scenarios
from rules_v2 import ReconcilerV2


def run(change="", **options):
    case = test_reconcile.ReconcileTest()
    case.setUp()
    case.db.executescript(change)
    engine = ReconcilerV2(case.db, **options)
    findings = sorted(f["anomaly_type"] for f in engine.run())
    case.db.close()
    return findings


def movement(movement_id, day, kind, quantity, reference="'PO-000001'"):
    return (f"INSERT INTO wh_movements VALUES ({movement_id}, 'BR01', '{day}', '{kind}', "
            f"'SKU1', {quantity}, {reference});")


def credit(invoice_id, quantity, reference="'PO-000001'"):
    total = -quantity * 1000
    return (f"INSERT INTO ap_invoices VALUES ({invoice_id}, 'S001-{invoice_id:05d}', 'S001', "
            f"'BR01', '2026-01-09', '2026-02-08', {reference}, {total});"
            f"INSERT INTO ap_invoice_lines VALUES ({invoice_id}, 1, 'SKU1', {-quantity}, 1000);")


def pay(first, *others, reference="'S001-00001'"):
    """Replace the single payment with `first`, then add further payments."""
    sql = f"UPDATE bank_payments SET amount_cents = {first};"
    for number, amount in enumerate(others, 2):
        sql += (f"INSERT INTO bank_payments VALUES ({number}, '2026-02-0{number}', "
                f"'Amber Foods Supplies', {amount}, {reference});")
    return sql


class EmptyInvoiceTest(unittest.TestCase):
    EMPTY = ("INSERT INTO ap_invoices VALUES (2, 'S001-00002', 'S001', 'BR01', '2026-03-05', "
             "'2026-04-04', {reference}, {total});")

    def test_positive(self):
        self.assertEqual(run(self.EMPTY.format(reference="NULL", total=999999)),
                         ["invoice_without_po"])

    def test_negative_invoice_with_lines(self):
        self.assertEqual(run(), [])

    def test_boundary_zero_total_and_valid_reference(self):
        self.assertEqual(run(self.EMPTY.format(reference="'PO-000001'", total=0)),
                         ["invoice_without_po"])


class ReturnTest(unittest.TestCase):
    RETURN = movement(2, "2026-01-08", "return", 4)

    def test_positive_return_without_credit(self):
        self.assertEqual(run(self.RETURN), ["quantity_overbilled"])

    def test_negative_credit_covers_return(self):
        self.assertEqual(run(self.RETURN + credit(2, 4)), [])

    def test_payment_net_of_credit_is_accepted(self):
        self.assertEqual(run(self.RETURN + credit(2, 4) + pay(6000)), [])

    def test_boundary_credit_one_unit_short(self):
        self.assertEqual(run(self.RETURN + credit(2, 3)), ["quantity_overbilled"])

    def test_everything_returned_without_credit(self):
        self.assertEqual(run(movement(2, "2026-01-08", "return", 10)), ["quantity_overbilled"])

    def test_replacement_delivery(self):
        self.assertEqual(run(self.RETURN + movement(3, "2026-01-12", "receipt", 4)), [])

    def test_unreferenced_return_with_one_possible_order(self):
        self.assertEqual(run(movement(2, "2026-01-08", "return", 4, "NULL")),
                         ["quantity_overbilled"])

    def test_return_dated_before_delivery_is_not_linked(self):
        self.assertEqual(run(movement(2, "2026-01-02", "return", 4, "NULL")), [])

    def test_credit_note_matching_no_order(self):
        self.assertEqual(run(credit(2, 4, "NULL")), ["invoice_without_po"])

    def test_repeated_credit_note(self):
        self.assertEqual(run(self.RETURN + credit(2, 4) + credit(3, 4)), ["duplicate_invoice"])


class GracePeriodTest(unittest.TestCase):
    UNBILLED = ("DELETE FROM bank_payments; DELETE FROM ap_invoice_lines; "
                "DELETE FROM ap_invoices;")

    def test_negative_inside_grace(self):
        self.assertEqual(run(self.UNBILLED, as_of="2026-01-18"), [])     # 13 days

    def test_boundary_exactly_14_days(self):
        self.assertEqual(run(self.UNBILLED, as_of="2026-01-19"), [])

    def test_positive_15_days(self):
        self.assertEqual(run(self.UNBILLED, as_of="2026-01-20"), ["received_not_billed"])

    def test_grace_is_configurable(self):
        self.assertEqual(run(self.UNBILLED, as_of="2026-01-05", grace_days=0), [])
        self.assertEqual(run(self.UNBILLED, as_of="2026-01-06", grace_days=0),
                         ["received_not_billed"])

    def test_default_as_of_is_latest_date_in_data(self):
        self.assertEqual(run(self.UNBILLED), [])

    def test_fully_returned_unbilled_goods(self):
        self.assertEqual(run(self.UNBILLED + movement(2, "2026-01-08", "return", 10),
                             as_of="2026-03-01"), [])


class InstalmentTest(unittest.TestCase):
    def test_positive_two_and_three_parts(self):
        self.assertEqual(run(pay(5000, 5000)), [])
        self.assertEqual(run(pay(3000, 3000, 4000)), [])

    def test_boundary_total_just_inside_tolerance(self):
        self.assertEqual(run(pay(5000, 4900)), [])
        self.assertEqual(run(pay(5000, 5100)), [])

    def test_boundary_total_just_outside_tolerance(self):
        self.assertEqual(run(pay(5000, 4899)), ["payment_amount_mismatch"])
        self.assertEqual(run(pay(5000, 5101)), ["payment_amount_mismatch"])

    def test_extra_payment_after_settlement(self):
        self.assertEqual(run(pay(5000, 5000, 5000)), ["duplicate_payment"])

    def test_negative_two_full_payments_stay_a_duplicate(self):
        self.assertEqual(run(pay(10000, 10000)), ["duplicate_payment"])

    def test_single_part_stays_a_mismatch(self):
        self.assertEqual(run(pay(5000)), ["payment_amount_mismatch"])

    def test_unreferenced_second_part(self):
        self.assertEqual(run(pay(6000, 4000, reference="NULL")), [])

    def test_two_possible_second_parts_are_not_guessed(self):
        self.assertNotEqual(run(pay(6000, 4000, 4000, reference="NULL")), [])

    def test_wrong_reference_on_full_payments_is_not_an_instalment(self):
        """Two other invoices are paid in full, both quoting the unpaid first one."""
        change = "DELETE FROM bank_payments;"
        for number, price in ((2, 400), (3, 300)):
            change += f"""
                INSERT INTO proc_purchase_orders VALUES
                    ('PO-00000{number}', 'S001', 'BR01', '2026-01-01');
                INSERT INTO proc_po_lines VALUES
                    ('PO-00000{number}', 1, 'SKU{number}', 10, {price});
                INSERT INTO wh_movements VALUES ({number}, 'BR01', '2026-01-05', 'receipt',
                    'SKU{number}', 10, 'PO-00000{number}');
                INSERT INTO ap_invoices VALUES ({number}, 'S001-0000{number}', 'S001', 'BR01',
                    '2026-01-06', '2026-02-05', 'PO-00000{number}', {price * 10});
                INSERT INTO ap_invoice_lines VALUES ({number}, 1, 'SKU{number}', 10, {price});
                INSERT INTO bank_payments VALUES ({number}, '2026-02-01',
                    'Amber Foods Supplies', {price * 10}, 'S001-00001');"""
        self.assertEqual(run(change), [])

    def test_known_limit_both_parts_unreferenced(self):
        change = pay(5000, 5000, reference="NULL")
        change += "UPDATE bank_payments SET reference_text = NULL;"
        # Still two false alarms: one half is "close" to the total under version 1.
        self.assertEqual(run(change), ["payment_amount_mismatch", "payment_without_invoice"])


class ScenarioReviewTest(unittest.TestCase):
    """PROPOSED REVIEW CASES: a failure here asks for review, not an automatic fix."""

    STILL_OPEN = {
        "one order billed on two invoices",
        "same invoice number resubmitted with a new price",
        "delivery that matches no order",
        "fewer units billed than delivered",
        "transposed delivery reference competing with a blank one",
    }

    def test_open_review_cases(self):
        differing = {name for name, (change, expected, _) in test_scenarios.SCENARIOS.items()
                     if run(change) != expected}
        self.assertEqual(differing, self.STILL_OPEN)


if __name__ == "__main__":
    unittest.main()
