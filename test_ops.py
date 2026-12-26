"""ops.db: migrations, failed and repeated runs, Case IDs and history (SYNTHETIC data)."""
import contextlib
import hashlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import baseline
import cases
import generate_data as gen
import opsdb
import runs
import test_reconcile

# One overbilled order (short delivery) and two identical unknown payments.
PROBLEMS = """
UPDATE wh_movements SET quantity = 9;
INSERT INTO bank_payments VALUES (2, '2026-03-01', 'Unknown Co', 500, 'FEE');
INSERT INTO bank_payments VALUES (3, '2026-03-01', 'Unknown Co', 500, 'FEE');
"""


class OpsTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.input = self.folder / "recon.db"
        self.write_input(PROBLEMS)
        self.ops = opsdb.connect(self.folder / "ops.db")
        self.addCleanup(self.ops.close)

    def write_input(self, change):
        case = test_reconcile.ReconcileTest()
        case.setUp()
        case.db.executescript(change)
        self.input.unlink(missing_ok=True)
        with contextlib.closing(sqlite3.connect(self.input)) as target:
            case.db.backup(target)
        case.db.close()

    def change_input(self, sql):
        with contextlib.closing(sqlite3.connect(self.input)) as db:
            db.executescript(sql)

    def rows(self, query, *parameters):
        return self.ops.execute(query, parameters).fetchall()

    def case_ids(self, run_id):
        return dict(self.rows("SELECT anomaly_type || ':' || record_id, case_id "
                              "FROM run_findings WHERE run_id = ?", run_id))


class MigrationTest(OpsTestCase):
    TABLES = {"schema_migrations", "runs", "run_findings", "cases", "case_events",
              "rejected_records"}

    def test_creates_every_table_once(self):
        names = {r[0] for r in self.rows("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertTrue(self.TABLES <= names)
        opsdb.migrate(self.ops)
        self.assertEqual(self.rows("SELECT version FROM schema_migrations"), [(1,), (2,)])

    def test_upgrade_keeps_existing_data(self):
        runs.execute(self.ops, self.input)
        before = self.rows("SELECT * FROM run_findings")
        later = opsdb.MIGRATIONS + [(3, "extra", "CREATE TABLE extra (x INTEGER);")]
        opsdb.migrate(self.ops, later)
        opsdb.migrate(self.ops, later)
        self.assertEqual(self.rows("SELECT * FROM run_findings"), before)
        with self.assertRaisesRegex(RuntimeError, "newer than this code"):
            opsdb.migrate(self.ops)

    def test_failed_migration_leaves_nothing_behind(self):
        broken = opsdb.MIGRATIONS + [(3, "bad", "CREATE TABLE half (x INTEGER);\nNOT SQL;\n")]
        with self.assertRaises(sqlite3.OperationalError):
            opsdb.migrate(self.ops, broken)
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE name = 'half'"), [])
        self.assertEqual(self.rows("SELECT version FROM schema_migrations"), [(1,), (2,)])

    def test_edited_migration_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "edited"):
            opsdb.migrate(self.ops, [(1, "initial", opsdb.INITIAL + "-- changed\n")])

    def test_refuses_to_migrate_the_input_database(self):
        before = self.input.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "not an operations database"):
            opsdb.connect(self.input)
        self.assertEqual(self.input.read_bytes(), before)


class FailedRunTest(OpsTestCase):
    def failed(self):
        return self.rows("SELECT status, error_type, error_message, error_traceback, "
                         "finished_at, findings_count FROM runs")[0]

    def test_missing_input_is_recorded_and_not_created(self):
        missing = self.folder / "nothing.db"
        with self.assertRaises(sqlite3.OperationalError):
            runs.execute(self.ops, missing)
        status, kind, message, trace, finished, count = self.failed()
        self.assertEqual((status, kind, count), ("FAILED", "OperationalError", None))
        self.assertTrue(message and "Traceback" in trace and finished)
        self.assertFalse(missing.exists())

    def test_failure_while_saving_rolls_back_findings_and_cases(self):
        original, calls = runs.evidence, []

        def fail_on_second(db, finding):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("disk trouble")
            return original(db, finding)

        with mock.patch.object(runs, "evidence", fail_on_second):
            with self.assertRaisesRegex(RuntimeError, "disk trouble"):
                runs.execute(self.ops, self.input)
        self.assertEqual(self.failed()[:3], ("FAILED", "RuntimeError", "disk trouble"))
        for table in ("run_findings", "cases", "case_events"):
            self.assertEqual(self.rows(f"SELECT count(*) FROM {table}"), [(0,)], table)

    def test_interrupted_run_is_recorded(self):
        with mock.patch.object(runs.reconcile.Reconciler, "run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                runs.execute(self.ops, self.input)
        self.assertEqual(self.failed()[:2], ("FAILED", "KeyboardInterrupt"))


class RunAndCaseTest(OpsTestCase):
    def test_default_rules_are_version_1(self):
        runs.execute(self.ops, self.input)
        self.assertEqual(self.rows("SELECT rules_version, as_of FROM runs"), [("v1", None)])

    def test_repeated_runs_reproduce_and_keep_history(self):
        first = runs.execute(self.ops, self.input)
        first_rows = self.rows("SELECT * FROM run_findings WHERE run_id = ?", first)
        second = runs.execute(self.ops, self.input)
        self.assertNotEqual(first, second)
        hashes = self.rows("SELECT input_hash, rules_hash, results_hash FROM runs")
        self.assertEqual(hashes[0], hashes[1])
        self.assertEqual(self.case_ids(first), self.case_ids(second))
        self.assertEqual(self.rows("SELECT * FROM run_findings WHERE run_id = ?", first),
                         first_rows)
        self.assertEqual(self.rows("SELECT count(*) FROM cases"), [(3,)])
        self.assertEqual(self.rows("SELECT count(*) FROM case_events"), [(3,)])

    def test_identical_records_get_separate_cases(self):
        ids = self.case_ids(runs.execute(self.ops, self.input))
        self.assertNotEqual(ids["payment_without_invoice:2"], ids["payment_without_invoice:3"])

    def test_case_ids_survive_renumbered_rows(self):
        first = self.case_ids(runs.execute(self.ops, self.input))
        self.change_input("UPDATE bank_payments SET payment_id = payment_id + 100;")
        second = self.case_ids(runs.execute(self.ops, self.input))
        self.assertEqual(sorted(first.values()), sorted(second.values()))

    def test_changed_record_is_a_new_case_and_the_old_one_stays(self):
        runs.execute(self.ops, self.input)
        self.change_input("UPDATE bank_payments SET amount_cents = 900 WHERE payment_id = 3;")
        runs.execute(self.ops, self.input)
        self.assertEqual(self.rows("SELECT count(*) FROM cases"), [(4,)])

    def test_status_survives_a_rerun(self):
        case_id = self.case_ids(runs.execute(self.ops, self.input))["quantity_overbilled:1"]
        cases.set_status(self.ops, case_id, "INVESTIGATING", "tester")
        second = runs.execute(self.ops, self.input)
        self.assertEqual(self.case_ids(second)["quantity_overbilled:1"], case_id)
        self.assertEqual(self.rows("SELECT status FROM cases WHERE case_id = ?", case_id),
                         [("INVESTIGATING",)])

    def test_evidence_keeps_the_original_values(self):
        first = runs.execute(self.ops, self.input)
        query = ("SELECT evidence FROM run_findings WHERE run_id = ? "
                 "AND anomaly_type = 'quantity_overbilled'")
        before = self.rows(query, first)
        self.change_input("UPDATE wh_movements SET quantity = 8;")
        self.assertEqual(self.rows(query, first), before)
        self.assertIn('"quantity": 9', before[0][0])

    def test_table_hash_matches_the_benchmark_method(self):
        runs.execute(self.ops, self.input)
        self.assertEqual(self.rows("SELECT input_hash FROM runs")[0][0],
                         baseline.input_hash(self.input))


class HistoryTest(OpsTestCase):
    def setUp(self):
        super().setUp()
        self.run_id = runs.execute(self.ops, self.input)
        self.case_id = "CASE-000001"

    def events(self):
        return self.rows("SELECT * FROM case_events WHERE case_id = ? ORDER BY event_id",
                         self.case_id)

    def test_full_life_cycle_is_appended(self):
        cases.set_status(self.ops, self.case_id, "INVESTIGATING", "a")
        cases.add_note(self.ops, self.case_id, "a", "asked the supplier")
        cases.set_status(self.ops, self.case_id, "RESOLVED", "a")
        cases.set_status(self.ops, self.case_id, "OPEN", "b", "came back")
        self.assertEqual([e[4] for e in self.events()],
                         ["CREATED", "STATUS_CHANGED", "NOTE", "STATUS_CHANGED",
                          "STATUS_CHANGED"])

    def test_invalid_changes_write_nothing(self):
        before = self.events()
        for new, note in (("RESOLVED", None), ("FALSE_POSITIVE", None), ("OPEN", "x")):
            with self.assertRaises(ValueError):
                cases.set_status(self.ops, self.case_id, new, "a", note)
        cases.set_status(self.ops, self.case_id, "INVESTIGATING", "a")
        cases.set_status(self.ops, self.case_id, "FALSE_POSITIVE", "a")
        with self.assertRaisesRegex(ValueError, "needs a note"):
            cases.set_status(self.ops, self.case_id, "OPEN", "a", "  ")
        self.assertEqual(self.events()[:1], before)
        self.assertEqual(len(self.events()), 3)

    def test_status_and_event_are_saved_together(self):
        with mock.patch.object(cases, "_event", side_effect=RuntimeError("no space")):
            with self.assertRaises(RuntimeError):
                cases.set_status(self.ops, self.case_id, "INVESTIGATING", "a")
        self.assertEqual(self.rows("SELECT status FROM cases WHERE case_id = ?", self.case_id),
                         [("OPEN",)])

    def test_history_cannot_be_rewritten(self):
        statements = [
            "UPDATE case_events SET actor = 'x'",
            "DELETE FROM case_events",
            "INSERT OR REPLACE INTO case_events (event_id, case_id, occurred_at, actor, "
            "event_type) VALUES (1, 'CASE-000001', 'x', 'x', 'NOTE')",
            "UPDATE run_findings SET detail = 'x'",
            "DELETE FROM run_findings",
            "UPDATE runs SET findings_count = 0",
            "DELETE FROM runs",
            "DELETE FROM cases",
            "UPDATE cases SET fingerprint = 'x'",
            f"INSERT INTO rejected_records VALUES (1, '{self.run_id}', 't', '1', 'r', '{{}}')",
        ]
        for statement in statements:
            with self.subTest(statement), self.assertRaises(sqlite3.IntegrityError):
                self.ops.execute(statement)


class SeparationTest(OpsTestCase):
    def test_regenerating_recon_db_leaves_ops_db_alone(self):
        runs.execute(self.ops, self.input)
        ops_file = self.folder / "ops.db"
        before = hashlib.sha256(ops_file.read_bytes()).hexdigest()
        with contextlib.redirect_stdout(io.StringIO()):
            gen.main(self.folder)       # deletes and rebuilds recon.db in the same folder
        self.assertEqual(hashlib.sha256(ops_file.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
