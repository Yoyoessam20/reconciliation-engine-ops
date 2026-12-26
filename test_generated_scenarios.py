"""The generated SYNTHETIC scenarios contain what they claim."""
import unittest
from collections import Counter

import generate_data as gen
import generated_scenarios as scenarios

SEED = 9002     # used only by these tests


class GeneratedScenarioTest(unittest.TestCase):
    def labels(self, kind):
        return Counter(a["type"] for a in kind(SEED).run().anomalies)

    def test_returns(self):
        data = scenarios.Returns(SEED).run()
        returns = [m for m in data.movements if m.get("type") == "return"]
        credits = [i for i in data.invoices if i["total"] < 0]
        self.assertEqual((len(returns), len(credits)), (75, 45))
        self.assertEqual(self.labels(scenarios.Returns)["quantity_overbilled"], 20 + 45)

    def test_empty_invoices(self):
        data = scenarios.EmptyInvoices(SEED).run()
        self.assertEqual(sum(not i["lines"] for i in data.invoices), 20)
        self.assertEqual(self.labels(scenarios.EmptyInvoices)["invoice_without_po"], 20 + 20)

    def test_grace_period_labels_only_deliveries_older_than_14_days(self):
        data = scenarios.GracePeriod(SEED).run()
        ages = {(gen.AS_OF - m["date"]).days for c in data.chains if c["invoice"] is None
                for m in c["receipts"]}
        self.assertEqual(ages, set(scenarios.DELIVERY_AGES))
        self.assertEqual(self.labels(scenarios.GracePeriod)["received_not_billed"], 20 + 15)

    def test_frozen_report_reproduces(self):
        self.assertEqual(scenarios.build_report(),
                         scenarios.FROZEN.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
