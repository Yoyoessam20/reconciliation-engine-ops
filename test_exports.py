"""cases.csv, integer money and the Power BI files (SYNTHETIC data)."""
import contextlib
import csv
import hashlib
import io
import shutil
import sqlite3
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

import amounts
import case_export
import cases
import export_powerbi
import generate_data as gen
import ops
import opsdb
import reconcile
import runs
from test_ops import OpsTestCase

HERE = Path(__file__).parent


def read(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


class MoneyTest(OpsTestCase):
    """Each case starts from one clean order of 10 units at 1000 cents."""

    def amounts_for(self, change, rules="v1"):
        self.write_input(change)
        run_id = runs.execute(self.ops, self.input, rules)
        return sorted(self.rows("SELECT anomaly_type, amount_cents, amount_category, branch_code "
                                "FROM run_findings WHERE run_id = ?", run_id))

    def test_categories(self):
        price = """UPDATE ap_invoice_lines SET unit_price_cents = 1100;
                   UPDATE ap_invoices SET total_cents = 11000;
                   UPDATE bank_payments SET amount_cents = 11000;"""
        for change, expected in [
            (price, [("price_overcharge", 1000, "at_risk", "BR01")]),
            ("UPDATE wh_movements SET quantity = 9;",
             [("quantity_overbilled", 1000, "at_risk", "BR01")]),
            ("DELETE FROM wh_movements;",
             [("billed_not_received", 10000, "at_risk", "BR01")]),
            ("DELETE FROM ap_invoice_lines; DELETE FROM ap_invoices; DELETE FROM bank_payments;",
             [("received_not_billed", 10000, "owed", "BR01")]),
            ("UPDATE bank_payments SET amount_cents = 12000;",
             [("payment_amount_mismatch", 2000, "overpaid", "BR01")]),
            ("UPDATE bank_payments SET amount_cents = 7000;",
             [("payment_amount_mismatch", 3000, "underpaid", "BR01")]),
            ("INSERT INTO bank_payments VALUES (2, '2026-02-03', 'Amber Foods Supplies', "
             "10000, 'S001-00001');", [("duplicate_payment", 10000, "overpaid", "BR01")]),
            ("INSERT INTO bank_payments VALUES (2, '2026-03-01', 'Unknown Co', 500, 'FEE');",
             [("payment_without_invoice", 500, "unverified", "UNASSIGNED")]),
        ]:
            with self.subTest(expected[0][0]):
                self.assertEqual(self.amounts_for(change), expected)

    def test_instalment_total_counts_every_part(self):
        change = """UPDATE bank_payments SET amount_cents = 3000;
                    INSERT INTO bank_payments VALUES
                        (2, '2026-02-03', 'Amber Foods Supplies', 4000, 'S001-00001');"""
        self.assertEqual(self.amounts_for(change, "v2"),
                         [("payment_amount_mismatch", 3000, "underpaid", "BR01")])

    def test_repeated_product_on_an_order_is_not_counted_twice(self):
        change = """INSERT INTO proc_po_lines VALUES ('PO-000001', 2, 'SKU1', 10, 1000);
                    DELETE FROM ap_invoice_lines; DELETE FROM ap_invoices;
                    DELETE FROM bank_payments;"""
        self.assertEqual(self.amounts_for(change),
                         [("received_not_billed", 10000, "owed", "BR01")])

    def test_dollars_is_exact(self):
        for cents, text in [(0, "0.00"), (5, "0.05"), (100, "1.00"), (-7, "-0.07"),
                            (10**17 + 1, "1000000000000000.01")]:
            self.assertEqual(amounts.dollars(cents), text)

    def test_every_stored_amount_is_an_integer(self):
        runs.execute(self.ops, self.input)
        self.assertEqual(self.rows("SELECT DISTINCT typeof(amount_cents) FROM run_findings"),
                         [("integer",)])


class CaseExportTest(OpsTestCase):
    def export(self):
        path = self.folder / "cases.csv"
        case_export.export(self.ops, path)
        return read(path)

    def test_matches_the_database(self):
        run_id = runs.execute(self.ops, self.input)
        rows = self.export()
        self.assertEqual(list(rows[0]), case_export.COLUMNS)
        stored = self.rows("""SELECT f.case_id, f.anomaly_type, f.branch_code, f.amount_cents,
                              f.amount_category, c.status FROM run_findings f
                              JOIN cases c USING (case_id) WHERE run_id = ? ORDER BY 1""", run_id)
        self.assertEqual([(r["case_id"], r["finding_type"], r["branch"], int(r["amount_cents"]),
                           r["amount_category"], r["status"]) for r in rows], stored)
        self.assertEqual({r["in_latest_run"] for r in rows}, {"1"})

    def test_status_note_and_last_update(self):
        runs.execute(self.ops, self.input)
        before = self.export()[0]["last_update"]
        cases.set_status(self.ops, "CASE-000001", "INVESTIGATING", "a")
        row = self.export()[0]
        self.assertEqual(row["status"], "INVESTIGATING")
        self.assertGreater(row["last_update"], before)

    def test_case_missing_from_latest_run_keeps_its_last_values(self):
        first = runs.execute(self.ops, self.input)
        before = self.export()
        self.change_input("UPDATE wh_movements SET quantity = 10;")
        runs.execute(self.ops, self.input)
        rows = self.export()
        self.assertEqual(len(rows), 3)
        gone = [r for r in rows if r["in_latest_run"] == "0"]
        self.assertEqual([(r["finding_type"], r["last_seen_run"]) for r in gone],
                         [("quantity_overbilled", first)])
        old = next(r for r in before if r["case_id"] == gone[0]["case_id"])
        self.assertEqual(gone[0]["amount_cents"], old["amount_cents"])

    def test_export_only_reads(self):
        runs.execute(self.ops, self.input)
        before = (self.folder / "ops.db").read_bytes()
        self.export()
        self.assertEqual((self.folder / "ops.db").read_bytes(), before)

    def test_empty_database_gives_a_header(self):
        self.assertEqual(self.export(), [])
        text = (self.folder / "cases.csv").read_text(encoding="utf-8")
        self.assertEqual(text.strip(), ",".join(case_export.COLUMNS))

    def test_command_line(self):
        runs.execute(self.ops, self.input)
        target = self.folder / "out" / "cases.csv"
        with contextlib.redirect_stdout(io.StringIO()):
            ops.main(["--ops", str(self.folder / "ops.db"), "export", "--output", str(target)])
        self.assertEqual(len(read(target)), 3)


class HistoryPreservationTest(OpsTestCase):
    def test_upgrading_keeps_old_history_and_marks_amounts_unknown(self):
        old = self.folder / "old.db"
        with contextlib.closing(sqlite3.connect(old, isolation_level=None)) as db:
            opsdb.migrate(db, opsdb.MIGRATIONS[:1])
            db.execute("INSERT INTO runs (run_id, started_at, status, rules_version, input_path) "
                       "VALUES ('r1', 't', 'RUNNING', 'v1', 'x')")
            db.execute("INSERT INTO cases VALUES (1, 'CASE-000001', 'f', 'duplicate_payment', "
                       "'OPEN', 't', 'r1')")
            db.execute("INSERT INTO case_events (case_id, occurred_at, actor, event_type) "
                       "VALUES ('CASE-000001', 't', 'system', 'CREATED')")
            db.execute("INSERT INTO run_findings VALUES ('r1', 1, 'CASE-000001', "
                       "'duplicate_payment', 'bank_payments', '2', '1', '', 'd', '{}')")
            db.execute("UPDATE runs SET status = 'SUCCESS'")
        upgraded = opsdb.connect(old)
        self.addCleanup(upgraded.close)
        self.assertEqual(upgraded.execute(
            "SELECT run_id, detail, evidence, amount_cents FROM run_findings").fetchall(),
            [("r1", "d", "{}", None)])
        self.assertEqual(upgraded.execute("SELECT count(*) FROM case_events").fetchone(), (1,))
        case_export.export(upgraded, self.folder / "old.csv")
        row = read(self.folder / "old.csv")[0]
        self.assertEqual((row["amount_cents"], row["amount_category"], row["branch"]),
                         ("", "not_recorded", "not_recorded"))
        with self.assertRaises(sqlite3.IntegrityError):
            upgraded.execute("UPDATE run_findings SET amount_cents = 1")


class PowerBiExportTest(unittest.TestCase):
    # The columns that existed before this phase, and a hash of their values then.
    OLD = {
        "findings_detail": (
            ["finding_id", "branch", "anomaly_type", "tier", "reason_code", "reason",
             "table_name", "record_id", "matched_by", "amount_diff", "data_origin"],
            "83dd24cf6b497ce15386c26f98bedfc8633cbec838243801e6b568107dbc5e9a"),
        "findings_by_branch_type": (
            ["branch", "anomaly_type", "tier", "findings_count", "total_amount_diff"],
            "bd803b129fcf781ea595260b8317b4c8bc5bac886858d91c074e43a7b310499f"),
        "eval_summary": (
            ["seed_group", "precision", "recall", "f1", "false_alarms"],
            "0075b6c0aa1e220285b152f7d79a00d32b6f009ee718ef987e1a5591643d495b"),
    }

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        data = Path(folder.name)
        cls.output = data / "powerbi"
        with contextlib.redirect_stdout(io.StringIO()):
            gen.main(data)
            reconcile.main(data)
            shutil.copy(HERE / "benchmarks" / "v1" / "evaluation.txt", data)
            export_powerbi.main(data, cls.output)
        cls.detail = read(cls.output / "findings_detail.csv")

    def test_old_columns_and_values_are_unchanged(self):
        for name, (columns, expected) in self.OLD.items():
            with self.subTest(name), (self.output / f"{name}.csv").open(
                    newline="", encoding="utf-8") as handle:
                header, *rows = list(csv.reader(handle))
                self.assertEqual(header[:len(columns)], columns)
                old = [header[:len(columns)]] + [row[:len(columns)] for row in rows]
                self.assertEqual(hashlib.sha256(repr(old).encode()).hexdigest(), expected)

    def test_decimal_and_cent_columns_agree(self):
        for row in self.detail:
            self.assertEqual(row["amount_diff"], amounts.dollars(int(row["amount_diff_cents"])))
            self.assertIn(row["amount_category"], amounts.CATEGORIES)

    def test_summaries_add_up_to_the_detail(self):
        def totals(rows, keys, count, cents):
            result = defaultdict(lambda: (0, 0))
            for row in rows:
                group = tuple(row[k] for k in keys)
                n, total = result[group]
                result[group] = n + (int(row[count]) if count else 1), total + int(row[cents])
            return dict(result)

        for name, keys, cents in [
                ("findings_by_branch_type", ["branch", "anomaly_type", "tier"],
                 "total_amount_diff_cents"),
                ("amounts_by_category", ["amount_category", "branch"], "total_amount_cents")]:
            with self.subTest(name):
                self.assertEqual(
                    totals(read(self.output / f"{name}.csv"), keys, "findings_count", cents),
                    totals(self.detail, keys, None, "amount_diff_cents"))

    def test_no_float_in_money_code(self):
        for name in ("amounts.py", "export_powerbi.py", "case_export.py"):
            text = (HERE / name).read_text(encoding="utf-8")
            self.assertNotIn("float(", text, name)
            self.assertNotIn("/ 100:", text, name)


if __name__ == "__main__":
    unittest.main()
