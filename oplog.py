"""Structured log: one JSON object per line, beside ops.db.

Record IDs and counts only, never source rows: payee names and amounts stay in
ops.db.
"""
import json
import sys
from pathlib import Path

from opsdb import now

FILE_NAME = "ops.log.jsonl"


def path_for(ops_path):
    return Path(ops_path).parent / FILE_NAME


def write(path, event, level="INFO", **fields):
    line = json.dumps({"time": now(), "level": level, "event": event, **fields}, default=str)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError as error:        # a full or locked disk must not fail a run
        print(f"warning: could not write the log: {error}", file=sys.stderr)
