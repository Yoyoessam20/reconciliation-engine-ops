"""Score rules on unseen seeds and harder SYNTHETIC data.

The holdout seeds were fixed before their first run. Read the totals only:
inspecting individual failures on these seeds would spend them.

  python evaluate_extended.py          print the report
  python evaluate_extended.py freeze   store it once beside the v1 benchmark
"""
import sys

import baseline
import evaluate
import stress

HOLDOUT_SEEDS = [7001, 7002, 7003, 7004, 7005]
FROZEN = baseline.FROZEN / "extended.txt"


def build_report():
    sections = ["*** ALL DATA IS SYNTHETIC ***", f"Holdout seeds {HOLDOUT_SEEDS}, pooled"]
    for name, generator in stress.PROFILES.items():
        runs = [evaluate.run_seed(seed, generator) for seed in HOLDOUT_SEEDS]
        sections.append(evaluate.report(f"PROFILE {name}", runs))
    return "\n".join(sections) + "\n"


def main(arguments):
    if arguments == ["freeze"] and FROZEN.exists():
        raise SystemExit(f"{FROZEN} already exists. Frozen results are never overwritten.")
    text = build_report()
    print(text)
    if arguments == ["freeze"]:
        FROZEN.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
