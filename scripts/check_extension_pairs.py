"""Independently verify the primary one-visible-case benchmark estimates."""

import argparse
import json
from fractions import Fraction
from itertools import combinations, permutations
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "benchmark_extension"
REPORT = ROOT / "dist" / "study" / "benchmark_extension.json"
SHARDS = {"CodeContests": 5, "LiveCodeBench": 11}
ARMS = ("absent", "present", "natural", "uniform")
GAINS = ("common_member_gain", "nonvoter_gain")


def maximizers(voters):
    """At fixed committee size Gini ranks columns by disagreeing pair count."""
    counts = [sum(a != b for a, b in combinations(column, 2))
              for column in zip(*voters)]
    best = max(counts)
    return [i for i, count in enumerate(counts) if count == best]


def detection(rows, queries):
    hits = sum(row[i] != 0 for row in rows for i in queries)
    return Fraction(hits, len(rows) * len(queries))


def fixed_gains(wrong, reference):
    common_gain = held_out_gain = Fraction(0)
    for held, replaced in permutations(wrong, 2):
        common = [row for row in wrong if row != held and row != replaced]
        before = maximizers(common + [replaced])
        after = maximizers(common + [reference])
        common_gain += detection(common, after) - detection(common, before)
        held_out_gain += detection([held], after) - detection([held], before)
    count = len(wrong) * (len(wrong) - 1)
    return common_gain / count, held_out_gain / count


def masks(task):
    if "excluded" in task or task["m"] < 3:
        return
    width = task["m"]
    rows = set()
    for row in task["partitions"]:
        if len(row) != width or any(type(x) is not int or x < 0 for x in row):
            raise ValueError("invalid partition row")
        rows.add(tuple(row))
    exact = (0,) * width
    observed = exact in rows
    rows.discard(exact)
    reference = exact[1:]
    for visible in range(width):
        wrong = [row[:visible] + row[visible + 1:] for row in rows if row[visible] == 0]
        if not wrong:
            continue
        absent = detection(wrong, maximizers(wrong))
        present = detection(wrong, maximizers(wrong + [reference]))
        natural = present if observed else absent
        uniform = detection(wrong, range(width - 1))
        gains = fixed_gains(wrong, reference) if len(wrong) >= 3 else None
        yield (absent, present, natural, uniform), gains


def means(rows):
    return tuple(sum(values) / len(rows) for values in zip(*rows))


def recompute(tasks):
    """Average masks within each task, then weight contributing tasks equally."""
    arms, gains = [], []
    mask_count = 0
    for task in tasks:
        eligible = list(masks(task))
        if eligible:
            mask_count += len(eligible)
            arms.append(means([arm for arm, _ in eligible]))
        fixed = [gain for _, gain in eligible if gain is not None]
        if fixed:
            gains.append(means(fixed))
    return {
        "tasks": len(arms), "masks": mask_count, "eligible": len(gains),
        **dict(zip(ARMS, means(arms) if arms else (None,) * len(ARMS))),
        **dict(zip(GAINS, means(gains) if gains else (None,) * len(GAINS))),
    }


def load_tasks(directory, dataset):
    expected = [directory / f"{dataset}_{i:02d}.json" for i in range(SHARDS[dataset])]
    if sorted(directory.glob(f"{dataset}_*.json")) != expected:
        raise ValueError(f"expected {len(expected)} consecutive shards for {dataset}")
    tasks = []
    for index, path in enumerate(expected):
        shard = json.loads(path.read_text(encoding="utf-8"))
        source = shard["source"]
        if source["dataset"] != dataset or source["chunk"] != index or not shard["tasks"]:
            raise ValueError(f"incorrect or empty shard {path}")
        tasks.extend(shard["tasks"])
    return tasks


def frames(tasks):
    yield "strict", tasks
    yield "prefix", (task["prefix"] for task in tasks if "prefix" in task)


def check_primary(primary, computed):
    one, effects = primary["one"], primary["effects"]
    for key in ("tasks", "masks", "eligible"):
        value = (effects if key == "eligible" else one)[key]
        if type(value) is not int or value != computed[key]:
            raise ValueError(f"{key}: report {value!r}, computed {computed[key]}")
    for key in ARMS + GAINS:
        if key in ARMS:
            value = one[key]
        elif not computed["eligible"] and effects.get(key) is None:
            value = None
        else:
            value = effects[key]["macro_mean"]
        if value is not None and type(value) not in (str, int):
            raise ValueError(f"{key}: expected an exact fraction, got {value!r}")
        try:
            reported = None if value is None else Fraction(value)
        except (ValueError, ZeroDivisionError) as error:
            raise ValueError(f"{key}: invalid fraction {value!r}") from error
        if reported != computed[key]:
            raise ValueError(f"{key}: report {value!r}, computed {computed[key]}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=SHARDS, help="default: both datasets")
    parser.add_argument("--data-dir", type=Path, default=DATA)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--report", type=Path, default=REPORT,
                      help="report to check (default: dist/study/benchmark_extension.json)")
    mode.add_argument("--compute-only", action="store_true",
                      help="print independent values without loading the report")
    args = parser.parse_args(argv)
    context = str(args.report)
    try:
        if not args.compute_only:
            report = json.loads(args.report.read_text(encoding="utf-8"))["datasets"]
        for dataset in ([args.dataset] if args.dataset else SHARDS):
            context = dataset
            tasks = load_tasks(args.data_dir, dataset)
            for frame, records in frames(tasks):
                context = f"{dataset} {frame}"
                computed = recompute(records)
                if not args.compute_only:
                    primary = report[dataset]["samples"][frame]["primary"]
                    check_primary(primary, computed)
                print(context, json.dumps(computed, default=str))
    except (OSError, KeyError, ValueError, TypeError) as error:
        parser.exit(1, f"{context}: {error}\n")
    if not args.compute_only:
        print("Primary estimates match exactly.")


if __name__ == "__main__":
    main()
