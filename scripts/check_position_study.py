"""Check natural (Gini), uniform, optimal and held-out position policies offline."""

import argparse
from collections import Counter, defaultdict
from fractions import Fraction
from hashlib import sha256
from itertools import accumulate, combinations
import json
from pathlib import Path
from statistics import mean
from typing import NamedTuple


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "benchmark_extension"
REPORT = ROOT / "dist" / "study" / "position_study.json"
REVISION = "0e7ad9d91c40694dd156e464f38aa7d3ace83735"
SHARDS = {"CodeContests": 5, "LiveCodeBench": 11}
MODELS = {"Seed": ".", "DeepSeek": "deepseek"}
VISIBLE = (1, 3)
RATES = ("gini", "uniform", "oracle", "learned")


def winners(scores):
    best = max(scores.values())
    return [j for j, value in scores.items() if value == best]


class Mask(NamedTuple):
    natural: list[int]
    hits: dict[int, int]
    targets: int

    def rate(self, choices):
        return Fraction(sum(self.hits[j] for j in choices), self.targets * len(choices))


def distinct_rows(task):
    rows = set()
    for row in task["partitions"]:
        if len(row) != task["m"] or any(type(x) is not int or x < 0 for x in row):
            raise ValueError("invalid partition row")
        rows.add(tuple(row))
    return rows


def masks(source, target, visible):
    """Keep the original indices. Every survivor agrees on the visible columns."""
    width = source["m"]
    if (type(width) is not int or type(target["m"]) is not int
            or width != target["m"] or width < visible + 2):
        raise ValueError("expected aligned tests with at least two hidden positions")
    left, right = distinct_rows(source), distinct_rows(target)
    right.discard((0,) * width)
    for shown in combinations(range(width), visible):
        voters = [r for r in left if not any(r[i] for i in shown)]
        wrong = [r for r in right if not any(r[i] for i in shown)]
        if not voters or not wrong:
            continue
        hidden = [j for j in range(width) if j not in shown]
        # Each disagreeing unordered pair contributes the same amount to Gini.
        splits = {j: sum(a[j] != b[j] for a, b in combinations(voters, 2)) for j in hidden}
        hits = {j: sum(r[j] != 0 for r in wrong) for j in hidden}
        yield shown, Mask(winners(splits), hits, len(wrong))


def fit(group, counts):
    """Fit one visible set. A problem splits one unit over its masks and targets."""
    full = {}
    folds = {q: {} for q in group}
    for j in next(iter(group.values())).hits:
        column = [Fraction(row.hits[j], counts[q] * row.targets) for q, row in group.items()]
        # Combine the problems strictly before and after each held-out problem.
        # A mask seen only in the held-out problem gives zero for every action.
        before = list(accumulate(column, initial=0))
        after = list(accumulate(reversed(column), initial=0))
        full[j] = before[-1]
        for i, q in enumerate(group):
            folds[q][j] = before[i] + after[len(group) - i - 1]
    return full, folds


def recompute(pairs, visible):
    """Score an iterable of (unique problem ID, source, target) for any model pair.

    Each side supplies m and partitions, with zero denoting a passing answer.
    All problems share a test width. The report calls natural voting "gini",
    the in-sample optimum "oracle" and the leave-one-task-out policy "learned".
    """
    if type(visible) is not int or visible < 1:
        raise ValueError("expected a positive visible count")
    groups = defaultdict(dict)
    counts = Counter()
    seen = set()
    width = None
    for q, source, target in pairs:
        if q in seen:
            raise ValueError("duplicate problem ID")
        seen.add(q)
        if width is not None and width != source["m"]:
            raise ValueError("inconsistent test widths across problems")
        width = source["m"]
        for shown, row in masks(source, target, visible):
            groups[shown][q] = row
            counts[q] += 1

    actions = {}
    scores = {q: {name: [] for name in RATES} for q in counts}
    refitted = Counter()
    for shown, group in groups.items():
        full, folds = fit(group, counts)
        optimal = winners(full)
        actions[",".join(map(str, shown))] = optimal
        for q, row in group.items():
            scores[q]["gini"].append(row.rate(row.natural))
            scores[q]["uniform"].append(row.rate(row.hits))
            scores[q]["oracle"].append(row.rate(optimal))
            scores[q]["learned"].append(row.rate(winners(folds[q])))
        # A position-only policy can optimize each visible set independently.
        # Removing a problem that lacks this mask leaves its optimum unchanged.
        for q in counts:
            refitted[q] += max(folds.get(q, full).values())

    details = {q: dict(masks=counts[q], **{k: mean(v) for k, v in results.items()})
               for q, results in scores.items()}
    rates = {k: mean(d[k] for d in details.values()) if details else None for k in RATES}
    bounds = None
    if len(details) > 1:
        natural = sum(d["gini"] for d in details.values())
        gaps = [(natural - d["gini"] - refitted[q]) / (len(details) - 1)
                for q, d in details.items()]
        bounds = dict(min=min(gaps), max=max(gaps))
    return dict(tasks=len(details), masks=sum(counts.values()), rates=rates, details=details,
                oracle_actions=actions, refitted_deletion_range=bounds)


def ordered_pairs(first, second):
    """Match (task, order fingerprint) records, excluding ambiguous question IDs."""
    def index(records):
        by_id = defaultdict(list)
        for task, order in records:
            by_id[task["task_hash"]].append((task, order))
        result = {}
        for q, occurrences in by_id.items():
            if len(occurrences) == 1:
                task, order = occurrences[0]
                if order and task.get("test_hash") and "partitions" in task.get("prefix", {}):
                    result[q, task["test_hash"], order] = task["prefix"]
        return result

    left, right = index(first), index(second)
    return [(key[0], left[key], right[key]) for key in sorted(left.keys() & right.keys())]


def fingerprint(value):
    return (isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value))


def load_model(directory, model, orders):
    sources = json.loads((directory / "sources.json").read_bytes())
    digests = json.loads((directory / "digests.json").read_bytes())
    expected = [(name, i) for name, count in SHARDS.items() for i in range(count)]
    files = [f"{name}_{i:02d}.json" for name, i in expected]
    if (sources["revision"] != REVISION or set(digests) != set(files)
            or set(orders) != set(files)
            or [(s["dataset"], s["chunk"]) for s in sources["files"]] != expected):
        raise ValueError(f"incomplete or incorrect release for {model}")
    records = {dataset: [] for dataset in SHARDS}
    for filename, source in zip(files, sources["files"], strict=True):
        payload = (directory / filename).read_bytes()
        order = orders[filename]
        if (source.get("model", "Seed") != model or order["source"] != source
                or sha256(payload).hexdigest() != digests[filename]
                or order["partition_sha256"] != digests[filename]):
            raise ValueError(f"order or reduction mismatch for {model} {filename}")
        shard = json.loads(payload)
        if shard["revision"] != REVISION or shard["source"] != source or not shard["tasks"]:
            raise ValueError(f"incorrect or empty shard for {model} {filename}")
        for task, key in zip(shard["tasks"], order["keys"], strict=True):
            prefix = task.get("prefix")
            valid_order = fingerprint(key) if "prefix" in task else key is None
            if not fingerprint(task["task_hash"]) or not valid_order:
                raise ValueError(f"invalid question or order key in {model} {filename}")
            if prefix is not None and "excluded" not in prefix:
                if (not fingerprint(task.get("test_hash")) or prefix["m"] != 8
                        or prefix["attempted"] != 16
                        or len(prefix["partitions"]) + sum(prefix["rejected"].values()) != 16):
                    raise ValueError(f"invalid prefix in {model} {filename}")
            records[source["dataset"]].append((task, key))
    return records


def stored_pairs(directory=DATA):
    table = json.loads((directory / "test_order.json").read_bytes())
    if table["revision"] != REVISION or set(table["files"]) != set(MODELS):
        raise ValueError("incorrect test order revision or models")
    seed, deepseek = (load_model(directory / subdir, name, table["files"][name])
                      for name, subdir in MODELS.items())
    for dataset in SHARDS:
        pairs = ordered_pairs(seed[dataset], deepseek[dataset])
        yield dataset, "Seed_to_DeepSeek", pairs
        yield dataset, "DeepSeek_to_Seed", [(q, b, a) for q, a, b in pairs]


def check_keys(actual, expected, path):
    if not isinstance(actual, dict) or actual.keys() != set(expected):
        raise ValueError(f"unexpected or missing keys at {path}")


def check_frame(computed, reported, path="position"):
    """Compare exact values and types, allowing other policies in the study."""
    def check_fields(expected, actual, context):
        for name, value in expected.items():
            if not isinstance(actual, dict) or name not in actual:
                raise ValueError(f"missing field at {context}.{name}")
            calculated = json.dumps(value, default=str, sort_keys=True)
            stored = json.dumps(actual[name], sort_keys=True)
            if stored != calculated:
                raise ValueError(f"mismatch at {context}.{name}, computed {calculated}, stored {stored}")

    fields = ("tasks", "masks", "refitted_deletion_range")
    check_fields({name: computed[name] for name in fields}, reported, path)
    check_fields(computed["rates"], reported["rates"], f"{path}.rates")
    for name in ("details", "oracle_actions"):
        check_keys(reported[name], computed[name], f"{path}.{name}")
    check_fields(computed["oracle_actions"], reported["oracle_actions"], f"{path}.oracle_actions")
    for q, detail in computed["details"].items():
        check_fields(detail, reported["details"][q], f"{path}.details.{q}")


def verify(report, directory=DATA):
    check_keys(report, SHARDS, "datasets")
    for dataset, directions in report.items():
        check_keys(directions, ("Seed_to_DeepSeek", "DeepSeek_to_Seed"), dataset)
        for direction, frames in directions.items():
            check_keys(frames, map(str, VISIBLE), f"{dataset}.{direction}")
    results = {}
    for dataset, direction, pairs in stored_pairs(directory):
        for visible in VISIBLE:
            computed = recompute(pairs, visible)
            check_frame(computed, report[dataset][direction][str(visible)],
                        f"{dataset}.{direction}.{visible}")
            results[dataset, direction, visible] = computed
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args(argv)
    try:
        results = verify(json.loads(args.report.read_bytes()), args.data_dir)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        parser.exit(1, f"Position check failed: {exc}\n")
    for (dataset, direction, visible), frame in results.items():
        print(dataset, direction, f"visible={visible}", f"tasks={frame['tasks']}",
              f"masks={frame['masks']}", *(f"{k}={v}" for k, v in frame["rates"].items()))
    print(f"Verified {len(results)} position study cases exactly.")


if __name__ == "__main__":
    main()
