"""Generate SYNTHETIC retail data with 200 labeled anomalies.

Every company, product and payment produced here is invented.
"""
import csv
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

SEED = 42
ORDER_COUNT = 3000
FIRST_ORDER = date(2026, 1, 5)
LAST_ORDER = date(2026, 10, 31)
AS_OF = date(2026, 11, 30)          # invoices due after this may be unpaid

# Differences up to these limits are harmless; anything above is an anomaly.
PRICE_TOLERANCE = 0.01              # fraction of the ordered unit price
PAYMENT_TOLERANCE_CENTS = 100

TIERS = {"obvious": 8, "subtle": 7, "hidden": 5}    # cases per anomaly type

# Share of CORRECT records that are still messy, so that a messy link
# on its own never proves an anomaly.
REFERENCE_TYPO_RATE = 0.10
REFERENCE_BLANK_RATE = 0.04

HERE = Path(__file__).parent


def reformat(code, rng):
    """Same characters, different formatting: S007-00123 -> S007 123."""
    head, tail = code.split("-")
    return rng.choice([f"{head}{tail}", f"{head} {tail}", code.lower(),
                       f"{head}-{int(tail)}"])


def swap_digits(code, rng):
    head, tail = code.split("-")
    spots = [i for i in range(len(tail) - 1) if tail[i] != tail[i + 1]]
    i = rng.choice(spots)
    return f"{head}-{tail[:i]}{tail[i + 1]}{tail[i]}{tail[i + 2:]}"


def typo(code, rng):
    return rng.choice([reformat, swap_digits])(code, rng)


def noisy(code, rng):
    roll = rng.random()
    if roll < REFERENCE_BLANK_RATE:
        return None
    if roll < REFERENCE_BLANK_RATE + REFERENCE_TYPO_RATE:
        return typo(code, rng)
    return code


def degraded(code, rng):
    """A reference that is guaranteed not to match exactly (hidden tier)."""
    return None if rng.random() < 0.5 else typo(code, rng)


def line_total(lines):
    return sum(line["quantity"] * line["price"] for line in lines)


class Generator:
    def __init__(self, seed=SEED):
        self.rng = random.Random(seed)
        self.movements, self.invoices, self.payments = [], [], []
        self.chains, self.anomalies = [], []
        self.invoice_sequence = {}
        self._build_master_data()

    # Master data --------------------------------------------------------

    def _build_master_data(self):
        rng = self.rng
        self.branches = [(f"BR{i:02d}", f"Branch {i}") for i in range(1, 6)]
        firsts = ["Amber", "Cedar", "Coral", "Indigo", "Maple", "Onyx", "River", "Saffron"]
        seconds = ["Foods", "Goods", "Home", "Textile", "Trading"]
        names = [f"{a} {b} Supplies" for a in firsts for b in seconds]
        self.suppliers = [(f"S{i:03d}", name, rng.choice([30, 45, 60]))
                          for i, name in enumerate(names, 1)]
        self.products = [(f"SKU{i:04d}", f"Product {i}") for i in range(1, 301)]
        self.price = {sku: rng.randint(500, 20000) for sku, _ in self.products}
        self.catalog = {code: rng.sample([p[0] for p in self.products], 20)
                        for code, _, _ in self.suppliers}

    # Record builders ----------------------------------------------------

    def _lines(self, supplier_code, count):
        skus = self.rng.sample(self.catalog[supplier_code], count)
        return [{"line_number": n, "sku": sku, "quantity": self.rng.randint(10, 200),
                 "price": self.price[sku]} for n, sku in enumerate(skus, 1)]

    def _invoice(self, supplier, branch, day, lines, po_reference, po_number):
        code = supplier[0]
        self.invoice_sequence[code] = self.invoice_sequence.get(code, 0) + 1
        invoice = {
            "number": f"{code}-{self.invoice_sequence[code]:05d}",
            "supplier": supplier, "branch": branch, "date": day,
            "due": day + timedelta(days=supplier[2]), "po_reference": po_reference,
            "lines": lines, "total": line_total(lines), "true_po": po_number,
        }
        self.invoices.append(invoice)
        return invoice

    def _payee(self, supplier):
        name = supplier[1]
        if self.rng.random() < 0.15:
            return self.rng.choice([name.upper(), name.replace(" Supplies", "")])
        return name

    def _payment(self, day, payee, amount, reference, invoice=None):
        payment = {"date": day, "payee": payee, "amount": amount,
                   "reference": reference, "invoice": invoice}
        self.payments.append(payment)
        return payment

    def _pay_if_due(self, invoice):
        day = invoice["due"] - timedelta(days=self.rng.randint(0, 7))
        if day > AS_OF:
            return None
        amount = invoice["total"]
        if self.rng.random() < 0.08:    # harmless bank fee or rounding
            amount += self.rng.choice([-1, 1]) * self.rng.randint(1, PAYMENT_TOLERANCE_CENTS)
        reference = noisy(invoice["number"], self.rng)
        return self._payment(day, self._payee(invoice["supplier"]), amount, reference, invoice)

    def build_clean_data(self):
        rng = self.rng
        span = (LAST_ORDER - FIRST_ORDER).days
        order_days = sorted(FIRST_ORDER + timedelta(days=rng.randint(0, span))
                            for _ in range(ORDER_COUNT))
        for index, order_day in enumerate(order_days, 1):
            supplier = rng.choice(self.suppliers)
            branch = rng.choice(self.branches)[0]
            po = {"number": f"PO-{index:06d}", "supplier": supplier, "branch": branch,
                  "date": order_day, "lines": self._lines(supplier[0], rng.randint(1, 4))}

            receipts, last_day = [], order_day
            for line in po["lines"]:
                parts = [line["quantity"]]
                if rng.random() < 0.2:      # split delivery
                    first = rng.randint(1, line["quantity"] - 1)
                    parts = [first, line["quantity"] - first]
                day = order_day + timedelta(days=rng.randint(3, 10))
                for quantity in parts:
                    receipts.append({"branch": branch, "date": day, "sku": line["sku"],
                                     "quantity": quantity, "true_po": po["number"],
                                     "po_reference": noisy(po["number"], rng)})
                    last_day = max(last_day, day)
                    day += timedelta(days=rng.randint(1, 4))
            self.movements.extend(receipts)

            billed = [dict(line) for line in po["lines"]]
            for line in billed:
                if rng.random() < 0.10:     # harmless price variance
                    line["price"] = round(line["price"] * (1 + rng.uniform(-0.008, 0.008)))
            invoice = self._invoice(supplier, branch, last_day + timedelta(days=rng.randint(0, 7)),
                                    billed, noisy(po["number"], rng), po["number"])
            self.chains.append({"po": po, "receipts": receipts, "invoice": invoice,
                                "payment": self._pay_if_due(invoice), "used": False})

    # Anomaly injection --------------------------------------------------

    def _take_chain(self, needs_payment=False, needs_lines=1):
        """Pick an untouched order, so no record carries two anomalies."""
        chain = self.rng.choice([
            c for c in self.chains
            if not c["used"] and len(c["po"]["lines"]) >= needs_lines
            and (c["payment"] or not needs_payment)])
        chain["used"] = True
        return chain

    def _exact_references(self, chain):
        number = chain["po"]["number"]
        chain["invoice"]["po_reference"] = number
        for receipt in chain["receipts"]:
            receipt["po_reference"] = number
        if chain["payment"]:
            chain["payment"]["reference"] = chain["invoice"]["number"]

    def _prepare(self, tier, hide, **needs):
        chain = self._take_chain(**needs)
        self._exact_references(chain)
        if tier == "hidden":
            if hide == "invoice":
                chain["invoice"]["po_reference"] = degraded(chain["po"]["number"], self.rng)
            elif hide == "payment":
                chain["payment"]["reference"] = degraded(chain["invoice"]["number"], self.rng)
            else:
                for receipt in chain["receipts"]:
                    receipt["po_reference"] = degraded(chain["po"]["number"], self.rng)
        return chain

    def _set_total(self, chain):
        """Keep total and payment consistent so only one thing is wrong."""
        invoice, payment = chain["invoice"], chain["payment"]
        difference = line_total(invoice["lines"]) - invoice["total"]
        invoice["total"] += difference
        if payment:
            payment["amount"] += difference

    def _label(self, kind, tier, record, expected, actual, note,
               related=None, po_number=None):
        self.anomalies.append({
            "type": kind, "difficulty": tier, "record": record, "related": related,
            "po_number": po_number, "expected": expected, "actual": actual, "note": note})

    def price_overcharge(self, tier):
        chain = self._prepare(tier, "invoice")
        line = self.rng.choice(chain["invoice"]["lines"])
        ordered = chain["po"]["lines"][line["line_number"] - 1]["price"]
        low, high = {"obvious": (0.10, 0.40), "subtle": (0.012, 0.03),
                     "hidden": (0.03, 0.15)}[tier]
        line["price"] = round(ordered * (1 + self.rng.uniform(low, high)))
        self._set_total(chain)
        self._label("price_overcharge", tier, chain["invoice"], ordered, line["price"],
                    f"unit price of {line['sku']} above order", po_number=chain["po"]["number"])

    def quantity_overbilled(self, tier):
        chain = self._prepare(tier, "invoice")
        line = self.rng.choice(chain["po"]["lines"])
        ordered = line["quantity"]
        short = {"obvious": self.rng.randint(ordered * 3 // 10, ordered * 7 // 10),
                 "subtle": 1, "hidden": self.rng.randint(2, 5)}[tier]
        remaining = short
        for receipt in reversed([r for r in chain["receipts"] if r["sku"] == line["sku"]]):
            cut = min(remaining, receipt["quantity"])
            receipt["quantity"] -= cut
            remaining -= cut
            if receipt["quantity"] == 0:
                chain["receipts"].remove(receipt)
                self.movements.remove(receipt)
        self._label("quantity_overbilled", tier, chain["invoice"], ordered - short, ordered,
                    f"billed more {line['sku']} than received", po_number=chain["po"]["number"])

    def billed_not_received(self, tier):
        chain = self._prepare(tier, "invoice", needs_lines=1 if tier == "obvious" else 2)
        lines = chain["po"]["lines"]
        missing = lines if tier == "obvious" else [self.rng.choice(lines)]
        skus = [line["sku"] for line in missing]
        for receipt in [r for r in chain["receipts"] if r["sku"] in skus]:
            chain["receipts"].remove(receipt)
            self.movements.remove(receipt)
        self._label("billed_not_received", tier, chain["invoice"],
                    sum(line["quantity"] for line in missing), 0,
                    f"no receipt for {' '.join(skus)}", po_number=chain["po"]["number"])

    def received_not_billed(self, tier):
        chain = self._prepare(tier, "receipts", needs_lines=2 if tier == "subtle" else 1)
        invoice, payment = chain["invoice"], chain["payment"]
        if tier == "subtle":
            dropped = invoice["lines"].pop(self.rng.randrange(len(invoice["lines"])))
            self._set_total(chain)
            missing = [dropped]
        else:
            missing = invoice["lines"]
            self.invoices.remove(invoice)
            if payment:
                self.payments.remove(payment)
        self._label("received_not_billed", tier, chain["po"],
                    sum(line["quantity"] for line in missing), 0,
                    f"received but not billed: {' '.join(l['sku'] for l in missing)}",
                    po_number=chain["po"]["number"])

    def invoice_without_po(self, tier):
        rng = self.rng
        supplier = rng.choice(self.suppliers)
        if tier == "obvious":
            reference = f"PO-9{rng.randrange(100000):05d}"
        elif tier == "subtle":      # a real order, but another supplier's
            reference = rng.choice([c["po"]["number"] for c in self.chains
                                    if c["po"]["supplier"] != supplier])
        else:
            reference = None
        day = FIRST_ORDER + timedelta(days=rng.randint(10, (LAST_ORDER - FIRST_ORDER).days))
        invoice = self._invoice(supplier, rng.choice(self.branches)[0], day,
                                self._lines(supplier[0], rng.randint(1, 3)), reference, None)
        self._pay_if_due(invoice)
        self._label("invoice_without_po", tier, invoice, "a matching order", reference or "",
                    "no order supports this invoice")

    def duplicate_invoice(self, tier):
        chain = self._take_chain()
        self._exact_references(chain)
        original = chain["invoice"]
        copy = dict(original, lines=[dict(line) for line in original["lines"]])
        if tier != "obvious":
            change = reformat if tier == "subtle" else swap_digits
            copy["number"] = change(original["number"], self.rng)
            copy["date"] += timedelta(days=self.rng.randint(1, 9))
            copy["due"] += copy["date"] - original["date"]
        if tier == "hidden":
            copy["po_reference"] = None
        self.invoices.append(copy)
        self._label("duplicate_invoice", tier, copy, original["number"], copy["number"],
                    "same goods invoiced twice", related=original,
                    po_number=chain["po"]["number"])

    def invoice_total_error(self, tier):
        chain = self._prepare(tier, "invoice")
        invoice = chain["invoice"]
        correct = invoice["total"]
        if tier == "subtle":
            extra = self.rng.randint(1, 99)
        else:
            extra = round(correct * self.rng.uniform(0.10, 0.30))
        invoice["total"] += extra
        if chain["payment"]:        # the printed total is what gets paid
            chain["payment"]["amount"] = invoice["total"]
        self._label("invoice_total_error", tier, invoice, correct, invoice["total"],
                    "printed total differs from the lines", po_number=chain["po"]["number"])

    def duplicate_payment(self, tier):
        chain = self._prepare(tier, "payment", needs_payment=True)
        original = chain["payment"]
        gap = self.rng.randint(1, 3) if tier == "obvious" else self.rng.randint(10, 30)
        reference = original["reference"]
        if tier == "subtle":
            reference = reformat(chain["invoice"]["number"], self.rng)
        elif tier == "hidden":
            reference = None
        copy = self._payment(min(original["date"] + timedelta(days=gap), AS_OF),
                             original["payee"], original["amount"], reference,
                             chain["invoice"])
        self._label("duplicate_payment", tier, copy, 0, copy["amount"],
                    "invoice paid twice", related=original, po_number=chain["po"]["number"])

    def payment_amount_mismatch(self, tier):
        chain = self._prepare(tier, "payment", needs_payment=True)
        payment, total = chain["payment"], chain["invoice"]["total"]
        if tier == "obvious":
            gap = round(total * self.rng.uniform(0.10, 0.50))
        elif tier == "subtle":
            gap = self.rng.randint(PAYMENT_TOLERANCE_CENTS + 1, 500)
        else:
            gap = self.rng.randint(501, 5000)
        payment["amount"] = total + self.rng.choice([-1, 1]) * gap
        self._label("payment_amount_mismatch", tier, payment, total, payment["amount"],
                    "payment differs from invoice total", related=chain["invoice"],
                    po_number=chain["po"]["number"])

    def payment_without_invoice(self, tier):
        rng = self.rng
        supplier = rng.choice(self.suppliers)
        # Keep the amount away from real invoices so it cannot pass as one.
        totals = [i["total"] for i in self.invoices if i["supplier"] == supplier]
        amount = rng.randint(10_000, 2_000_000)
        while any(abs(amount - t) <= PAYMENT_TOLERANCE_CENTS for t in totals):
            amount = rng.randint(10_000, 2_000_000)
        payee, reference = supplier[1], None
        if tier == "obvious":
            payee = rng.choice(["Northgate Consulting", "Bluepeak Services"])
            reference = "SERVICE FEE"
        elif tier == "subtle":      # looks like the supplier's next numbers
            reference = f"{supplier[0]}-{self.invoice_sequence[supplier[0]] + rng.randint(20, 90):05d}"
        day = FIRST_ORDER + timedelta(days=rng.randint(40, (AS_OF - FIRST_ORDER).days))
        payment = self._payment(day, payee, amount, reference)
        self._label("payment_without_invoice", tier, payment, 0, amount,
                    "no invoice supports this payment")

    def inject_anomalies(self):
        # Types that add invoices come first, so later checks can see them.
        kinds = [self.price_overcharge, self.quantity_overbilled, self.billed_not_received,
                 self.received_not_billed, self.invoice_without_po, self.duplicate_invoice,
                 self.invoice_total_error, self.duplicate_payment,
                 self.payment_amount_mismatch, self.payment_without_invoice]
        for inject in kinds:
            for tier, count in TIERS.items():
                for _ in range(count):
                    inject(tier)

    def assign_ids(self):
        """Number rows by date, so an ID never reveals an injected record."""
        for rows, key in ((self.movements, "movement_id"), (self.invoices, "invoice_id"),
                          (self.payments, "payment_id")):
            rows.sort(key=lambda row: row["date"])
            for number, row in enumerate(rows, 1):
                row[key] = number

    def run(self):
        self.build_clean_data()
        self.inject_anomalies()
        self.assign_ids()
        return self


def locate(record):
    if record is None:
        return "", ""
    if "invoice_id" in record:
        return "ap_invoices", record["invoice_id"]
    if "payment_id" in record:
        return "bank_payments", record["payment_id"]
    return "proc_purchase_orders", record["number"]


def write_database(data, path):
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))

    def insert(table, rows):
        rows = list(rows)
        marks = ",".join("?" * len(rows[0]))
        connection.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)

    orders = [chain["po"] for chain in data.chains]
    insert("branches", data.branches)
    insert("suppliers", data.suppliers)
    insert("products", data.products)
    insert("proc_purchase_orders",
           ((p["number"], p["supplier"][0], p["branch"], p["date"].isoformat()) for p in orders))
    insert("proc_po_lines",
           ((p["number"], l["line_number"], l["sku"], l["quantity"], l["price"])
            for p in orders for l in p["lines"]))
    insert("wh_movements",
           ((m["movement_id"], m["branch"], m["date"].isoformat(), m.get("type", "receipt"), m["sku"],
             m["quantity"], m["po_reference"]) for m in data.movements))
    insert("ap_invoices",
           ((i["invoice_id"], i["number"], i["supplier"][0], i["branch"], i["date"].isoformat(),
             i["due"].isoformat(), i["po_reference"], i["total"]) for i in data.invoices))
    insert("ap_invoice_lines",
           ((i["invoice_id"], l["line_number"], l["sku"], l["quantity"], l["price"])
            for i in data.invoices for l in i["lines"]))
    insert("bank_payments",
           ((p["payment_id"], p["date"].isoformat(), p["payee"], p["amount"], p["reference"])
            for p in data.payments))
    connection.commit()
    connection.close()


def write_ground_truth(data, path):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["anomaly_id", "anomaly_type", "difficulty", "table_name", "record_id",
                         "related_record_id", "po_number", "expected", "actual",
                         "description", "data_origin"])
        for number, a in enumerate(data.anomalies, 1):
            table, record_id = locate(a["record"])
            writer.writerow([f"A{number:03d}", a["type"], a["difficulty"], table, record_id,
                             locate(a["related"])[1], a["po_number"] or "", a["expected"],
                             a["actual"], a["note"], "SYNTHETIC"])


def main(output=HERE / "data"):
    output.mkdir(exist_ok=True)
    data = Generator().run()
    write_database(data, output / "recon.db")
    write_ground_truth(data, output / "ground_truth.csv")
    print("*** ALL DATA IS SYNTHETIC ***")
    print(f"orders {len(data.chains)} | movements {len(data.movements)} | "
          f"invoices {len(data.invoices)} | payments {len(data.payments)}")
    print(f"anomalies {len(data.anomalies)} -> {output / 'ground_truth.csv'}")


if __name__ == "__main__":
    main()
