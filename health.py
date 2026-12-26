"""Health of past runs, read from ops.db without changing it. SYNTHETIC data.

  python health.py [--ops state/ops.db]

Exit code: 0 OK, 1 WARNING (look when you can), 2 FAIL (results are not current).
"""
import argparse
import contextlib
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import oplog
import opsdb

STALE_MINUTES = 10      # a run still RUNNING after this long was probably killed
LEVELS = ["OK", "WARNING", "FAIL"]


def check(ops_path, now=None):
    """Return (level, lines to print)."""
    ops_path = Path(ops_path)
    now = now or datetime.now(timezone.utc)
    if not ops_path.exists():
        return "FAIL", [f"no operations database at {ops_path}; run: python ops.py run"]
    try:
        uri = ops_path.resolve().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as db:
            return _inspect(db, ops_path, now)
    except sqlite3.DatabaseError as error:
        return "FAIL", [f"cannot read {ops_path}: {error}"]


def _inspect(db, ops_path, now):
    problems, lines = [], []

    def problem(level, message):
        problems.append(LEVELS.index(level))
        lines.append(f"{level}: {message}")

    integrity = db.execute("PRAGMA quick_check").fetchone()[0]
    if integrity != "ok":
        problem("FAIL", f"database integrity: {integrity}")
    applied = db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
    expected = opsdb.MIGRATIONS[-1][0]
    if applied != expected:
        hint = "; any ops.py command upgrades it" if applied < expected else ""
        problem("FAIL", f"schema version {applied}, this code expects {expected}{hint}")

    counts = dict(db.execute("SELECT status, count(*) FROM runs GROUP BY status"))
    lines.append("runs: " + ", ".join(f"{counts.get(s, 0)} {s.lower()}"
                                      for s in ("SUCCESS", "FAILED", "RUNNING")))

    success = db.execute("""SELECT run_id, finished_at, rules_version, findings_count,
                            rejected_count, duration_ms FROM runs WHERE status = 'SUCCESS'
                            ORDER BY rowid DESC LIMIT 1""").fetchone()
    if not success:
        problem("FAIL", "no successful run yet")
    else:
        run_id, finished, rules, findings, rejected, duration = success
        lines.append(f"latest success: {run_id} at {finished[:19]} UTC, rules {rules}, "
                     f"{findings} findings, {duration} ms")
        average = db.execute("""SELECT avg(duration_ms) FROM (SELECT duration_ms FROM runs
                                WHERE status = 'SUCCESS' ORDER BY rowid DESC LIMIT 10)""")
        lines.append(f"average duration of recent successful runs: {average.fetchone()[0]:.0f} ms")
        if rejected:
            problem("WARNING", f"{rejected} records were rejected in the latest successful run; "
                               f"its findings are incomplete. See: python ops.py rejected {run_id}")
            for table, reason, count in db.execute(
                    "SELECT table_name, reason, count(*) FROM rejected_records WHERE run_id = ? "
                    "GROUP BY table_name, reason ORDER BY count(*) DESC, table_name LIMIT 5",
                    (run_id,)):
                lines.append(f"  {count} x {table}: {reason}")

    last = db.execute("SELECT run_id, error_type, error_message, status FROM runs "
                      "WHERE status <> 'RUNNING' ORDER BY rowid DESC LIMIT 1").fetchone()
    if last and last[3] == "FAILED":
        problem("FAIL", f"the latest run failed: {last[1]}: {last[2]} (run {last[0]})")

    limit = (now - timedelta(minutes=STALE_MINUTES)).isoformat(timespec="microseconds")
    for (run_id,) in db.execute(
            "SELECT run_id FROM runs WHERE status = 'RUNNING' AND started_at < ?", (limit,)):
        problem("WARNING", f"run {run_id} has been RUNNING for over {STALE_MINUTES} minutes")

    lines.append(f"log: {oplog.path_for(ops_path)}")
    return LEVELS[max(problems, default=0)], lines


def main(arguments=None):
    parser = argparse.ArgumentParser(description="Health of past runs (SYNTHETIC data)")
    parser.add_argument("--ops", default=opsdb.DEFAULT_PATH, type=Path)
    level, lines = check(parser.parse_args(arguments).ops)
    print("*** ALL DATA IS SYNTHETIC ***")
    print(*lines, sep="\n")
    print(f"health: {level}")
    sys.exit(LEVELS.index(level))


if __name__ == "__main__":
    main()
