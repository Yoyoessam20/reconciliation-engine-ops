"""Execute one reconciliation run and record it, successful or not."""
import contextlib
import hashlib
import json
import sqlite3
import time
import traceback
import uuid
from pathlib import Path

import cases
import reconcile
import rules_v2
from opsdb import now, transaction

DEFAULT_RULES = "v1"    # switching the default needs explicit approval
RULE_FILES = {"v1": ["reconcile.py"], "v2": ["reconcile.py", "rules_v2.py"]}


def table_hash(db):
    """Hash table contents, not file bytes, which vary between identical databases."""
    digest = hashlib.sha256()
    tables = [r[0] for r in db.execute(
        "SELECT name FROM main.sqlite_master WHERE type = 'table' ORDER BY name")]
    for table in tables:
        columns = len(db.execute(f"PRAGMA main.table_info({table})").fetchall())
        order = ",".join(str(n) for n in range(1, columns + 1))
        digest.update(table.encode())
        for row in db.execute(f"SELECT * FROM main.{table} ORDER BY {order}"):
            digest.update(repr(row).encode())
    return digest.hexdigest()


def rules_hash(version):
    digest = hashlib.sha256()
    for name in RULE_FILES[version]:
        digest.update((Path(__file__).parent / name).read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def load_snapshot(input_path):
    """Copy recon.db into memory. Read-only, so a missing file is never created."""
    uri = Path(input_path).resolve().as_uri() + "?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as source:
        memory = sqlite3.connect(":memory:")
        source.backup(memory)
    return memory


def count_records(db):
    tables = [r[0] for r in db.execute("SELECT name FROM main.sqlite_master WHERE type = 'table'")]
    return sum(db.execute(f"SELECT count(*) FROM main.{t}").fetchone()[0] for t in tables)


def _rows(db, query, *parameters):
    cursor = db.execute(query, parameters)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def evidence(db, finding):
    """The source rows behind a finding, as they were when it was raised."""
    table, record_id = finding["table_name"], finding["record_id"]
    key = cases.IDENTITY[table][0]
    result = {"record": _rows(db, f"SELECT * FROM main.{table} WHERE {key} = ?", record_id)}
    orders = []
    if table == "ap_invoices":
        result["lines"] = _rows(db, "SELECT * FROM main.ap_invoice_lines WHERE invoice_id = ? "
                                    "ORDER BY line_number", record_id)
        orders = [r[0] for r in db.execute(
            "SELECT po_number FROM invoice_match WHERE invoice_id = ?", (record_id,))]
    elif table == "proc_purchase_orders":
        orders = [record_id]
    for po in orders:
        result["order_lines"] = _rows(db, "SELECT * FROM main.proc_po_lines WHERE po_number = ? "
                                          "ORDER BY line_number", po)
        result["matched_movements"] = _rows(db, """
            SELECT w.* FROM movement_match m JOIN main.wh_movements w USING (movement_id)
            WHERE m.po_number = ? ORDER BY w.movement_id""", po)
    if finding["related_record_id"] != "":
        related = {"duplicate_payment": ("bank_payments", "payment_id")}.get(
            finding["anomaly_type"], ("ap_invoices", "invoice_id"))
        result["related"] = _rows(db, f"SELECT * FROM main.{related[0]} WHERE {related[1]} = ?",
                                  finding["related_record_id"])
    return json.dumps(result, sort_keys=True)


def results_hash(findings):
    """Independent of the order in which the engine happened to report."""
    rows = sorted([f["anomaly_type"], f["table_name"], str(f["record_id"]),
                   str(f["related_record_id"]), f["detail"]] for f in findings)
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def _persist(ops, run_id, snapshot, findings, started):
    fingerprints = cases.Fingerprints(snapshot)
    ordered = sorted(findings, key=lambda f: (f["anomaly_type"], f["table_name"],
                                              str(f["record_id"]).zfill(12)))
    for sequence, finding in enumerate(ordered, 1):
        case_id = cases.find_or_create(ops, fingerprints.of(finding),
                                       finding["anomaly_type"], run_id)
        ops.execute("INSERT INTO run_findings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (run_id, sequence, case_id, finding["anomaly_type"], finding["table_name"],
                     str(finding["record_id"]), str(finding["related_record_id"]),
                     finding["matched_by"], finding["detail"], evidence(snapshot, finding)))
    # Marked successful in the same transaction as its findings: both or neither.
    ops.execute("""UPDATE runs SET status = 'SUCCESS', finished_at = ?, input_hash = ?,
                   results_hash = ?, records_processed = ?, findings_count = ?,
                   rejected_count = 0, duration_ms = ? WHERE run_id = ?""",
                (now(), table_hash(snapshot), results_hash(findings), count_records(snapshot),
                 len(findings), round((time.perf_counter() - started) * 1000), run_id))


def execute(ops, input_path, rules=DEFAULT_RULES, as_of=None):
    """Return the run ID. On failure the run is recorded as FAILED and the error re-raised."""
    if rules not in RULE_FILES:
        raise ValueError(f"unknown rules version {rules}")
    run_id, started = uuid.uuid4().hex, time.perf_counter()
    with transaction(ops):
        ops.execute("INSERT INTO runs (run_id, started_at, status, rules_version, input_path) "
                    "VALUES (?, ?, 'RUNNING', ?, ?)", (run_id, now(), rules, str(input_path)))
    snapshot = None
    try:
        snapshot = load_snapshot(input_path)
        if rules == "v2":
            engine = rules_v2.ReconcilerV2(snapshot, as_of=as_of)
            as_of = engine.as_of
        else:
            engine, as_of = reconcile.Reconciler(snapshot), None
        with transaction(ops):
            ops.execute("UPDATE runs SET rules_hash = ?, as_of = ? WHERE run_id = ?",
                        (rules_hash(rules), as_of, run_id))
        findings = engine.run()
        with transaction(ops):
            _persist(ops, run_id, snapshot, findings, started)
    except BaseException as error:     # includes Ctrl+C
        with transaction(ops):
            ops.execute("""UPDATE runs SET status = 'FAILED', finished_at = ?, duration_ms = ?,
                           error_type = ?, error_message = ?, error_traceback = ?
                           WHERE run_id = ?""",
                        (now(), round((time.perf_counter() - started) * 1000),
                         type(error).__name__, str(error), traceback.format_exc(), run_id))
        raise
    finally:
        if snapshot:
            snapshot.close()
    return run_id
