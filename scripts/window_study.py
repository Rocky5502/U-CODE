"""Replay one-visible common support on subsets of the eight recorded tests.

Run python3 -B -m scripts.window_study [--check]. Window names and reported
positions are one-based. The base uses all eight tests on their own support.
Each window also scores all eight on exactly the reduced problem/visible masks.
Rates are fractions of one and effects are in percentage points.
"""

import argparse
import json
from statistics import mean

from scripts import common_support, model_sweep
from scripts.order_sensitivity import fit


OUT = common_support.OUT.with_name("window_study.json")
MODELS = model_sweep.MODELS
FULL = tuple(range(8))
WINDOWS = {f"omit_{i + 1}": FULL[:i] + FULL[i + 1:] for i in FULL}
WINDOWS.update({f"first_{n}": FULL[:n] for n in range(3, 8)})
VOTES = ("observed", "removed", "inserted")
CONTRASTS = (("inserted", "removed"), *((arm, "oracle") for arm in VOTES))


def frames(rows, positions):
    """Project before deduplication and exact classification. Keep original mask IDs."""
    tasks = {}
    for q, panels in rows.items():
        projected = {
            name: dict(m=len(positions), partitions=[
                tuple(row[j] for j in positions) for row in panel["partitions"]])
            for name, panel in panels.items()
        }
        masks = {}
        for local, original in enumerate(positions):
            frame = common_support.frame(projected, local)
            if frame is not None:
                masks[original] = frame
        if masks:
            tasks[q] = masks
    return tasks


def summarize(tasks):
    """Refit per target and visible index, with one unit of weight per problem."""
    counts = dict(tasks=len(tasks), masks=sum(map(len, tasks.values())))
    if not tasks:
        return dict(**counts, rates=None, effects_pp=None)
    fitted = {}
    for target in MODELS:
        rewards = {q: {i: frame[target]["reward"] for i, frame in masks.items()}
                   for q, masks in tasks.items()}
        fitted[target] = fit(rewards)

    details = {}
    for q, masks in tasks.items():
        scores = {arm: mean(item[arm] for frame in masks.values() for item in frame.values())
                  for arm in VOTES}
        scores["oracle"] = mean(fitted[t][q]["position"] for t in MODELS)
        details[q] = scores
    rates = {arm: mean(row[arm] for row in details.values()) for arm in (*VOTES, "oracle")}
    effects = {}
    for left, right in CONTRASTS:
        deltas = [row[left] - row[right] for row in details.values()]
        effects[left + "_minus_" + right] = dict(
            mean=100 * mean(deltas), positive=sum(x > 0 for x in deltas),
            tied=deltas.count(0), negative=sum(x < 0 for x in deltas))
    return dict(**counts, rates=rates, effects_pp=effects)


def responses(rows, base):
    """Count retained response rows once per model and base task, including copies."""
    total = first_six = later_failing = 0
    for q in base:
        for panel in rows[q].values():
            for row in panel["partitions"]:
                total += 1
                if not any(row[:6]):
                    first_six += 1
                    later_failing += any(row[6:])
    return dict(total=total, first_six_exact=first_six, later_failing=later_failing,
                eight_exact=first_six - later_failing)


def analyze(rows):
    for panels in rows.values():
        if set(panels) != set(MODELS):
            raise ValueError("expected all five models")
        for panel in panels.values():
            if panel["m"] != 8 or any(len(row) != 8 for row in panel["partitions"]):
                raise ValueError("expected eight positions")

    base = frames(rows, FULL)
    windows = {}
    for name, positions in WINDOWS.items():
        reduced = frames(rows, positions)
        # A wrong survivor inside the window is also wrong on all eight tests.
        # Index the original frames directly to retain all seven hidden choices.
        matched = {q: {i: base[q][i] for i in masks} for q, masks in reduced.items()}
        windows[name] = dict(positions=[i + 1 for i in positions],
                             reduced=summarize(reduced), eight_on_reduced_masks=summarize(matched))
    return dict(aligned=len(rows), base=summarize(base), responses=responses(rows, base),
                windows=windows)


def run():
    grouped = {}
    for dataset, source, target, pairs in model_sweep.sets():
        row = grouped.setdefault(dataset, {}).setdefault(source, {})
        if target in row:
            raise ValueError("duplicate direction")
        row[target] = pairs
    if set(grouped) != set(model_sweep.src.SIZES) or any(
            set(models) != set(MODELS) for models in grouped.values()):
        raise ValueError("expected both benchmarks with all five models")
    return {name: analyze(common_support.intersection(models)) for name, models in grouped.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare the report byte for byte")
    args = parser.parse_args(argv)
    payload = (json.dumps(run(), sort_keys=True, indent=2, default=str) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            parser.error("missing or stale window study report")
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(payload)
    print("Verified" if args.check else "Wrote", OUT)


if __name__ == "__main__":
    main()
