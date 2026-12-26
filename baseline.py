"""Freeze and reproduce the reference results. ALL DATA IS SYNTHETIC.

A frozen benchmark is never overwritten: a new rules version gets a new folder.
"""
import contextlib
import hashlib
import io
import json
import platform
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

import evaluate
import generate_data as gen
import reconcile

HERE = Path(__file__).parent
FROZEN = HERE / "benchmarks" / "v1"
OUTPUTS = ["findings.csv", "ground_truth.csv", "evaluation.txt"]
SOURCES = ["schema.sql", "generate_data.py", "reconcile.py", "evaluate.py"]


def input_hash(database):
    """Hash table contents, not file bytes, which vary between identical databases."""
    digest = hashlib.sha256()
    with contextlib.closing(sqlite3.connect(database)) as db:
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        for table in tables:
            columns = len(db.execute(f"PRAGMA table_info({table})").fetchall())
            order = ",".join(str(n) for n in range(1, columns + 1))
            digest.update(table.encode())
            for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}"):
                digest.update(repr(row).encode())
    return digest.hexdigest()


def file_hash(path):
    """Hash text with normalised line endings, so Windows and Linux agree."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def reproduce(folder):
    """Regenerate every reference output from the seeds into an empty folder."""
    data = gen.Generator().run()
    gen.write_database(data, folder / "recon.db")
    gen.write_ground_truth(data, folder / "ground_truth.csv")
    with contextlib.redirect_stdout(io.StringIO()):
        reconcile.main(folder)
    sections = [
        "*** ALL DATA IS SYNTHETIC ***",
        evaluate.report(f"DEVELOPMENT seed {evaluate.DEVELOPMENT_SEED} (optimistic)",
                        [evaluate.run_seed(evaluate.DEVELOPMENT_SEED)]),
        evaluate.report(f"CHECK seeds {evaluate.CHECK_SEEDS}, pooled",
                        [evaluate.run_seed(s) for s in evaluate.CHECK_SEEDS]),
    ]
    (folder / "evaluation.txt").write_text("\n".join(sections) + "\n", encoding="utf-8")


def freeze(target=FROZEN):
    if target.exists():
        raise SystemExit(f"{target} already exists. Frozen results are never overwritten.")
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        reproduce(folder)
        target.mkdir(parents=True)
        for name in OUTPUTS:
            shutil.copy(folder / name, target / name)
        manifest = {
            "data": "SYNTHETIC",
            "rules_version": 1,
            "input_hash": input_hash(folder / "recon.db"),
            "outputs": {name: file_hash(target / name) for name in OUTPUTS},
            "sources": {name: file_hash(HERE / name) for name in SOURCES},
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
        }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                          encoding="utf-8")
    print(f"Frozen SYNTHETIC benchmark written to {target}")


if __name__ == "__main__":
    if sys.argv[1:] != ["freeze"]:
        raise SystemExit("Usage: python baseline.py freeze")
    freeze()
