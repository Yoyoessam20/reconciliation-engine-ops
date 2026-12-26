"""Score the engine against ground truth on SYNTHETIC data.

A finding is correct only if both the anomaly type and the record match.
The development seed was visible while the rules were written. The check seeds
were fixed before their first run: do not tune the engine against them.
"""
import csv
import sqlite3
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import generate_data as gen
from reconcile import Reconciler

DEVELOPMENT_SEED = gen.SEED
CHECK_SEEDS = [101, 202, 303, 404, 505]

HERE = Path(__file__).parent


def key(row):
    return row["anomaly_type"], row["table_name"], str(row["record_id"])


def run_seed(seed, generator=gen.Generator, engine=Reconciler):
    """Return (ground-truth rows, engine findings) for a freshly generated dataset."""
    with tempfile.TemporaryDirectory() as folder:
        data = generator(seed).run()
        database, truth_file = Path(folder) / "recon.db", Path(folder) / "truth.csv"
        gen.write_database(data, database)
        gen.write_ground_truth(data, truth_file)

        source = sqlite3.connect(database)
        memory = sqlite3.connect(":memory:")
        source.backup(memory)
        source.close()
        findings = engine(memory).run()    # sees the database only
        memory.close()

        with truth_file.open(newline="", encoding="utf-8") as handle:
            truth = list(csv.DictReader(handle))
    return truth, findings


def score(runs):
    """Pool several (truth, findings) runs into counts per type and per tier."""
    by_type = defaultdict(lambda: {"planted": 0, "reported": 0, "correct": 0})
    by_tier = defaultdict(lambda: {"planted": 0, "correct": 0})
    for truth, findings in runs:
        reported = {key(f) for f in findings}
        planted = {key(t) for t in truth}
        for item in reported:
            by_type[item[0]]["reported"] += 1
            by_type[item[0]]["correct"] += item in planted
        for row in truth:
            by_type[row["anomaly_type"]]["planted"] += 1
            by_tier[row["difficulty"]]["planted"] += 1
            by_tier[row["difficulty"]]["correct"] += key(row) in reported
    return dict(by_type), dict(by_tier)


def metrics(counts):
    precision = counts["correct"] / counts["reported"] if counts["reported"] else 0.0
    recall = counts["correct"] / counts["planted"] if counts["planted"] else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def report(title, runs):
    by_type, by_tier = score(runs)
    lines = [f"\n{title}",
             f"{'type':26}{'planted':>8}{'found':>7}{'false':>7}{'precision':>11}{'recall':>8}{'F1':>7}"]
    total = {"planted": 0, "reported": 0, "correct": 0}
    for name, counts in sorted(by_type.items()) + [("ALL", total)]:
        if name != "ALL":
            for field in total:
                total[field] += counts[field]
        precision, recall, f1 = metrics(counts)
        lines.append(f"{name:26}{counts['planted']:>8}{counts['correct']:>7}"
                     f"{counts['reported'] - counts['correct']:>7}"
                     f"{precision:>11.1%}{recall:>8.1%}{f1:>7.1%}")
    # False alarms have no difficulty, so tiers can only report recall.
    lines.append("")
    for tier in gen.TIERS:
        counts = by_tier[tier]
        lines.append(f"recall, {tier:8} {counts['correct']:>5}/{counts['planted']:<5}"
                     f"{counts['correct'] / counts['planted']:>7.1%}")
    return "\n".join(lines)


def main():
    sections = [
        "*** ALL DATA IS SYNTHETIC ***",
        report(f"DEVELOPMENT seed {DEVELOPMENT_SEED} (optimistic)",
               [run_seed(DEVELOPMENT_SEED)]),
        report(f"CHECK seeds {CHECK_SEEDS}, pooled", [run_seed(s) for s in CHECK_SEEDS]),
    ]
    text = "\n".join(sections) + "\n"
    print(text)
    (HERE / "data").mkdir(exist_ok=True)
    (HERE / "data" / "evaluation.txt").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
