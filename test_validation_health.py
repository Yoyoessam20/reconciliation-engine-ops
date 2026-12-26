"""Input validation, structured logs and the health check (SYNTHETIC data)."""
import contextlib
import hashlib
import io
import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import generate_data as gen
import generated_scenarios
import health
import oplog
import ops
import opsdb
import runs
import validation
from test_ops import OpsTestCase


class ValidationTest(OpsTestCase):
    def rejected(self, sql, rules="v1"):
        """Run on a changed input; return {(table, record_id): reason}."""
        self.change_input(sql)
        run_id = runs.execute(self.ops, self.input, rules)
        return {(t, r): why for t, r, why in self.rows(
            "SELECT table_name, record_id, reason FROM rejected_records WHERE run_id = ?", run_id)}

    def findings(self):
        return {(t, r) for t, r in self.rows(
            "SELECT anomaly_type, record_id FROM run_findings ORDER BY rowid")}

    def test_valid_input_rejects_nothing(self):
        self.assertEqual(self.rejected(""), {})
        self.assertEqual(self.rows("SELECT rejected_count FROM runs"), [(0,)])

    def test_bad_dates(self):
        for value in ("'2026-02-30'", "'01/03/2026'", "''", "'soon'"):
            with self.subTest(value):
                found = self.rejected(
                    f"UPDATE bank_payments SET payment_date = {value} WHERE payment_id = 2;")
                self.assertEqual(list(found), [("bank_payments", "2")])
                self.assertIn("payment_date", found["bank_payments", "2"])

    def test_real_leap_day_is_accepted(self):
        self.assertEqual(self.rejected(
            "UPDATE bank_payments SET payment_date = '2028-02-29' WHERE payment_id = 2;"), {})

    def test_amount_boundary(self):
        change = "UPDATE bank_payments SET amount_cents = {} WHERE payment_id = 2;"
        self.assertEqual(self.rejected(change.format(1)), {})
        for value in (0, -1):
            with self.subTest(value):
                self.assertEqual(list(self.rejected(change.format(value))),
                                 [("bank_payments", "2")])

    def test_bad_movement_is_left_out_of_matching(self):
        found = self.rejected("UPDATE wh_movements SET quantity = 0;")
        self.assertEqual({t for t, _ in found}, {"wh_movements"})
        self.assertIn(("billed_not_received", "1"), self.findings())

    def test_one_bad_line_rejects_the_whole_document(self):
        found = self.rejected("""
            INSERT INTO ap_invoice_lines VALUES (1, 2, 'EXTRA', 0, 100);""")
        self.assertIn(("ap_invoices", "1"), found)
        self.assertIn("line 2: quantity", found["ap_invoices", "1"])
        self.assertIn("was rejected", found["ap_invoice_lines", "1/1"])
        self.assertIn("quantity", found["ap_invoice_lines", "1/2"])

    def test_line_without_a_document(self):
        found = self.rejected("INSERT INTO ap_invoice_lines VALUES (99, 1, 'X', 1, 100);")
        self.assertEqual(found, {("ap_invoice_lines", "99/1"):
                                 "no matching record in ap_invoices"})

    def test_things_that_may_be_real_problems_are_kept(self):
        self.assertEqual(self.rejected("""
            UPDATE ap_invoices SET total_cents = 1;
            UPDATE ap_invoice_lines SET quantity = -10;
            UPDATE bank_payments SET payee_name = '';""", "v2"), {})

    def test_text_amount_in_a_loosely_typed_input(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE proc_purchase_orders (po_number, order_date);
            CREATE TABLE proc_po_lines (po_number, line_number, quantity, unit_price_cents);
            CREATE TABLE ap_invoices (invoice_id, invoice_date, due_date, total_cents);
            CREATE TABLE ap_invoice_lines (invoice_id, line_number, quantity, unit_price_cents);
            CREATE TABLE wh_movements (movement_id, movement_date, quantity);
            CREATE TABLE bank_payments (payment_id, payment_date, amount_cents);
            INSERT INTO bank_payments VALUES (1, '2026-01-01', '12.50'), (2, '2026-01-01', 12.5),
                                             (3, '2026-01-01', NULL), (4, NULL, 5);""")
        self.assertEqual([r["record_id"] for r in validation.validate(db)], ["1", "2", "3", "4"])

    def test_input_file_is_not_changed_and_hash_covers_rejected_rows(self):
        self.change_input("UPDATE bank_payments SET amount_cents = 0 WHERE payment_id = 2;")
        before = hashlib.sha256(self.input.read_bytes()).hexdigest()
        first = runs.execute(self.ops, self.input)
        self.assertEqual(hashlib.sha256(self.input.read_bytes()).hexdigest(), before)
        self.change_input("UPDATE bank_payments SET amount_cents = -5 WHERE payment_id = 2;")
        second = runs.execute(self.ops, self.input)
        hashes = dict(self.rows("SELECT run_id, input_hash FROM runs"))
        self.assertNotEqual(hashes[first], hashes[second])

    def test_rejections_survive_a_later_failure(self):
        self.change_input("UPDATE bank_payments SET amount_cents = 0 WHERE payment_id = 2;")
        with mock.patch.object(runs.reconcile.Reconciler, "run", side_effect=RuntimeError("x")):
            with self.assertRaises(RuntimeError):
                runs.execute(self.ops, self.input)
        self.assertEqual(self.rows("SELECT status, rejected_count FROM runs"), [("FAILED", 1)])
        self.assertEqual(self.rows("SELECT count(*) FROM rejected_records"), [(1,)])

    def test_generated_data_has_nothing_to_reject(self):
        for generator in (gen.Generator, generated_scenarios.Returns,
                          generated_scenarios.EmptyInvoices):
            with self.subTest(generator.__name__):
                data = generator(9002).run()
                gen.write_database(data, self.folder / "generated.db")
                with contextlib.closing(sqlite3.connect(self.folder / "generated.db")) as db:
                    self.assertEqual(validation.validate(db), [])


class LogTest(OpsTestCase):
    def events(self):
        text = oplog.path_for(self.folder / "ops.db").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def test_successful_run(self):
        run_id = runs.execute(self.ops, self.input)
        started, succeeded = self.events()
        self.assertEqual((started["event"], succeeded["event"]), ("run_started", "run_succeeded"))
        self.assertEqual((succeeded["run_id"], succeeded["findings"]), (run_id, 3))

    def test_rejections_and_failure_are_logged_without_source_rows(self):
        self.change_input("UPDATE bank_payments SET amount_cents = 0 WHERE payment_id = 2;")
        with mock.patch.object(runs.reconcile.Reconciler, "run", side_effect=RuntimeError("x")):
            with self.assertRaises(RuntimeError):
                runs.execute(self.ops, self.input)
        events = self.events()
        self.assertEqual([(e["event"], e["level"]) for e in events],
                         [("run_started", "INFO"), ("records_rejected", "WARNING"),
                          ("run_failed", "ERROR")])
        self.assertNotIn("Unknown Co", json.dumps(events))

    def test_unwritable_log_does_not_fail_the_run(self):
        oplog.path_for(self.folder / "ops.db").mkdir()      # a folder where the file should be
        with contextlib.redirect_stderr(io.StringIO()) as warnings:
            runs.execute(self.ops, self.input)
        self.assertIn("could not write the log", warnings.getvalue())
        self.assertEqual(self.rows("SELECT status FROM runs"), [("SUCCESS",)])

    def test_failed_command_is_logged(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            ops.main(["--ops", str(self.folder / "ops.db"), "show", "CASE-999999"])
        self.assertEqual(self.events()[-1]["event"], "command_failed")


class HealthTest(OpsTestCase):
    def check(self, **kwargs):
        level, lines = health.check(self.folder / "ops.db", **kwargs)
        return level, "\n".join(lines)

    def fail_a_run(self):
        with self.assertRaises(sqlite3.OperationalError):
            runs.execute(self.ops, self.folder / "missing.db")

    def test_no_database_is_reported_and_not_created(self):
        level, _ = health.check(self.folder / "nothing.db")
        self.assertEqual(level, "FAIL")
        self.assertFalse((self.folder / "nothing.db").exists())

    def test_no_runs(self):
        self.assertEqual(self.check()[0], "FAIL")

    def test_healthy_and_read_only(self):
        run_id = runs.execute(self.ops, self.input)
        before = (self.folder / "ops.db").read_bytes()
        level, text = self.check()
        self.assertEqual(level, "OK")
        self.assertIn(run_id, text)
        self.assertEqual((self.folder / "ops.db").read_bytes(), before)

    def test_latest_failure_then_recovery(self):
        runs.execute(self.ops, self.input)
        self.fail_a_run()
        level, text = self.check()
        self.assertEqual(level, "FAIL")
        self.assertIn("OperationalError", text)
        self.assertIn("1 success, 1 failed", text)
        runs.execute(self.ops, self.input)
        self.assertEqual(self.check()[0], "OK")

    def test_rejected_records_warn(self):
        self.change_input("UPDATE bank_payments SET amount_cents = 0 WHERE payment_id = 2;")
        runs.execute(self.ops, self.input)
        level, text = self.check()
        self.assertEqual(level, "WARNING")
        self.assertIn("1 x bank_payments", text)

    def test_stale_running_run_boundary(self):
        runs.execute(self.ops, self.input)
        started = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.ops.execute("INSERT INTO runs (run_id, started_at, status, rules_version, "
                         "input_path) VALUES ('stuck', ?, 'RUNNING', 'v1', 'x')",
                         (started.isoformat(timespec="microseconds"),))
        limit = timedelta(minutes=health.STALE_MINUTES)
        self.assertEqual(self.check(now=started + limit)[0], "OK")
        self.assertEqual(self.check(now=started + limit + timedelta(seconds=1))[0], "WARNING")

    def test_not_a_database(self):
        (self.folder / "junk.db").write_text("not a database " * 100)
        self.assertEqual(health.check(self.folder / "junk.db")[0], "FAIL")

    def test_newer_schema_fails(self):
        runs.execute(self.ops, self.input)
        opsdb.migrate(self.ops, opsdb.MIGRATIONS + [(2, "extra", "CREATE TABLE extra (x);")])
        self.assertEqual(self.check()[0], "FAIL")


if __name__ == "__main__":
    unittest.main()
