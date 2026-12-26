"""Checks the SYNTHETIC dataset against its own ground truth.

Uses the generator's hidden true links, which the Phase 2 engine never sees.
"""
import csv
import sqlite3
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path

import generate_data as gen


def quantities(rows):
    totals = Counter()
    for row in rows:
        totals[row["sku"]] += row["quantity"]
    return totals


def find_problems(data):
    """Re-derive every anomaly from the records alone, as (type, id) pairs."""
    found = set()
    orders = {c["po"]["number"]: c["po"] for c in data.chains}
    receipts, invoices, payments = defaultdict(list), defaultdict(list), defaultdict(list)
    for m in data.movements:
        receipts[m["true_po"]].append(m)
    for i in data.invoices:
        invoices[i["true_po"]].append(i)
    for p in data.payments:
        if p["invoice"] is None:
            found.add(("payment_without_invoice", p["payment_id"]))
        else:
            payments[p["invoice"]["invoice_id"]].append(p)

    for invoice in data.invoices:
        if invoice["total"] != gen.line_total(invoice["lines"]):
            found.add(("invoice_total_error", invoice["invoice_id"]))
        if invoice["true_po"] is None:
            found.add(("invoice_without_po", invoice["invoice_id"]))
        paid = sorted(payments[invoice["invoice_id"]], key=lambda p: p["payment_id"])
        if paid and abs(paid[0]["amount"] - invoice["total"]) > gen.PAYMENT_TOLERANCE_CENTS:
            found.add(("payment_amount_mismatch", paid[0]["payment_id"]))
        found.update(("duplicate_payment", extra["payment_id"]) for extra in paid[1:])
        if not paid and invoice["due"] <= gen.AS_OF:
            # Only an injected duplicate may be overdue and unpaid.
            if len(invoices[invoice["true_po"]]) < 2:
                found.add(("unexplained_unpaid", invoice["invoice_id"]))

    for number, po in orders.items():
        ordered = quantities(po["lines"])
        received = quantities(receipts[number])
        billed_invoices = sorted(invoices[number], key=lambda i: i["invoice_id"])
        found.update(("duplicate_invoice", extra["invoice_id"]) for extra in billed_invoices[1:])
        if not billed_invoices:
            found.add(("received_not_billed", number))
            continue
        invoice = billed_invoices[0]
        billed = quantities(invoice["lines"])
        if any(received[sku] > billed[sku] == 0 for sku in ordered):
            found.add(("received_not_billed", number))
        for sku in billed:
            if received[sku] == 0:
                found.add(("billed_not_received", invoice["invoice_id"]))
            elif billed[sku] > received[sku]:
                found.add(("quantity_overbilled", invoice["invoice_id"]))
        price = {line["sku"]: line["price"] for line in po["lines"]}
        if any(line["price"] > price[line["sku"]] * (1 + gen.PRICE_TOLERANCE)
               for line in invoice["lines"]):
            found.add(("price_overcharge", invoice["invoice_id"]))
    return found


class GeneratorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        print("\n*** Testing SYNTHETIC data ***")
        cls.data = gen.Generator().run()

    def labels(self):
        return {(a["type"], gen.locate(a["record"])[1]) for a in self.data.anomalies}

    def test_200_anomalies_in_equal_tiers(self):
        counts = Counter((a["type"], a["difficulty"]) for a in self.data.anomalies)
        self.assertEqual(len(self.data.anomalies), 200)
        self.assertEqual(len(counts), 30)
        for (_, tier), count in counts.items():
            self.assertEqual(count, gen.TIERS[tier])

    def test_data_contains_exactly_the_labeled_anomalies(self):
        found, labeled = find_problems(self.data), self.labels()
        self.assertEqual(labeled - found, set(), "labeled but not present in the data")
        self.assertEqual(found - labeled, set(), "present in the data but not labeled")

    def test_hidden_references_do_not_match_exactly(self):
        numbers = {i["invoice_id"]: i["number"] for i in self.data.invoices}
        for anomaly in self.data.anomalies:
            if anomaly["difficulty"] == "hidden" and anomaly["type"] == "duplicate_payment":
                payment = anomaly["record"]
                self.assertNotEqual(payment["reference"],
                                    numbers[payment["invoice"]["invoice_id"]])

    def test_same_seed_gives_same_files(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / "a.csv", Path(folder) / "b.csv"]
            for path in paths:
                gen.write_ground_truth(gen.Generator().run(), path)
            self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())

    def test_database_loads_and_labels_point_to_real_rows(self):
        keys = {"ap_invoices": "invoice_id", "bank_payments": "payment_id",
                "proc_purchase_orders": "po_number"}
        with tempfile.TemporaryDirectory() as folder:
            gen.write_database(self.data, Path(folder) / "recon.db")
            gen.write_ground_truth(self.data, Path(folder) / "truth.csv")
            connection = sqlite3.connect(Path(folder) / "recon.db")
            with open(Path(folder) / "truth.csv", newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    table = row["table_name"]
                    hit = connection.execute(
                        f"SELECT 1 FROM {table} WHERE {keys[table]} = ?",
                        (row["record_id"],)).fetchone()
                    self.assertIsNotNone(hit, row["anomaly_id"])
                    self.assertEqual(row["data_origin"], "SYNTHETIC")
            connection.close()


if __name__ == "__main__":
    unittest.main()
