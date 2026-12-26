"""SYNTHETIC datasets that exercise returns, empty invoices and the grace period.

The labels state the business meaning of rules version 2 and were written by the
same author, so they check behaviour at volume rather than independent accuracy.
Seeds 8001-8005 were fixed before their first run.

  python generated_scenarios.py          print v1 and v2 results
  python generated_scenarios.py freeze   store them once
"""
import sys
from datetime import timedelta

import evaluate
import generate_data as gen
import stress
from compare_rules import ENGINES, totals

SEEDS = [8001, 8002, 8003, 8004, 8005]
FROZEN = evaluate.HERE / "benchmarks" / "rules_v2" / "generated.txt"

RETURN_CASES = {"uncredited": 30, "credited": 30, "credit_one_short": 15}
EMPTY_INVOICES = 20
DELIVERY_AGES = [1, 7, 13, 14, 15, 16, 30]      # days before AS_OF, never billed
ORDERS_PER_AGE = 5
GRACE_DAYS = 14


class Returns(stress.Stressed):
    """Goods go back after billing: without credit, with credit, or part credit."""

    def stress(self):
        rng = self.extra
        kinds = [kind for kind, count in RETURN_CASES.items() for _ in range(count)]
        for kind, chain in zip(kinds, rng.sample(self.clean_chains(), len(kinds))):
            po, invoice = chain["po"], chain["invoice"]
            line = rng.choice(invoice["lines"])
            quantity = rng.randint(2, 5)
            day = max(r["date"] for r in chain["receipts"] if r["sku"] == line["sku"])
            day += timedelta(days=rng.randint(1, 3))
            self.movements.append({
                "type": "return", "branch": po["branch"], "date": day, "sku": line["sku"],
                "quantity": quantity, "true_po": po["number"],
                "po_reference": gen.noisy(po["number"], rng)})
            if kind != "uncredited":
                credited = quantity if kind == "credited" else quantity - 1
                note = {"line_number": 1, "sku": line["sku"], "quantity": -credited,
                        "price": line["price"]}
                self._invoice(po["supplier"], po["branch"], day, [note],
                              gen.noisy(po["number"], rng), po["number"])
            if kind != "credited":
                self._label("quantity_overbilled", "obvious", invoice, 0, quantity,
                            "returned goods not fully credited", po_number=po["number"])


class EmptyInvoices(stress.Stressed):
    def stress(self):
        rng = self.extra
        for number in range(EMPTY_INVOICES):
            chain = rng.choice(self.clean_chains())
            po = chain["po"]
            reference = po["number"] if number % 2 else None
            invoice = self._invoice(po["supplier"], po["branch"], chain["invoice"]["date"],
                                    [], reference, None)
            invoice["total"] = rng.randint(1_000, 500_000)
            self._label("invoice_without_po", "obvious", invoice, "invoice lines", 0,
                        "invoice has no lines")


class GracePeriod(stress.Stressed):
    """Unbilled deliveries on both sides of the 14-day boundary."""

    def stress(self):
        rng = self.extra
        for age in DELIVERY_AGES:
            for _ in range(ORDERS_PER_AGE):
                supplier = rng.choice(self.suppliers)
                received = gen.AS_OF - timedelta(days=age)
                po = {"number": f"PO-{len(self.chains) + 1:06d}", "supplier": supplier,
                      "branch": rng.choice(self.branches)[0],
                      "date": received - timedelta(days=5),
                      "lines": self._lines(supplier[0], 2)}
                receipts = [{"branch": po["branch"], "date": received, "sku": line["sku"],
                             "quantity": line["quantity"], "true_po": po["number"],
                             "po_reference": gen.noisy(po["number"], rng)}
                            for line in po["lines"]]
                self.movements.extend(receipts)
                self.chains.append({"po": po, "receipts": receipts, "invoice": None,
                                    "payment": None, "used": True})
                if age > GRACE_DAYS:
                    self._label("received_not_billed", "obvious", po, "an invoice", "none",
                                f"unbilled for {age} days", po_number=po["number"])


PROFILES = {"returns": Returns, "empty_invoices": EmptyInvoices, "grace_period": GracePeriod}


def build_report():
    lines = ["*** ALL DATA IS SYNTHETIC ***", f"Generated scenarios, seeds {SEEDS}, pooled",
             f"{'dataset':18}{'rules':6}{'planted':>8}{'found':>7}{'false':>7}"
             f"{'precision':>11}{'recall':>8}{'F1':>7}"]
    for name, generator in PROFILES.items():
        for version, engine in ENGINES.items():
            total, _ = totals([evaluate.run_seed(s, generator, engine) for s in SEEDS])
            precision, recall, f1 = evaluate.metrics(total)
            lines.append(f"{name:18}{version:6}{total['planted']:>8}{total['correct']:>7}"
                         f"{total['reported'] - total['correct']:>7}"
                         f"{precision:>11.1%}{recall:>8.1%}{f1:>7.1%}")
    return "\n".join(lines) + "\n"


def main(arguments):
    if arguments == ["freeze"] and FROZEN.exists():
        raise SystemExit(f"{FROZEN} already exists. Frozen results are never overwritten.")
    text = build_report()
    print(text)
    if arguments == ["freeze"]:
        FROZEN.parent.mkdir(parents=True, exist_ok=True)
        FROZEN.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
