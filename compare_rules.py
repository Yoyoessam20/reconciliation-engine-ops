"""Score rules version 1 and version 2 on the same SYNTHETIC datasets."""
from functools import partial

import evaluate
import generate_data as gen
import stress
from evaluate_extended import HOLDOUT_SEEDS
from reconcile import Reconciler
from rules_v2 import ReconcilerV2

ENGINES = {"v1": Reconciler, "v2": partial(ReconcilerV2, as_of=gen.AS_OF)}

DATASETS = [("development seed", [evaluate.DEVELOPMENT_SEED], gen.Generator),
            ("check seeds", evaluate.CHECK_SEEDS, gen.Generator)]
DATASETS += [(f"holdout {name}", HOLDOUT_SEEDS, kind) for name, kind in stress.PROFILES.items()]


def totals(runs):
    by_type, _ = evaluate.score(runs)
    total = {field: sum(c[field] for c in by_type.values())
             for field in ("planted", "reported", "correct")}
    return total, by_type


def main():
    lines = ["*** ALL DATA IS SYNTHETIC ***",
             f"{'dataset':28}{'rules':6}{'planted':>8}{'found':>7}{'false':>7}"
             f"{'precision':>11}{'recall':>8}{'F1':>7}"]
    changed = []
    for name, seeds, generator in DATASETS:
        types = {}
        for version, engine in ENGINES.items():
            total, types[version] = totals(
                [evaluate.run_seed(seed, generator, engine) for seed in seeds])
            precision, recall, f1 = evaluate.metrics(total)
            lines.append(f"{name:28}{version:6}{total['planted']:>8}{total['correct']:>7}"
                         f"{total['reported'] - total['correct']:>7}"
                         f"{precision:>11.1%}{recall:>8.1%}{f1:>7.1%}")
        for kind in sorted(types["v1"]):
            old, new = types["v1"][kind], types["v2"][kind]
            if old != new:
                changed.append(
                    f"{name:28}{kind:26}false {old['reported'] - old['correct']:>5} -> "
                    f"{new['reported'] - new['correct']:<5} found {old['correct']:>4} -> "
                    f"{new['correct']}")
    text = "\n".join(lines + ["", "Types that changed:"] + changed) + "\n"
    print(text)
    (evaluate.HERE / "data").mkdir(exist_ok=True)
    (evaluate.HERE / "data" / "comparison.txt").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
