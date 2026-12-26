"""Command line for runs and cases. ALL DATA IS SYNTHETIC.

  python ops.py run                      reconcile data/recon.db (rules v1)
  python ops.py runs
  python ops.py rejected RUN_ID
  python ops.py cases --status OPEN
  python ops.py show CASE-000001
  python ops.py export                   write powerbi/cases.csv
  python ops.py status CASE-000001 INVESTIGATING --note "asked the supplier"
  python ops.py note CASE-000001 "credit note promised"
"""
import argparse
import contextlib
import getpass
import sys
from pathlib import Path

import case_export
import cases
import oplog
import opsdb
import runs

HERE = Path(__file__).parent


def list_runs(db, _):
    for row in db.execute("""SELECT run_id, started_at, status, rules_version, findings_count,
                             duration_ms, error_message FROM runs ORDER BY rowid DESC LIMIT 20"""):
        run_id, started, status, rules, count, duration, error = row
        print(f"{run_id}  {started[:19]}  {status:7}  {rules}  findings={count}  "
              f"ms={duration}{'  error=' + error if error else ''}")


def list_rejected(db, args):
    if not db.execute("SELECT 1 FROM runs WHERE run_id = ?", (args.run_id,)).fetchone():
        raise ValueError(f"unknown run {args.run_id}")
    rows = db.execute("SELECT table_name, record_id, reason FROM rejected_records "
                      "WHERE run_id = ? ORDER BY rejection_id", (args.run_id,)).fetchall()
    for table, record_id, reason in rows:
        print(f"{table:22} {record_id:14} {reason}")
    print(f"{len(rows)} rejected records")


def list_cases(db, args):
    latest = db.execute("SELECT run_id FROM runs WHERE status = 'SUCCESS' "
                        "ORDER BY rowid DESC LIMIT 1").fetchone()
    rows = db.execute("""SELECT c.case_id, c.status, c.anomaly_type, EXISTS (
                             SELECT 1 FROM run_findings f
                             WHERE f.case_id = c.case_id AND f.run_id = ?)
                         FROM cases c WHERE ? IS NULL OR c.status = ? ORDER BY c.case_number""",
                      (latest[0] if latest else None, args.status, args.status)).fetchall()
    for case_id, status, kind, seen in rows[:args.limit]:
        print(f"{case_id}  {status:14}  {kind:25}{'' if seen else '  (not in latest run)'}")
    print(f"{min(len(rows), args.limit)} of {len(rows)} cases")


def export(db, args):
    print(f"{case_export.export(db, args.output)} cases -> {args.output}")


def show(db, args):
    case = db.execute("SELECT status, anomaly_type, created_at FROM cases WHERE case_id = ?",
                      (args.case_id,)).fetchone()
    if not case:
        raise ValueError(f"unknown case {args.case_id}")
    print(f"{args.case_id}  {case[0]}  {case[1]}  created {case[2][:19]}")
    detail = db.execute("""SELECT run_id, table_name, record_id, detail, evidence
                           FROM run_findings WHERE case_id = ? ORDER BY rowid DESC LIMIT 1""",
                        (args.case_id,)).fetchone()
    print(f"latest finding (run {detail[0]}): {detail[1]} {detail[2]}: {detail[3]}")
    print(f"evidence: {detail[4]}")
    for at, actor, kind, before, after, note in db.execute(
            "SELECT occurred_at, actor, event_type, from_status, to_status, note "
            "FROM case_events WHERE case_id = ? ORDER BY event_id", (args.case_id,)):
        change = f"{before or ''}->{after}" if after else ""
        print(f"  {at[:19]}  {actor:12} {kind:14} {change:28} {note or ''}")


def run(db, args):
    run_id = runs.execute(db, args.input, args.rules)
    count, rejected = db.execute(
        "SELECT findings_count, rejected_count FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    print(f"run {run_id} succeeded: {count} findings (rules {args.rules})")
    if rejected:
        print(f"WARNING: {rejected} invalid records were left out, so findings are incomplete. "
              f"See: python ops.py rejected {run_id}")


def main(arguments=None):
    parser = argparse.ArgumentParser(description="Runs and cases (SYNTHETIC data)")
    parser.add_argument("--ops", default=opsdb.DEFAULT_PATH, type=Path)
    parser.add_argument("--user", default=getpass.getuser(), help="name recorded in history")
    commands = parser.add_subparsers(required=True)

    def command(name, function):
        sub = commands.add_parser(name)
        sub.set_defaults(function=function)
        return sub

    sub = command("run", run)
    sub.add_argument("--input", default=HERE / "data" / "recon.db", type=Path)
    sub.add_argument("--rules", choices=sorted(runs.RULE_FILES), default=runs.DEFAULT_RULES)
    command("runs", list_runs)
    command("rejected", list_rejected).add_argument("run_id")
    sub = command("cases", list_cases)
    sub.add_argument("--status", choices=sorted(cases.TRANSITIONS))
    sub.add_argument("--limit", type=int, default=20)
    command("show", show).add_argument("case_id")
    command("export", export).add_argument("--output", type=Path,
                                           default=case_export.DEFAULT_PATH)
    sub = command("status", lambda db, a: cases.set_status(db, a.case_id, a.new, a.user, a.note))
    sub.add_argument("case_id")
    sub.add_argument("new", choices=sorted(cases.TRANSITIONS))
    sub.add_argument("--note")
    sub = command("note", lambda db, a: cases.add_note(db, a.case_id, a.user, a.text))
    sub.add_argument("case_id")
    sub.add_argument("text")

    args = parser.parse_args(arguments)
    print("*** ALL DATA IS SYNTHETIC ***")
    try:
        with contextlib.closing(opsdb.connect(args.ops)) as db:
            args.function(db, args)
    except Exception as error:
        oplog.write(oplog.path_for(args.ops), "command_failed", "ERROR",
                    error_type=type(error).__name__, error=str(error))
        sys.exit(f"error: {type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
