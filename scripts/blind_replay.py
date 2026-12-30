"""Replay natural cross-model voting with hidden answer identities removed.

Each visible test defines a fresh source committee and fresh column codes.
Only scoring uses the other model's wrong survivors. Both voting rules use
the same masks, averaging over tied queries and distinct targets, then over
masks within a task and finally over tasks.
"""

import argparse
from fractions import Fraction
from itertools import combinations
import json
from statistics import mean
from typing import NamedTuple

from scripts import benchmark_controls, benchmark_extension, benchmark_order, transfer_benchmarks
from scripts.swap_sensitivity import summarize


OUT = benchmark_extension.OUT.with_name("blind_replay.json")
RATES = ("uniform", "natural", "repeated")
COUNTS = ("masks", "masks_with_duplicates", "changed_choices")
EFFECTS = {
    "natural_gain": ("natural", "uniform"),
    "repeated_gain": ("repeated", "uniform"),
    "repeated_minus_natural": ("repeated", "natural"),
}


class Choices(NamedTuple):
    """Positions in the hidden vector, with the visible column removed."""

    natural: tuple[int, ...]
    repeated: tuple[int, ...]
    has_duplicates: bool


def opaque_rows(source, visible):
    """Code outputs by first occurrence among survivors, reserving no answer ID."""
    codes = {j: {} for j in range(source["m"]) if j != visible}
    return tuple(
        tuple(table.setdefault(row[j], len(table) + 1) for j, table in codes.items())
        for row in source["partitions"] if row[visible] == 0
    )


def maximizers(votes):
    """Gini is proportional to the number of disagreeing unordered pairs."""
    if not votes:
        return ()
    splits = [sum(a != b for a, b in combinations(column, 2))
              for column in zip(*votes, strict=True)]
    peak = max(splits)
    return tuple(i for i, count in enumerate(splits) if count == peak)


def freeze(source, visible):
    rows = opaque_rows(source, visible)
    distinct = set(rows)
    return Choices(maximizers(distinct), maximizers(rows), len(distinct) < len(rows))


def detection(targets, queries):
    hits = sum(row[j] != 0 for row in targets for j in queries)
    return Fraction(hits, len(targets) * len(queries))


def score_task(frozen, target):
    if len(frozen) != target["m"] or len(frozen) < 3:
        raise ValueError("inconsistent test count")
    hidden = range(len(frozen) - 1)
    masks = []
    for visible, choices in enumerate(frozen):
        if not choices.natural:
            continue
        targets = {tuple(row[:visible] + row[visible + 1:]) for row in target["partitions"]
                   if row[visible] == 0 and any(row)}
        if targets:
            masks.append(dict(uniform=detection(targets, hidden),
                              natural=detection(targets, choices.natural),
                              repeated=detection(targets, choices.repeated),
                              duplicates=choices.has_duplicates,
                              changed=choices.natural != choices.repeated))
    if not masks:
        return None
    rates = {k: mean(mask[k] for mask in masks) for k in RATES}
    return dict(masks=len(masks),
                masks_with_duplicates=sum(mask["duplicates"] for mask in masks),
                changed_choices=sum(mask["changed"] for mask in masks),
                **rates, **{k: rates[a] - rates[b] for k, (a, b) in EFFECTS.items()})


def verify(paired, frozen, report):
    """Consult the original implementation only after blind selection and scoring."""
    for key, source, _ in paired:
        for visible, choices in enumerate(frozen[key]):
            _, expected = benchmark_controls.freeze(source, visible)
            if choices.natural != expected:
                raise ValueError(f"natural choices differ for {key} at mask {visible}")

    expected = benchmark_controls.natural(paired)["nonempty"]
    details = report["details"]
    if details.keys() != expected["details"].keys():
        raise ValueError("nonempty task identities differ")
    for key, rates in expected["details"].items():
        for field in ("uniform", "natural"):
            if details[key][field] != rates[field]:
                raise ValueError(f"nonempty {field} differs for {key}")
    for field in ("tasks", "masks", "uniform", "natural"):
        if report[field] != expected[field]:
            raise ValueError(f"nonempty cohort {field} differs")
    if report["natural_gain"] != expected["gain"]:
        raise ValueError("nonempty gain differs")


def analyze(paired):
    paired = tuple(paired)
    # Materialize every decision, including masks that will have no eligible target.
    frozen = {key: tuple(freeze(source, x) for x in range(source["m"]))
              for key, source, _ in paired}
    details = {}
    for key, _, target in paired:
        row = score_task(frozen[key], target)
        if row is not None:
            details[key] = row
    tasks = details.values()
    report = dict(tasks=len(details), details=details,
                  **{k: sum(t[k] for t in tasks) for k in COUNTS},
                  **{k: mean(t[k] for t in tasks) if details else None for k in RATES},
                  **{k: summarize([t[k] for t in tasks]) if details else None for k in EFFECTS})
    verify(paired, frozen, report)
    report["verified_source_masks"] = sum(map(len, frozen.values()))
    return report


def run():
    first, second = benchmark_order.MODELS
    a, b = (benchmark_extension.load(model) for model in benchmark_order.MODELS)
    orders = benchmark_order.load()
    datasets = {}
    for name in a:
        paired = transfer_benchmarks.pair(a[name], b[name], orders[first][name], orders[second][name])
        datasets[name] = dict(matched=len(paired), directions={
            f"{first}_to_{second}": analyze(paired),
            f"{second}_to_{first}": analyze((key, y, x) for key, x, y in paired),
        })
    return dict(scope="nonempty", datasets=datasets)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the stored report without writing")
    args = parser.parse_args(argv)
    report = run()
    payload = (json.dumps(report, sort_keys=True, indent=2, default=str) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            raise SystemExit(f"missing or different replay report at {OUT}")
    else:
        OUT.parent.mkdir(exist_ok=True, parents=True)
        OUT.write_bytes(payload)
    for name, dataset in report["datasets"].items():
        for direction, stats in dataset["directions"].items():
            print(name, direction, stats["tasks"], "tasks", stats["masks"], "masks",
                  *(f"{k}={benchmark_extension.percentage(stats[k])}%" for k in RATES),
                  stats["changed_choices"], "changed choices")


if __name__ == "__main__":
    main()
