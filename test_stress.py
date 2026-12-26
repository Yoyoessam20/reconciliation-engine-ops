"""The harder SYNTHETIC profiles change only what they claim to change."""
import unittest
from collections import Counter

import evaluate_extended
import generate_data as gen
import stress

SEED = 9001     # used only by these tests


class StressTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plain = gen.Generator(SEED).run()
        cls.data = {name: kind(SEED).run() for name, kind in stress.PROFILES.items()}

    def labels(self, data):
        return Counter(a["type"] for a in data.anomalies)

    def test_typos_and_instalments_keep_the_labels(self):
        for name in ("unfamiliar_typos", "instalments"):
            self.assertEqual(self.labels(self.data[name]), self.labels(self.plain), name)

    def test_instalments_preserve_total_money_paid(self):
        data = self.data["instalments"]
        self.assertGreater(len(data.payments), len(self.plain.payments))
        self.assertEqual(sum(p["amount"] for p in data.payments),
                         sum(p["amount"] for p in self.plain.payments))

    def test_typos_change_references_only(self):
        data = self.data["unfamiliar_typos"]
        self.assertEqual(sum(i["total"] for i in data.invoices),
                         sum(i["total"] for i in self.plain.invoices))
        self.assertNotEqual([p["reference"] for p in data.payments],
                            [p["reference"] for p in self.plain.payments])

    def test_combined_errors_add_one_label_per_overcharge(self):
        labels = self.labels(self.data["combined_errors"])
        self.assertEqual(labels["quantity_overbilled"], 40)
        self.assertEqual(sum(labels.values()), 220)

    def test_frozen_extended_report_reproduces(self):
        self.assertEqual(evaluate_extended.build_report(),
                         evaluate_extended.FROZEN.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
