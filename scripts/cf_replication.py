"""Replay five-model Codeforces on complete recorded lists with one visible test."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import permutations
import json
from statistics import mean

from scripts import cf_reduction as reduction
from scripts import common_support
from scripts import position_study
from scripts.model_import import MODELS
from scripts.model_sweep import cohort

OUT = reduction.DIST / "cf_replication.json"
DESIGN = reduction.ROOT / "DESIGN.md"
DESIGN_SHA256 = "e2378d4e8ee203b19cc81fa9a7eae11040892d2ebb57140a6bb3b40fbcabdf5f"
# The exported display copy drops the date. Retain the original design's
# fingerprint as provenance in the numerical report in both locations.
UNDATED_DESIGN_SHA256 = "aacd705f8c6fd800b99d191e8200f871b51ecd8df8654663e5906e34a46d2d02"
PRIMARY = ("actual", "removed", "inserted", "uniform", "learned", "oracle")
DIRECTIONAL = ("gini", "uniform", "learned", "oracle")


def index(rows):
    counts = Counter(t["task_hash"] for t in rows)
    unique = {t["task_hash"]: t for t in rows if counts[t["task_hash"]] == 1}
    complete = [t for t in rows if "partitions" in t]
    coverage = dict(records=len(rows), unique_questions=len(unique),
                    duplicate_records=len(rows) - len(unique), full=cohort(complete),
                    unique_full=sum("partitions" in t for t in unique.values()),
                    excluded=dict(Counter(t["excluded"] for t in rows if "excluded" in t)))
    return unique, coverage


def align(indices, names):
    questions = set.intersection(*(set(indices[m]) for m in names))
    full = tests = 0
    widths = defaultdict(dict)
    for q in sorted(questions):
        task = {m: indices[m][q] for m in names}
        if not all("partitions" in t for t in task.values()):
            continue
        full += 1
        if len({t["test_hash"] for t in task.values()}) != 1:
            continue
        tests += 1
        if len({t["order"] for t in task.values()}) != 1:
            continue
        sizes = {t["m"] for t in task.values()}
        if len(sizes) != 1:
            raise ValueError("same ordered tests with different widths")
        widths[sizes.pop()][q] = task
    return widths, dict(unique_questions=len(questions), full=full, same_tests=tests,
                        same_order=sum(map(len, widths.values())))


def contrast(details, left, right):
    diffs = [item[left] - item[right] for item in details.values()]
    delta = mean(diffs) if diffs else None
    return dict(mean=delta, percentage_points=round(100 * float(delta), 6) if diffs else None,
                positive=sum(d > 0 for d in diffs), tied=diffs.count(0),
                negative=sum(d < 0 for d in diffs))


def summary(details, aligned, possible_masks, methods):
    rates = {k: mean(item[k] for item in details.values()) for k in methods} if details else None
    comparisons = (("actual", "removed"), ("inserted", "removed")) if methods == PRIMARY else (
        ("gini", "uniform"), ("gini", "learned"), ("gini", "oracle"))
    effects = {f"{a}_minus_{b}": contrast(details, a, b) for a, b in comparisons}
    masks = sum(t["masks"] for t in details.values())
    return dict(aligned=aligned, tasks=len(details), without_masks=aligned - len(details),
                possible_masks=possible_masks, masks=masks, excluded_masks=possible_masks - masks,
                rates=rates, effects=effects)


def primary_details(rows, width):
    report = common_support.analyze(rows)
    details = {}
    for q, task in rows.items():
        # Independently check every admitted mask against the full wrong behaviors.
        visible = [i for i in range(width)
                   if all(any(r[i] == 0 and any(r) for r in t["partitions"])
                          for t in task.values())]
        if visible:
            item = report["details"][q]
            exact = [m for m, t in task.items() if any(not any(r) for r in t["partitions"])]
            details[q] = dict(width=width, masks=len(visible), visible=visible, exact_sources=exact,
                              actual=item["observed"], **{k: item[k] for k in PRIMARY[1:]})
    if len(details) != report["tasks"] or sum(t["masks"] for t in details.values()) != report["masks"]:
        raise AssertionError("common mask eligibility mismatch")
    return details


def paired_details(rows, names):
    a, b = names
    pairs = [(q, task[a], task[b]) for q, task in rows.items()]
    return position_study.analysis(pairs, 1)["details"]


def analyze(indices, names=MODELS):
    primary = names == MODELS
    methods = PRIMARY if primary else DIRECTIONAL
    widths, alignment = align(indices, names)
    by_width, tasks = {}, {}
    for m, rows in sorted(widths.items()):
        items = primary_details(rows, m) if primary else paired_details(rows, names)
        by_width[str(m)] = summary(items, len(rows), m * len(rows), methods)
        if tasks.keys() & items.keys():
            raise AssertionError("question counted at several widths")
        tasks.update(items)
    possible = sum(m * len(rows) for m, rows in widths.items())
    result = dict(alignment=alignment, by_width=by_width,
                  overall=summary(tasks, alignment["same_order"], possible, methods))
    if primary:
        result["details"] = tasks
        result["tasks_by_number_of_exact_sources"] = dict(
            Counter(str(len(t["exact_sources"])) for t in tasks.values()))
    return result


def run():
    if sha256(DESIGN.read_bytes()).hexdigest() not in (DESIGN_SHA256, UNDATED_DESIGN_SHA256):
        raise ValueError("replication design changed")
    panels = reduction.load()
    indices, coverage = {}, {}
    for m, rows in panels.items():
        indices[m], coverage[m] = index(rows)
    primary = analyze(indices)
    directions = {f"{a}_to_{b}": analyze(indices, (a, b)) for a, b in permutations(MODELS, 2)}
    return dict(dataset="Codeforces", revision=reduction.src.cf.REV, run=0, visible=1,
                full_lists_only=True, weighting="equal tasks", design_sha256=DESIGN_SHA256,
                anonymous_design_sha256=UNDATED_DESIGN_SHA256,
                inventory_sha256=reduction.INVENTORY_SHA256, reductions=reduction.REDUCTIONS,
                seed_chunks_verified=len(reduction.src.cf.EXPECTED),
                coverage=coverage, primary=primary, post_hoc_directions=directions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare the full offline report byte for byte")
    check = parser.parse_args().check
    report = run()
    data = (json.dumps(report, default=str, indent=2, sort_keys=True) + "\n").encode()
    if check:
        if OUT.read_bytes() != data:
            raise ValueError("Codeforces replay differs from saved report")
    else:
        reduction.save(OUT, data)
    primary = report["primary"]
    print("Width aligned tasks masks actual-removed(pp) inserted-removed(pp)")
    for width, row in [*primary["by_width"].items(), ("all", primary["overall"])]:
        print(width, row["aligned"], row["tasks"], row["masks"],
              *(v["percentage_points"] for v in row["effects"].values()))


if __name__ == "__main__":
    main()
