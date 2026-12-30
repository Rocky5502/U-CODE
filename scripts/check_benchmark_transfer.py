"""Verify both cross-model transfer directions offline by enumerating vote pairs."""

from collections import Counter
from fractions import Fraction
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import re
from statistics import median


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "benchmark_extension"
REPORT = ROOT / "dist" / "study" / "benchmark_transfer.json"
REVISION = "0e7ad9d91c40694dd156e464f38aa7d3ace83735"
MODELS = {"Seed": ".", "DeepSeek": "deepseek"}
SHARDS = {"CodeContests": 5, "LiveCodeBench": 11}
SCOPES = ("all", "disjoint", "same_masks")
RATES = ("source_before", "source_after", "target_before", "target_after", "target_uniform")
COUNTS = ("masks", "replacements", "target_occurrences")
EFFECTS = ("source_gain", "target_gain", "gap")


def best_queries(votes, hidden):
    """At fixed width each unordered disagreeing pair contributes equally to Gini."""
    counts = {q: sum(a[q] != b[q] for a, b in combinations(votes, 2)) for q in hidden}
    peak = max(counts.values())
    return [q for q in hidden if counts[q] == peak]


def hits(group, queries):
    return Fraction(sum(row[q] != 0 for row in group for q in queries),
                    len(group) * len(queries))


def mean(values):
    return sum(values, Fraction()) / len(values)


def failures(row):
    return frozenset(i for i, value in enumerate(row) if value)


def masks(source, target):
    """Keep original column indices throughout, skipping the one visible query."""
    width = source["m"]
    if width != target["m"] or width < 3:
        raise ValueError("inconsistent test count")
    reference = (0,) * width
    left, right = (set(map(tuple, task["partitions"])) - {reference}
                   for task in (source, target))
    for visible in range(width):
        voters = [v for v in left if not v[visible]]
        targets = [t for t in right if not t[visible]]
        if len(voters) < 2 or not targets:
            continue
        known = {failures(v) for v in voters}
        novel = [t for t in targets if failures(t) not in known]
        hidden = [q for q in range(width) if q != visible]
        before = best_queries(voters, hidden)
        common_before, common_after, choices = [], [], []
        for removed in voters:
            common = [v for v in voters if v != removed]
            after = best_queries([*common, reference], hidden)
            common_before.append(hits(common, before))
            common_after.append(hits(common, after))
            choices.append(after)

        # Both target populations see the very same source-only choices.
        for scope, group in (("all", targets), ("disjoint", novel)):
            if not group:
                continue
            row = dict(masks=1, replacements=len(voters), target_occurrences=len(group),
                       source_before=mean(common_before), source_after=mean(common_after),
                       target_before=hits(group, before), target_uniform=hits(group, hidden),
                       target_after=mean([hits(group, qs) for qs in choices]))
            yield scope, row
            if scope == "all" and novel:
                yield "same_masks", row


def effects(values):
    if not values:
        return None
    total = sum(values)
    n = len(values)
    deleted = [(total - x) / (n - 1) for x in values] if n > 1 else []
    return dict(tasks=n, macro_mean=total / n, median=median(values),
                min=min(values), max=max(values), positive=sum(x > 0 for x in values),
                tied=values.count(0), negative=sum(x < 0 for x in values),
                leave_one_task_out_mean=dict(min=min(deleted), max=max(deleted)) if deleted else None)


def aggregate(rows):
    result = {k: sum(row[k] for row in rows) for k in COUNTS}
    for k in RATES:
        result[k] = mean([row[k] for row in rows]) if rows else None
    return result


def direction(keys, source, target):
    details = {scope: [] for scope in SCOPES}
    for key in keys:
        groups = {scope: [] for scope in SCOPES}
        for scope, row in masks(source[key], target[key]):
            groups[scope].append(row)
        for scope, rows in groups.items():
            if rows:
                task = aggregate(rows)
                task["question"] = key[0]
                for group in ("source", "target"):
                    task[group + "_gain"] = task[group + "_after"] - task[group + "_before"]
                task["gap"] = task["source_gain"] - task["target_gain"]
                details[scope].append(task)
    return {scope: dict(tasks=len(rows), details=rows, **aggregate(rows),
                        **{k: effects([r[k] for r in rows]) for k in EFFECTS})
            for scope, rows in details.items()}


def unique(records):
    # Count repeated questions even when only one occurrence has a usable prefix.
    counts = Counter(task["task_hash"] for task, order in records)
    return {(t["task_hash"], t["test_hash"], order): t["prefix"] for t, order in records
            if counts[t["task_hash"]] == 1 and t.get("test_hash") and order
            and "partitions" in t.get("prefix", {})}


def recompute(seed, deepseek):
    a, b = unique(seed), unique(deepseek)
    keys = sorted(a.keys() & b.keys())
    return dict(matched=len(keys), directions={
        "Seed_to_DeepSeek": direction(keys, a, b),
        "DeepSeek_to_Seed": direction(keys, b, a),
    })


def fingerprint(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def checked_records(payload, order, source):
    if order["source"] != source or sha256(payload).hexdigest() != order["partition_sha256"]:
        raise ValueError("order table does not match reduction")
    shard = json.loads(payload)
    if shard["revision"] != REVISION or shard["source"] != source or not shard["tasks"]:
        raise ValueError("incorrect or empty reduction")
    records = list(zip(shard["tasks"], order["keys"], strict=True))
    for task, key in records:
        if not fingerprint(task["task_hash"]):
            raise ValueError("invalid question fingerprint")
        if "prefix" not in task:
            if key is not None:
                raise ValueError("order outside prefix cohort")
            continue
        if not fingerprint(key):
            raise ValueError("missing or invalid order fingerprint")
        prefix = task["prefix"]
        if "excluded" in prefix:
            continue
        rows = prefix["partitions"]
        if (not fingerprint(task.get("test_hash")) or prefix["m"] != 8
                or prefix["attempted"] != 16 or len(rows) + sum(prefix["rejected"].values()) != 16
                or any(len(row) != 8 or any(type(x) is not int or not 0 <= x <= 16 for x in row)
                       for row in rows)):
            raise ValueError("invalid prefix reduction")
    return records


def load_model(model, orders):
    directory = DATA / MODELS[model]
    sources = json.loads((directory / "sources.json").read_bytes())
    digests = json.loads((directory / "digests.json").read_bytes())
    expected = [(dataset, i) for dataset, count in SHARDS.items() for i in range(count)]
    names = [f"{dataset}_{i:02d}.json" for dataset, i in expected]
    if (sources["revision"] != REVISION or set(orders) != set(names) or set(digests) != set(names)
            or [(s["dataset"], s["chunk"]) for s in sources["files"]] != expected):
        raise ValueError("incomplete benchmark files or incorrect revision")
    records = {dataset: [] for dataset in SHARDS}
    for name, source, (dataset, _) in zip(names, sources["files"], expected, strict=True):
        if source.get("model", "Seed") != model or digests[name] != orders[name]["partition_sha256"]:
            raise ValueError(f"incorrect model or digest in {model} {name}")
        payload = (directory / name).read_bytes()
        records[dataset].extend(checked_records(payload, orders[name], source))
    return records


def check_report(computed, reported, path):
    """Check every field, including task identities, numeric types and undefined effects."""
    if isinstance(computed, dict):
        if not isinstance(reported, dict) or computed.keys() != reported.keys():
            raise ValueError(f"unexpected fields at {path}")
        for name, value in computed.items():
            check_report(value, reported[name], f"{path}.{name}")
    elif isinstance(computed, list):
        if not isinstance(reported, list) or len(computed) != len(reported):
            raise ValueError(f"incorrect length at {path}")
        for i, value in enumerate(computed):
            check_report(value, reported[i], f"{path}[{i}]")
    else:
        if isinstance(computed, Fraction):
            computed = str(computed)
        if type(reported) is not type(computed) or computed != reported:
            raise ValueError(f"transfer mismatch at {path}")


def main():
    try:
        orders = json.loads((DATA / "test_order.json").read_bytes())
        report = json.loads(REPORT.read_bytes())
        if (orders["revision"] != REVISION or set(orders["files"]) != set(MODELS)
                or set(report) != set(SHARDS)):
            raise ValueError("incorrect revision, models or datasets")
        seed = load_model("Seed", orders["files"]["Seed"])
        deepseek = load_model("DeepSeek", orders["files"]["DeepSeek"])
        for dataset in SHARDS:
            computed = recompute(seed[dataset], deepseek[dataset])
            check_report(computed, report[dataset], dataset)
            print(dataset, computed["matched"], "matched questions. Both directions verified exactly.")
    except FileNotFoundError as exc:
        raise SystemExit(f"Missing offline file {Path(exc.filename).name}") from None
    except (OSError, KeyError, TypeError, AttributeError, UnicodeError, json.JSONDecodeError):
        raise SystemExit("Missing or malformed offline transfer data") from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
