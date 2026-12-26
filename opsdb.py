"""The operations database (ops.db): connection, transactions and migrations.

It holds history, so it lives apart from recon.db, which may be regenerated.
Triggers stop accidental edits of history. They are not tamper-proof: anyone who
can write the file can also drop them.
"""
import contextlib
import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_PATH = Path(__file__).parent / "state" / "ops.db"


def _append_only(table):
    return "".join(f"""
CREATE TRIGGER {table}_no_{verb} BEFORE {verb.upper()} ON {table}
BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;
""" for verb in ("update", "delete"))


def _only_while_running(table):
    return f"""
CREATE TRIGGER {table}_closed_run BEFORE INSERT ON {table}
WHEN (SELECT status FROM runs WHERE run_id = NEW.run_id) <> 'RUNNING'
BEGIN SELECT RAISE(ABORT, 'a finished run cannot receive records'); END;
"""


INITIAL = """
CREATE TABLE runs (
    run_id            TEXT PRIMARY KEY,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    status            TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED')),
    rules_version     TEXT NOT NULL,
    as_of             TEXT,
    input_path        TEXT NOT NULL,
    rules_hash        TEXT,
    input_hash        TEXT,
    results_hash      TEXT,
    records_processed INTEGER,
    findings_count    INTEGER,
    rejected_count    INTEGER,
    duration_ms       INTEGER,
    error_type        TEXT,
    error_message     TEXT,
    error_traceback   TEXT
) STRICT;

CREATE TABLE cases (
    case_number  INTEGER PRIMARY KEY,
    case_id      TEXT NOT NULL UNIQUE,
    fingerprint  TEXT NOT NULL UNIQUE,
    anomaly_type TEXT NOT NULL,
    status       TEXT NOT NULL
                 CHECK (status IN ('OPEN', 'INVESTIGATING', 'RESOLVED', 'FALSE_POSITIVE')),
    created_at   TEXT NOT NULL,
    first_run_id TEXT NOT NULL REFERENCES runs
) STRICT;

CREATE TABLE run_findings (
    run_id            TEXT    NOT NULL REFERENCES runs,
    sequence          INTEGER NOT NULL,
    case_id           TEXT    NOT NULL REFERENCES cases (case_id),
    anomaly_type      TEXT    NOT NULL,
    table_name        TEXT    NOT NULL,
    record_id         TEXT    NOT NULL,
    related_record_id TEXT    NOT NULL,
    matched_by        TEXT    NOT NULL,
    detail            TEXT    NOT NULL,
    evidence          TEXT    NOT NULL,  -- JSON snapshot of the source rows
    PRIMARY KEY (run_id, sequence)
) STRICT;

CREATE TABLE case_events (
    event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL REFERENCES cases (case_id),
    occurred_at TEXT NOT NULL,
    actor       TEXT NOT NULL,
    event_type  TEXT NOT NULL CHECK (event_type IN ('CREATED', 'STATUS_CHANGED', 'NOTE')),
    from_status TEXT,
    to_status   TEXT,
    note        TEXT
) STRICT;

-- Filled by input validation, which is not built yet (Phase 4).
CREATE TABLE rejected_records (
    rejection_id INTEGER PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES runs,
    table_name   TEXT NOT NULL,
    record_id    TEXT,
    reason       TEXT NOT NULL,
    payload      TEXT NOT NULL
) STRICT;

CREATE INDEX ix_run_findings_case ON run_findings (case_id);
CREATE INDEX ix_case_events_case ON case_events (case_id);

CREATE TRIGGER runs_finished_are_final BEFORE UPDATE ON runs WHEN OLD.status <> 'RUNNING'
BEGIN SELECT RAISE(ABORT, 'a finished run cannot change'); END;
CREATE TRIGGER runs_no_delete BEFORE DELETE ON runs
BEGIN SELECT RAISE(ABORT, 'runs are permanent'); END;
CREATE TRIGGER cases_identity_fixed
BEFORE UPDATE OF case_number, case_id, fingerprint, anomaly_type, created_at, first_run_id ON cases
BEGIN SELECT RAISE(ABORT, 'case identity cannot change'); END;
CREATE TRIGGER cases_no_delete BEFORE DELETE ON cases
BEGIN SELECT RAISE(ABORT, 'cases are permanent'); END;
""" + "".join(map(_append_only, ("case_events", "run_findings", "rejected_records"))) + "".join(
    map(_only_while_running, ("run_findings", "rejected_records")))

# Added columns are NULL for findings recorded earlier: history is not rewritten.
AMOUNTS = """
ALTER TABLE run_findings ADD COLUMN branch_code TEXT;
ALTER TABLE run_findings ADD COLUMN amount_cents INTEGER;
ALTER TABLE run_findings ADD COLUMN amount_category TEXT
    CHECK (amount_category IN ('overpaid', 'underpaid', 'at_risk', 'owed', 'unverified'));
"""

# Never edit a released migration: add a new one.
MIGRATIONS = [(1, "initial", INITIAL), (2, "amounts", AMOUNTS)]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@contextlib.contextmanager
def transaction(db):
    """All or nothing. IMMEDIATE takes the write lock before anything is read."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def _statements(script):
    """executescript() would commit half-way, so run statements one at a time."""
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""


def migrate(db, migrations=MIGRATIONS):
    db.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY, name TEXT NOT NULL,
        checksum TEXT NOT NULL, applied_at TEXT NOT NULL) STRICT""")
    known = {version for version, _, _ in migrations}
    for version, name, script in migrations:
        checksum = hashlib.sha256(script.encode()).hexdigest()
        with transaction(db):
            row = db.execute("SELECT checksum FROM schema_migrations WHERE version = ?",
                             (version,)).fetchone()
            if row:
                if row[0] != checksum:
                    raise RuntimeError(f"migration {version} was edited after it was applied")
                continue
            for statement in _statements(script):
                db.execute(statement)
            db.execute("INSERT INTO schema_migrations VALUES (?, ?, ?, ?)",
                       (version, name, checksum, now()))
    newer = [v for (v,) in db.execute("SELECT version FROM schema_migrations") if v not in known]
    if newer:
        raise RuntimeError(f"ops.db is newer than this code (migrations {newer})")


def connect(path=DEFAULT_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    try:
        tables = {name for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        if tables and "schema_migrations" not in tables:
            raise RuntimeError(f"{path} is not an operations database; refusing to change it")
        db.execute("PRAGMA foreign_keys = ON")
        # Without this, INSERT OR REPLACE would slip past the delete triggers.
        db.execute("PRAGMA recursive_triggers = ON")
        migrate(db)
    except BaseException:
        db.close()
        raise
    return db
