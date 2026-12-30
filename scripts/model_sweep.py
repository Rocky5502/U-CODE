"""Replay the five-model study offline on matched eight-position prefixes."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
from hashlib import sha256
import io
from itertools import permutations
import json
from math import comb

from scripts import benchmark_extension as study
from scripts import benchmark_order as audit
from scripts import check_position_study as check
from scripts import import_benchmarks as src
from scripts import model_import
from scripts import position_study as position
from scripts import transfer_benchmarks as transfer


OUT = position.OUT.with_name("model_sweep.json")
MODELS = model_import.MODELS
VISIBLE = (1, 3)
WORKERS = range(1, 9)
# Canonical encoding of the five ordered source lists in the design release.
SOURCES_SHA256 = "d229d4666aff2db27f6aed7b5e6636dc262220fefc4c515c03a21ddcf5d2d818"


def validate_matrix(matrix, width):
    rows, rejected = matrix["partitions"], matrix["rejected"]
    if (type(matrix["m"]) is not int or matrix["m"] != width
            or type(matrix["attempted"]) is not int or matrix["attempted"] != 16
            or not isinstance(rows, list) or not isinstance(rejected, dict)
            or rejected.keys() - {"invalid_flag", "missing_or_error", "flag_disagreement"}
            or any(type(n) is not int or n < 0 for n in rejected.values())
            or len(rows) + sum(rejected.values()) != 16
            or any(not isinstance(row, list) or len(row) != width
                   or any(type(x) is not int or not 0 <= x <= 16 for x in row)
                   for row in rows)):
        raise ValueError("invalid partition matrix or row accounting")


def validate_exposure(flags, width):
    if not isinstance(flags, dict) or flags.keys() != {"examples", "pairs", "prompt", "question"}:
        raise ValueError("invalid exposure fields")
    for indices in flags.values():
        if indices is not None and (
                not isinstance(indices, list)
                or any(type(i) is not int or not 0 <= i < width for i in indices)
                or indices != sorted(set(indices))):
            raise ValueError("invalid exposure indices")
    examples, pairs = flags["examples"], flags["pairs"]
    if ((examples is None) != (pairs is None)
            or pairs is not None and not set(pairs).issubset(examples)):
        raise ValueError("inconsistent example exposure")


def validate_record(task, row):
    if (not check.fingerprint(task["task_hash"]) or not check.fingerprint(task["normalized"])
            or "test_hash" in task and not check.fingerprint(task["test_hash"])
            or type(task["m"]) is not int or task["m"] < 0
            or type(task["attempted"]) is not int or task["attempted"] < 0):
        raise ValueError("invalid task metadata")
    if "prefix" in task:
        if (task.get("excluded") != "unequal_lengths" or "partitions" in task
                or task["m"] <= 8 or task["attempted"] != 16 or task["widths"] != [8]):
            raise ValueError("invalid prefix admission")
        matrix, width = task["prefix"], 8
    elif "partitions" in task:
        matrix, width = task, task["m"]
        if "excluded" in task or not 3 <= width <= 8 or task["widths"] != [width]:
            raise ValueError("invalid complete record")
    else:
        if (task.get("excluded") not in {"schema", "duplicate_inputs", "fewer_than_three",
                                         "unequal_lengths"} or row.keys() != {"data"}):
            raise ValueError("invalid excluded record")
        return
    if ("excluded" in matrix or not check.fingerprint(task.get("test_hash"))
            or row.keys() != {"data", "order", "exposure"} or not check.fingerprint(row["order"])):
        raise ValueError("invalid test set or ordered test fingerprint")
    validate_matrix(matrix, width)
    validate_exposure(row["exposure"], width)


def cohort(matrices):
    rejected = Counter()
    for matrix in matrices:
        rejected.update(matrix["rejected"])
    return dict(records=len(matrices), widths=dict(Counter(str(t["m"]) for t in matrices)),
                retained_rows=sum(len(t["partitions"]) for t in matrices),
                empty=sum(not t["partitions"] for t in matrices), rejected=dict(rejected))


def index_panel(rows, originals=None, orders=None):
    """Rehydrate an anchor in release order, then index unique questions only."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty panel")
    if originals is not None and (len(rows) != len(originals) or len(rows) != len(orders)):
        raise ValueError("anchor length mismatch")
    tasks, keys = [], []
    complete, prefixes = [], []
    excluded = Counter()
    for i, row in enumerate(rows):
        task = row["data"]
        if originals is not None:
            if task != {"task_hash": originals[i]["task_hash"]}:
                raise ValueError("anchor question mismatch")
            task = originals[i]
            # The original order table only covers the prefix arm.
            if "prefix" in task and row.get("order") != orders[i]:
                raise ValueError("anchor prefix order mismatch")
        validate_record(task, row)
        if "prefix" in task:
            prefixes.append(task["prefix"])
            task = dict(task, prefix=dict(task["prefix"], exposure=row["exposure"]))
        elif "partitions" in task:
            complete.append(task)
        else:
            excluded[task["excluded"]] += 1
        tasks.append(task)
        keys.append(row.get("order"))

    # The original matcher counts duplicates across *all* records, even exclusions.
    index = transfer.indexed(tasks, keys)
    integrity = dict(records=len(rows), complete=cohort(complete), prefix=cohort(prefixes),
                     excluded=dict(excluded), unique_prefix=len(index),
                     ambiguous_prefix=len(prefixes) - len(index))
    return index, integrity


def identities(tasks):
    """Ordered inventory includes duplicate questions and records outside the prefix arm."""
    return [(t["task_hash"], t.get("test_hash")) for t in tasks]


def load():
    """Verify the locked files before exposing any of the matched pairs."""
    root = model_import.ROOT
    digests = json.loads((root / "digests.json").read_bytes())
    check.check_keys(digests, (m + ".json" for m in MODELS), "digests.json")
    manifests = {model: model_import.manifest(model) for model in MODELS}
    if sha256(src.encode(manifests)).hexdigest() != SOURCES_SHA256:
        raise ValueError("unexpected model sources")
    orders = audit.load()
    anchors = {model: study.load(model) for model in audit.MODELS}
    reference = {name: identities(tasks) for name, tasks in anchors["Seed"].items()}
    panels = {name: {} for name in src.SIZES}
    integrity = {name: {} for name in src.SIZES}
    for model, files in manifests.items():
        filename = model + ".json"
        raw = (root / filename).read_bytes()
        if sha256(raw).hexdigest() != digests[filename]:
            raise ValueError(f"digest mismatch for {filename}")
        doc = json.loads(raw)
        if (doc["model"] != model or doc["revision"] != src.cf.REV
                or doc["sources_sha256"] != sha256(src.encode(files)).hexdigest()):
            raise ValueError(f"source mismatch for {filename}")
        check.check_keys(doc["datasets"], src.SIZES, filename)
        if model in anchors:
            for meta, old in zip(files, src.sources(model), strict=True):
                path = src.path_for(old["dataset"], old["chunk"], model)
                if meta["path"] != path or any(meta[k] != old[k] for k in ("sha256", "size")):
                    raise ValueError(f"original source mismatch for {model}")
        for name in src.SIZES:
            try:
                rows = doc["datasets"][name]
                original = anchors[model][name] if model in anchors else None
                tasks = original if original is not None else (row["data"] for row in rows)
                expected=reference[name]
                if model=='ReasonFlux' and name=='LiveCodeBench':
                    # Release chunk 7 has 48 complete objects and a zero-filled suffix.
                    expected=expected[:398]+expected[400:]
                if identities(tasks) != expected:
                    raise ValueError("question or full test inventory differs from original reduction")
                panels[name][model], integrity[name][model] = index_panel(
                    rows, original, orders[model][name] if model in anchors else None)
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                raise ValueError(f"invalid {model} {name} panel: {error}") from error
    return panels, dict(revision=src.cf.REV, digests=digests, sources_sha256=SOURCES_SHA256,
                        integrity=integrity)


def _sets(panels):
    for dataset, models in panels.items():
        for source, target in permutations(MODELS, 2):
            left, right = models[source], models[target]
            # Keys contain the exact question, full test multiset and ordered prefix.
            pairs = [(key[0], left[key], right[key]) for key in sorted(left.keys() & right.keys())]
            yield dataset, source, target, pairs


def sets():
    """Yield (dataset, source_model, target_model, [(question, source, target), ...]).

    Each side is the original prefix matrix plus its own exposure dictionary.
    Exposure is passed through for the separate screen and never affects this score.
    """
    panels, _ = load()
    yield from _sets(panels)


def alignment(models, source, target):
    left, right = models[source], models[target]
    questions = len({k[0] for k in left} & {k[0] for k in right})
    tests = len({k[:2] for k in left} & {k[:2] for k in right})
    return dict(source=source, target=target,
                group="original" if {source, target} == set(audit.MODELS) else "new",
                source_prefix=len(left), target_prefix=len(right),
                same_question=questions, same_tests=tests, matched=len(left.keys() & right.keys()))


def score(job):
    dataset, source, target, pairs = job
    frames = {}
    for k in VISIBLE:
        frame = position.analysis(pairs, k)
        independent = check.recompute(pairs, k)
        # Check every problem, fitted action and deletion bound before compaction.
        check.check_frame(independent, json.loads(json.dumps(frame, default=str)),
                          f"{dataset}.{source}_to_{target}.{k}")
        del frame["details"], frame["oracle_actions"]
        frame["without_masks"] = len(pairs) - frame["tasks"]
        frame["excluded_masks"] = len(pairs) * comb(8, k) - frame["masks"]
        frames[str(k)] = frame
    return dataset, source, target, frames


def run(workers=1):
    if type(workers) is not int or workers not in WORKERS:
        raise ValueError("workers must be between 1 and 8")
    panels, report = load()
    jobs = _sets(panels)
    if workers == 1:
        results = map(score, jobs)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(score, jobs))
    report["alignment"] = {}
    report["prefix"] = {}
    for name, source, target, frames in results:
        direction = f"{source}_to_{target}"
        report["alignment"].setdefault(name, {})[direction] = alignment(panels[name], source, target)
        report["prefix"].setdefault(name, {})[direction] = frames
    return report


def rows(report):
    for row in position.rows(report["prefix"]):
        dataset, direction, k = row["dataset"], row["direction"], row["visible"]
        frame = report["prefix"][dataset][direction][k]
        yield dict(row, frame="prefix", **report["alignment"][dataset][direction],
                   without_masks=frame["without_masks"], excluded_masks=frame["excluded_masks"])


def write(report, check_only=False):
    lines = list(rows(report))
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(lines[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(lines)
    exact = json.dumps(report, default=str, sort_keys=True, separators=(",", ":")) + "\n"
    for path, content in ((OUT, exact), (OUT.with_suffix(".csv"), buf.getvalue())):
        if check_only:
            if path.read_bytes() != content.encode():
                raise ValueError(f"replay differs from {path.name}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode())
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare both reports byte for byte")
    parser.add_argument("--workers", type=int, choices=WORKERS, default=1,
                        help="number of local scoring processes (default 1)")
    args = parser.parse_args(argv)
    try:
        lines = write(run(args.workers), args.check)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(1, f"Model sweep failed: {exc}\n")
    columns = ("dataset", "group", "direction", "visible", "matched", "tasks", "masks",
               "gini_minus_oracle_pp", "refitted_loo_min_pp", "refitted_loo_max_pp")
    print(*columns)
    for row in lines:
        print(*(row[k] for k in columns))


if __name__ == "__main__":
    main()
