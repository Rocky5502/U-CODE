"""Build the supplement's two audit tables from four saved JSON reports.

Run python3 -B -m scripts.audit_tables [--check] from the project root.
"""

import argparse
from fractions import Fraction
import json
from pathlib import Path


STUDY = Path(__file__).resolve().parents[1] / "dist" / "study"
OUT = STUDY / "audit_tables.tex"
COHORTS = (
    ("Codeforces", "Codeforces"),
    ("CodeContests_Seed", "CC Seed"),
    ("CodeContests_DeepSeek", "CC DeepSeek"),
    ("LiveCodeBench_Seed", "LCB Seed"),
    ("LiveCodeBench_DeepSeek", "LCB DeepSeek"),
    ("HumanEval_expressions", "HumanEval"),
)
DATASETS = (("CodeContests", "CC"), ("LiveCodeBench", "LCB"))
DIRECTIONS = (("Seed_to_DeepSeek", r"S$\to$D"), ("DeepSeek_to_Seed", r"D$\to$S"))


def read(name):
    return json.loads((STUDY / f"{name}.json").read_text(encoding="utf-8"))


def pp(value):
    """Round once, to the nearest hundredth of a percentage point."""
    units = round(Fraction(value) * 10000)
    whole, decimal = divmod(abs(units), 100)
    return ("$-$" if units < 0 else "") + f"{whole}.{decimal:02d}"


def intervention(row, arm):
    """For insertion, averaging the common-member score over j scores V."""
    cells = []
    changes = []
    for target in ("common_member", "held_out"):
        rates = row["rates"][target]
        change = Fraction(rates[arm]) - Fraction(rates["original"])
        stats = row["effects"][target][arm]
        if change != Fraction(stats["macro_mean"]):
            raise ValueError(f"inconsistent {target} {arm} effect")
        if sum(stats[k] for k in ("positive", "tied", "negative")) != row["tasks"]:
            raise ValueError(f"inconsistent {target} {arm} task count")
        cells.append(f"{pp(change)} ({stats['negative']})")
        changes.append(change)
    gap = changes[0] - changes[1]
    if gap != Fraction(row["effects"]["member_minus_held_out"][arm]["macro_mean"]):
        raise ValueError(f"inconsistent {arm} gap")
    return *cells, pp(gap)


def matched_rows(groups):
    for key, label in COHORTS:
        # The expression control reports only the unrestricted analysis.
        widths = ("all",) if key == "HumanEval_expressions" else ("all", "wider")
        for width in widths:
            row = groups[key][width]
            if row["min_width"] != (2 if width == "all" else 3):
                raise ValueError(f"unexpected width for {key} {width}")
            counts = f"{row['tasks']}/{row['masks']}/{row['choices']}"
            yield (label, r"$\ge 2$" if width == "all" else r"$\ge 3$", counts,
                   *intervention(row, "insertion"), *intervention(row, "replacement"))


def counts(row):
    return f"{row['tasks']}/{row['masks']}"


def gain_cell(row, rule="natural"):
    gain = Fraction(row[rule]) - Fraction(row["uniform"])
    expected = row["gain"] if rule == "gini" else row["gain"]["macro_mean"]
    if gain != Fraction(expected):
        raise ValueError(f"inconsistent {rule} gain")
    return f"{pp(gain)} ({counts(row)})"


def replay_rows(blind, coverage, eligibility):
    for dataset, label in DATASETS:
        reports = blind[dataset], coverage[dataset], eligibility[dataset]
        if len({report["matched"] for report in reports}) != 1:
            raise ValueError(f"matched counts disagree for {dataset}")
        for direction, arrow in DIRECTIONS:
            replay, audit, scopes = (r["directions"][direction] for r in reports)
            opened = scopes["nonempty"]
            empty = audit["coverage"]["empty_source"]
            fallback = audit["comparisons"]["uniform_fallback"]
            if any(replay[k] != opened[k] for k in ("tasks", "masks", "natural", "uniform")):
                raise ValueError(f"open cohorts disagree for {dataset} {direction}")
            if replay["masks"] + empty["masks"] != fallback["masks"]:
                raise ValueError(f"fallback masks disagree for {dataset} {direction}")
            repeated = Fraction(replay["repeated"])
            gain = repeated - Fraction(replay["uniform"])
            delta = repeated - Fraction(replay["natural"])
            if (gain != Fraction(replay["repeated_gain"]["macro_mean"])
                    or delta != Fraction(replay["repeated_minus_natural"]["macro_mean"])):
                raise ValueError(f"duplicate effects disagree for {dataset} {direction}")
            yield (label, arrow, gain_cell(opened),
                   f"{replay['masks_with_duplicates']}/{replay['changed_choices']}",
                   f"{pp(gain)} ({pp(delta)})", counts(empty), gain_cell(fallback, "gini"),
                   gain_cell(scopes["exact_absent"]), gain_cell(scopes["no_exact_2plus_disjoint"]))


def macro(name, rows):
    lines = [r"\newcommand{\data" + name + "}{%"]
    for row in rows:
        if len(row) != 9:
            raise ValueError(f"expected nine columns in {name}")
        lines.append(" & ".join(row) + r" \\")
    return "\n".join([*lines, "}\n"])


def render():
    matched = matched_rows(read("matched_interventions")["groups"])
    replay = replay_rows(read("blind_replay")["datasets"], read("coverage_audit"),
                         read("eligibility_study"))
    return macro("AuditMatched", matched) + "\n" + macro("AuditReplay", replay)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the tables without writing")
    args = parser.parse_args()
    raw = render().encode("ascii")
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != raw:
            raise SystemExit(f"Missing or stale {OUT.name}")
        print(f"Verified {OUT.name}")
    else:
        OUT.write_bytes(raw)
        print(f"Wrote {OUT.name}")


if __name__ == "__main__":
    main()
