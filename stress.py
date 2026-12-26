"""Harder SYNTHETIC data than the rules were written for.

Each profile alters the generator's output without touching generator or engine.
Changes use their own random stream, so the underlying orders stay the same.
"""
import random
from datetime import timedelta

import generate_data as gen

TYPO_SHARE = 0.25
INSTALMENT_SHARE = 0.10

NEW_TYPO_STYLES = [
    lambda code: f"REF:{code}",
    lambda code: code.replace("0", "O"),
    lambda code: code[:-1],             # last character cut off
    lambda code: f"{code} JAN",
]


class Stressed(gen.Generator):
    def run(self):
        self.build_clean_data()
        self.inject_anomalies()
        self.extra = random.Random(f"stress-{len(self.payments)}")
        self.stress()
        self.assign_ids()
        return self

    def clean_chains(self):
        return [chain for chain in self.chains if not chain["used"]]


class UnfamiliarTypos(Stressed):
    """Typing mistakes the cleaning rules have never seen. Labels do not change."""

    def stress(self):
        for chain in self.clean_chains():
            rows = [(chain["invoice"], "po_reference")]
            rows += [(receipt, "po_reference") for receipt in chain["receipts"]]
            if chain["payment"]:
                rows.append((chain["payment"], "reference"))
            for row, field in rows:
                if row[field] and self.extra.random() < TYPO_SHARE:
                    row[field] = self.extra.choice(NEW_TYPO_STYLES)(row[field])


class Instalments(Stressed):
    """Some correct invoices are paid in two parts. Labels do not change."""

    def stress(self):
        for chain in self.clean_chains():
            payment = chain["payment"]
            if payment and self.extra.random() < INSTALMENT_SHARE:
                second = payment["amount"] // 2
                payment["amount"] -= second
                day = min(payment["date"] + timedelta(days=self.extra.randint(3, 10)), gen.AS_OF)
                self._payment(day, payment["payee"], second, payment["reference"],
                              chain["invoice"])


class CombinedErrors(Stressed):
    """Overcharged orders are also short-delivered, adding a second label each."""

    def stress(self):
        for anomaly in [a for a in self.anomalies if a["type"] == "price_overcharge"]:
            chain = next(c for c in self.chains if c["invoice"] is anomaly["record"])
            receipt = next(r for r in chain["receipts"] if r["quantity"] > 2)
            receipt["quantity"] -= 2
            self._label("quantity_overbilled", anomaly["difficulty"], chain["invoice"],
                        0, 2, "added short delivery", po_number=chain["po"]["number"])


PROFILES = {
    "same_generator": gen.Generator,
    "unfamiliar_typos": UnfamiliarTypos,
    "instalments": Instalments,
    "combined_errors": CombinedErrors,
}
