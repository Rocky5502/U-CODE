"""Check sensitivity to the eight-test prefix selection on fully recorded tasks.

Each ordered model pair has its own matches and eligible masks. A complete
record covers all listed tests, including tasks with exactly eight tests.
Individual programs can still be rejected. Keep the full record count and
count duplicate questions before filtering, even among excluded records.

Matched counts require a unique exact question, the full test fingerprint,
the ordered test digest and the same width. With one visible test, n counts
tasks with at least one mask retaining a source voter and a wrong target.
Widths count tasks at each stage. Rates and Gini minus uniform are fractions
of one. Undefined results are null in JSON and blank in CSV, including the
single task deletion range when fewer than two tasks contribute.

The order digest covers every listed input and answer for widths 3 through 8.
Alignment assumes the recorded executions follow that order. This conditional
comparison cannot recover performance on unrecorded tests.
"""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import io
from itertools import permutations
import json
from statistics import mean

from scripts import benchmark_extension as study
from scripts import benchmark_order as audit
from scripts import check_position_study as check
from scripts import position_study as position
from scripts.swap_sensitivity import summarize


OUT = position.OUT.with_name("strict_sweep.json")
VISIBLE = 1


def index_panel(rows, originals=None):
    """Restore sparse anchors in release order and index unique full records."""
    from scripts import model_sweep

    tasks = originals if originals is not None else [row["data"] for row in rows]
    counts = Counter(task["task_hash"] for task in tasks)
    complete, index = [], {}
    for row, task in zip(rows, tasks, strict=True):
        question = task["task_hash"]
        if originals is not None and row["data"] != {"task_hash": question}:
            raise ValueError("anchor question mismatch")
        if "partitions" not in task:
            continue
        model_sweep.validate_record(task, row)
        complete.append(task)
        if counts[question] == 1:
            key = (question, task["test_hash"], row["order"], task["m"])
            index[key] = task
    return index, dict(records=len(rows), complete=model_sweep.cohort(complete),
                       unique_complete=len(index), ambiguous_complete=len(complete) - len(index))


def load():
    """Reuse the release checks, then reopen only the files bound to that audit."""
    from scripts import model_import, model_sweep

    # load() checks the full inventories but its returned index is prefix-only.
    report = model_sweep.load()[1].copy()
    integrity = report.pop("integrity")
    panels = {name: {} for name in study.src.SIZES}
    report["panels"] = {name: {} for name in panels}
    for model in model_import.MODELS:
        path = model_import.ROOT / (model + ".json")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != report["digests"][path.name]:
            raise ValueError(f"digest mismatch for {path.name}")
        datasets = json.loads(raw)["datasets"]
        anchors = study.load(model) if model in audit.MODELS else {}
        for name in panels:
            index, stats = index_panel(datasets[name], anchors.get(name))
            expected = integrity[name][model]
            if any(stats[k] != expected[k] for k in ("records", "complete")):
                raise ValueError(f"strict counts differ for {model} {name}")
            panels[name][model] = index
            report["panels"][name][model] = stats
    return panels, report


def task_rates(source, target):
    """Check eligibility and both rewards independently at the native width."""
    if any("prefix" in t or "excluded" in t or "partitions" not in t or not 3 <= t["m"] <= 8
           for t in (source, target)):
        raise ValueError("expected complete records of width 3 through 8")
    independent = {shown: (mask.rate(mask.natural), mask.rate(mask.hits))
                   for shown, mask in check.masks(source, target, VISIBLE)}
    rates = {}
    for shown, policies, rewards in position.masks(source, target, VISIBLE):
        if shown in rates:
            raise ValueError("duplicate visible mask")
        rates[shown] = (mean(rewards[j] for j in policies["gini"]), mean(rewards.values()))
    if rates != independent:
        raise ValueError("eligible masks or rewards disagree")
    if rates:
        gini, uniform = zip(*rates.values())
        return dict(width=source["m"], masks=len(rates), gini=mean(gini), uniform=mean(uniform))


def analysis(pairs):
    """Average over eligible masks within a question, then equally over questions."""
    seen, details = set(), {}
    matched_widths = Counter()
    for question, source, target in pairs:
        if question in seen:
            raise ValueError("duplicate question")
        seen.add(question)
        matched_widths[str(source["m"])] += 1
        rates = task_rates(source, target)
        if rates:
            details[question] = rates

    tasks = details.values()
    n = len(details)
    widths = Counter(str(t["width"]) for t in tasks)
    masks = sum(t["masks"] for t in tasks)
    possible = sum(int(width) * count for width, count in matched_widths.items())
    gini = mean(t["gini"] for t in tasks) if n else None
    uniform = mean(t["uniform"] for t in tasks) if n else None
    gain = summarize([t["gini"] - t["uniform"] for t in tasks]) if n else None
    if gain and (gain["macro_mean"] != gini - uniform
                 or sum(gain[k] for k in ("positive", "tied", "negative")) != n):
        raise ValueError("inconsistent paired effects")
    return dict(visible=VISIBLE, matched=len(seen), matched_widths=dict(matched_widths),
                without_masks=len(seen) - n, n=n, widths=dict(widths), masks=masks,
                possible_masks=possible, excluded_masks=possible - masks, gini=gini,
                uniform=uniform, gain=gain, details=details)


def run():
    from scripts.model_import import MODELS

    panels, report = load()
    report["strict"] = {}
    for dataset, models in panels.items():
        directions = report["strict"][dataset] = {}
        for source, target in permutations(MODELS, 2):
            left, right = models[source], models[target]
            keys = sorted(left.keys() & right.keys())
            result = analysis((key[0], left[key], right[key]) for key in keys)
            group = "original" if {source, target} == set(audit.MODELS) else "new"
            directions[f"{source}_to_{target}"] = dict(result, source=source, target=target,
                                                       group=group)
    return report


def histogram(widths):
    return json.dumps(widths, sort_keys=True, separators=(",", ":"))


def rows(report):
    """One exact row per direction. Undefined estimates are blank in CSV."""
    for dataset, directions in sorted(report["strict"].items()):
        for direction, result in sorted(directions.items()):
            row = dict(dataset=dataset, direction=direction, group=result["group"],
                       visible=result["visible"])
            for side in ("source", "target"):
                panel = report["panels"][dataset][result[side]]
                row[side + "_records"] = panel["records"]
                row[side + "_complete"] = panel["complete"]["records"]
                row[side + "_widths"] = histogram(panel["complete"]["widths"])
                row[side + "_unique"] = panel["unique_complete"]
            gain = result["gain"] or {}
            bounds = gain.get("leave_one_task_out_mean") or {}
            yield dict(row, matched=result["matched"],
                       matched_widths=histogram(result["matched_widths"]),
                       without_masks=result["without_masks"], n=result["n"],
                       widths=histogram(result["widths"]), masks=result["masks"],
                       possible_masks=result["possible_masks"],
                       excluded_masks=result["excluded_masks"], gini=result["gini"],
                       uniform=result["uniform"], gini_minus_uniform=gain.get("macro_mean"),
                       positive=gain.get("positive"), tied=gain.get("tied"),
                       negative=gain.get("negative"), loo_min=bounds.get("min"),
                       loo_max=bounds.get("max"))


def write(report, check_only=False):
    lines = list(rows(report))
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(lines[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(lines)
    exact = json.dumps(report, sort_keys=True, default=str, separators=(",", ":")) + "\n"
    for path, content in ((OUT, exact), (OUT.with_suffix(".csv"), buf.getvalue())):
        if check_only:
            if not path.is_file() or path.read_bytes() != content.encode():
                raise ValueError(f"missing or different strict report {path.name}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode())
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare both reports byte for byte")
    args = parser.parse_args(argv)
    lines = write(run(), args.check)
    columns = ("dataset", "direction", "matched", "n", "masks", "gini_minus_uniform",
               "positive", "tied", "negative", "loo_min", "loo_max")
    print(*columns)
    for row in lines:
        print(*("NA" if row[k] is None else row[k] for k in columns))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise SystemExit(f"Strict sweep failed: {error}") from error
