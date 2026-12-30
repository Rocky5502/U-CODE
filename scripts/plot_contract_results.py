#!/usr/bin/env python3
"""Render fixed-width contract vectors using only local aggregate counts.

With a previously generated manifest::

    python scripts/plot_contract_results.py --from-manifest dist/figures/plot_data.json

From the original three aggregate audit outputs::

    python scripts/plot_contract_results.py

Both modes write the same SVG/PDF figures and canonical plot_data.json. No
network access, raw provider records, credentials, or paper sources are used.
See docs/FRAMEWORK_QUICKSTART.md for the public replay.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import Any

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.text import Text
except ImportError:  # Optional publication dependency
    matplotlib = None
    plt = None
    Text = None

INPUTS = {
    "pilot_audit": Path("dist/pilot-audit.json"),
    "pilot_smt": Path("dist/pilot-smt.json"),
    "query_rotations": Path("dist/rotations.json"),
}
WIDTH_PT = 380
ATTRITION_HEIGHT_PT = 314
STRESS_HEIGHT_PT = 358
SCHEMA_VERSION = 1
# Okabe-Ito colors. Policy names also appear directly beside every bar.
COLORS = {
    "blue": "#0072B2", "orange": "#E69F00", "green": "#009E73",
    "vermillion": "#D55E00", "purple": "#CC79A7", "ink": "#20252B",
    "muted": "#505962", "track": "#E7EAED", "not_run": "#B9C0C8",
}
PANEL_SPECS = (
    ("Rotating", "rotating_k1"), ("Complementary", "complementary_k1"),
    ("Shared error", "shared_error_k1"), ("Unanimous error", "unanimous_error_k1"),
)
POLICY_SPECS = (
    ("Fixed", "fixed", COLORS["blue"], "realized"),
    ("Uniform", "uniform", COLORS["orange"], "exact_expectation"),
    ("Greedy", "detected", COLORS["vermillion"], "realized"),
    ("Guarded", "guarded_expected", COLORS["green"], "exact_expectation"),
)
# Legacy manifests used these labels for the same estimands.
LEGACY_KINDS = {"Fixed": "fixed", "Uniform": "uniform", "Greedy": "observed", "Guarded": "expected"}
BASE_COUNTS = (
    "assigned", "provider_errors", "parse_errors", "reference_matches", "reference_mismatches",
    "contracts_per_request", "not_run_contract_checks", "unsat_checks", "sat_checks",
    "unknown_checks", "validated_counterexamples",
)


def _read_json(path: Path) -> dict[str, Any]:
    def reject_nonfinite(value):
        raise ValueError(f"Nonfinite JSON number {value} in {path}")
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream, parse_constant=reject_nonfinite)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _count(value, label: str, *, positive: bool = False) -> int:
    if type(value) is not int or value < (1 if positive else 0):
        raise ValueError(f"{label} must be a {'positive' if positive else 'nonnegative'} integer")
    return value


def normalize_plot_data(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate counts and reconstruct the manifest using a fixed allowlist.

    Only count/provenance fields are retained. Paths recorded in a manifest
    are descriptive metadata and are never followed. Optional derived rates
    and totals are checked against counts instead of being trusted as inputs.
    """
    if type(payload.get("schema_version", SCHEMA_VERSION)) is not int or payload.get(
        "schema_version", SCHEMA_VERSION
    ) != SCHEMA_VERSION:
        raise ValueError("Unsupported plot manifest schema_version")
    source = payload.get("attrition")
    if not isinstance(source, dict):
        raise ValueError("Manifest needs an attrition object")
    attrition = {key: _count(source.get(key), f"attrition.{key}") for key in BASE_COUNTS}
    n = _count(attrition["assigned"], "attrition.assigned", positive=True)
    if attrition["contracts_per_request"] != 2:
        raise ValueError("This study requires two contract variants per request")
    parseable = attrition["reference_matches"] + attrition["reference_mismatches"]
    if n != attrition["provider_errors"] + attrition["parse_errors"] + parseable:
        raise ValueError("Pilot request outcomes do not partition assigned requests")
    potential = 2 * n
    executed = attrition["unsat_checks"] + attrition["sat_checks"] + attrition["unknown_checks"]
    if potential != executed + attrition["not_run_contract_checks"]:
        raise ValueError("Solver statuses do not partition all potential checks")
    if executed != 2 * parseable:
        raise ValueError("Two-variant contract-check counts disagree with request attrition")
    if attrition["validated_counterexamples"] != attrition["sat_checks"]:
        raise ValueError("SAT count differs from validated counterexample count")
    derived = {"completed": n - attrition["provider_errors"], "parseable": parseable,
               "potential_contract_checks": potential, "executed_contract_checks": executed}
    for key, value in derived.items():
        if key in source and (type(source[key]) is not int or source[key] != value):
            raise ValueError(f"Inconsistent derived attrition count {key}")
    attrition.update(derived)

    sources = payload.get("stress_panels")
    if not isinstance(sources, list) or len(sources) != len(PANEL_SPECS):
        raise ValueError("Manifest needs exactly four stress_panels")
    if any(not isinstance(p, dict) for p in sources):
        raise ValueError("Every stress panel must be an object")
    by_name = {p.get("panel"): p for p in sources}
    if set(by_name) != {name for name, _key in PANEL_SPECS}:
        raise ValueError("Stress panel names must match the four registered controls")
    panels = []
    for name, source_key in PANEL_SPECS:
        panel = by_name[name]
        wrong = _count(panel.get("wrong_behaviors"), f"{name}.wrong_behaviors", positive=True)
        count = _count(panel.get("constructed_panels"), f"{name}.constructed_panels", positive=True)
        if "source_key" in panel and panel["source_key"] != source_key:
            raise ValueError(f"Unexpected source_key for {name}")
        rows = panel.get("policies")
        if not isinstance(rows, list) or len(rows) != len(POLICY_SPECS) or any(
            not isinstance(row, dict) for row in rows
        ):
            raise ValueError(f"{name} needs exactly four policy counts")
        by_policy = {row.get("policy"): row for row in rows}
        if set(by_policy) != {policy for policy, *_rest in POLICY_SPECS}:
            raise ValueError(f"Invalid or duplicate policies in {name}")
        policies = []
        for policy, _key, _color, kind in POLICY_SPECS:
            row = by_policy[policy]
            value = row.get("detections")
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= wrong:
                raise ValueError(f"Invalid detections for {name} / {policy}")
            if kind == "realized" and int(value) != value:
                raise ValueError(f"Realized detections must be integers for {name} / {policy}")
            value = int(value) if kind == "realized" else float(value)
            denominator = row.get("denominator_wrong_behaviors", wrong)
            if type(denominator) is not int or denominator != wrong:
                raise ValueError(f"Inconsistent denominator for {name} / {policy}")
            rate = value / wrong
            if "rate" in row and (type(row["rate"]) not in (int, float) or not math.isfinite(
                row["rate"]
            ) or not math.isclose(row["rate"], rate, rel_tol=1e-12, abs_tol=1e-15)):
                raise ValueError(f"Inconsistent derived rate for {name} / {policy}")
            if row.get("estimate_kind", kind) not in (kind, LEGACY_KINDS[policy]):
                raise ValueError(f"Unexpected estimate_kind for {name} / {policy}")
            policies.append({"policy": policy, "detections": value, "rate": rate,
                             "denominator_wrong_behaviors": wrong, "estimate_kind": kind})
        panels.append({"panel": name, "source_key": source_key, "constructed_panels": count,
                       "wrong_behaviors": wrong, "policies": policies})

    # Retain only the established three provenance records. Do not retain
    # arbitrary provider fields, supplied output paths, or machine-local paths.
    inputs = {}
    provenance = payload.get("inputs", {})
    if not isinstance(provenance, dict):
        raise ValueError("inputs provenance must be an object")
    for key, relpath in INPUTS.items():
        if key not in provenance:
            continue
        record = provenance[key]
        if not isinstance(record, dict) or record.get("path") != str(relpath):
            raise ValueError(f"Unexpected aggregate provenance path for {key}")
        digest = record.get("sha256")
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"Invalid aggregate SHA-256 for {key}")
        inputs[key] = {"path": str(relpath), "sha256": digest}
    return {
        "schema_version": SCHEMA_VERSION,
        "study_scope": "local first-party pilot and constructed finite-domain controls",
        "attrition": attrition, "stress_panels": panels, "inputs": inputs,
        "interpretation": {
            "request_pipeline": "Provider failures, parse failures, reference mismatches and matches partition assigned requests.",
            "contract_checks": "Two contract variants per request. No candidate means no executed check.",
            "stress_rates": "Correlated constructed controls. Uniform and guarded are exact expectations. No inferential intervals.",
        },
    }


def load_plot_manifest(path: Path) -> dict[str, Any]:
    """Read only this aggregate manifest, without consulting original audits."""
    return normalize_plot_data(_read_json(path))


def collect_plot_data(repo_root: Path) -> dict[str, Any]:
    """Read only the original three local aggregate JSON outputs."""
    paths = {name: repo_root / relpath for name, relpath in INPUTS.items()}
    missing = [str(path) for path in paths.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError("Missing aggregate input(s): " + ", ".join(missing) +
                                ". Use --from-manifest for offline regeneration without dist/.")
    pilot = _read_json(paths["pilot_audit"])["total"]
    smt = _read_json(paths["pilot_smt"])["summary"]
    rotations = _read_json(paths["query_rotations"])
    counts = smt["smt_counts"]
    payload = {
        "attrition": {
            "assigned": pilot["assigned"], "provider_errors": pilot["provider_error"],
            "parse_errors": pilot["parse_error"], "reference_matches": pilot["proved"],
            "reference_mismatches": pilot["counterexample"], "contracts_per_request": 2,
            "potential_contract_checks": smt["checks"], "not_run_contract_checks": counts["not_run"],
            "unsat_checks": counts["unsat"], "sat_checks": counts["sat"],
            "unknown_checks": counts["unknown"], "validated_counterexamples": smt["validated_counterexamples"],
        },
        "stress_panels": [
            {"panel": name, "constructed_panels": rotations[key]["panels"],
             "wrong_behaviors": rotations[key]["wrong"], "policies": [
                 {"policy": policy, "detections": rotations[key][value_key]}
                 for policy, value_key, _color, _kind in POLICY_SPECS
             ]}
            for name, key in PANEL_SPECS
        ],
        "inputs": {key: {"path": str(INPUTS[key]), "sha256": _sha256(path)}
                   for key, path in paths.items()},
    }
    return normalize_plot_data(payload)


def _require_matplotlib() -> None:
    if matplotlib is None or plt is None:
        raise RuntimeError("Install the optional plotting dependencies from requirements-figures.txt.")


def _configure_matplotlib() -> None:
    _require_matplotlib()
    matplotlib.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 7.5, "axes.titlesize": 8.5,
        "axes.labelsize": 7.5, "xtick.labelsize": 7, "ytick.labelsize": 7.5,
        "text.color": COLORS["ink"], "axes.labelcolor": COLORS["ink"],
        "xtick.color": COLORS["muted"], "ytick.color": COLORS["ink"],
        "axes.edgecolor": "#C9CED4", "axes.linewidth": 0.5,
        # Outline SVG glyphs so viewing requires no installed fonts.
        "svg.fonttype": "path", "svg.hashsalt": "ucode-contract-plots-v2",
        "pdf.fonttype": 42, "ps.fonttype": 42,
        "savefig.facecolor": "white", "figure.facecolor": "white",
        "savefig.bbox": None, "text.usetex": False,
    })


def _figure(height: int):
    return plt.figure(figsize=(WIDTH_PT / 72, height / 72), dpi=144)


def _text(fig, x, y, text, **kwargs):
    """Place text using PDF points from the lower left of the fixed canvas."""
    height = fig.get_figheight() * 72
    return fig.text(x / WIDTH_PT, y / height, text, **kwargs)


def _axes(fig, left, bottom, width, height):
    canvas_height = fig.get_figheight() * 72
    return fig.add_axes([left / WIDTH_PT, bottom / canvas_height, width / WIDTH_PT, height / canvas_height])


def _style_axes(ax):
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.tick_params(axis="both", length=0, pad=4)
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#DDE1E5", linewidth=0.45)


def _validate_canvas(fig) -> None:
    """Fail before export if any visible text extends beyond the fixed canvas."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    bounds = fig.bbox
    for artist in fig.findobj(match=Text):
        if not artist.get_visible() or not artist.get_text().strip():
            continue
        # Matplotlib also creates unused tick labels outside the visible axis.
        if artist.axes is not None and artist in artist.axes.get_xticklabels():
            if not artist.axes.get_xlim()[0] <= artist.get_position()[0] <= artist.axes.get_xlim()[1]:
                continue
        box = artist.get_window_extent(renderer)
        if box.x0 < -0.5 or box.y0 < -0.5 or box.x1 > bounds.x1 + 0.5 or box.y1 > bounds.y1 + 0.5:
            raise ValueError(f"Text exceeds the {WIDTH_PT} pt figure canvas: {artist.get_text()!r}")


def _save_vector_pair(fig, stem: Path) -> list[str]:
    _validate_canvas(fig)
    stem.parent.mkdir(parents=True, exist_ok=True)
    # Never use bbox_inches='tight'. It changes the physical paper width.
    fig.savefig(stem.with_suffix(".svg"), format="svg", bbox_inches=None, metadata={"Date": None})
    fig.savefig(stem.with_suffix(".pdf"), format="pdf", bbox_inches=None,
                metadata={"Creator": "scripts/plot_contract_results.py", "CreationDate": None, "ModDate": None})
    return [str(stem.with_suffix(".svg")), str(stem.with_suffix(".pdf"))]


def draw_attrition(a: dict[str, int], output_stem: Path) -> list[str]:
    fig = _figure(ATTRITION_HEIGHT_PT)
    try:
        _text(fig, 10, 296, "Request-to-evidence attrition", fontsize=10, fontweight="bold")
        _text(fig, 10, 281, "Local first-party pilot · two contract variants per request", fontsize=7.5)
        _text(fig, 10, 258, "A  Request outcomes", fontsize=8.5, fontweight="bold")
        ax = _axes(fig, 106, 145, 264, 98)
        n = a["assigned"]
        values = [n, a["completed"], a["parseable"]]
        for yy, value in zip((3, 2, 1), values):
            ax.barh(yy, n, color=COLORS["track"], height=0.52)
            ax.barh(yy, value, color=COLORS["blue"], height=0.52)
            ax.text(value - n * 0.025, yy, f"{value}", va="center", ha="right",
                    fontsize=8, color="white", fontweight="bold")
        ax.barh(0, n, color=COLORS["track"], height=0.52)
        ax.barh(0, a["reference_matches"], color=COLORS["green"], height=0.52)
        ax.barh(0, a["reference_mismatches"], left=a["reference_matches"],
                color=COLORS["vermillion"], height=0.52)
        ax.text(a["reference_matches"] - n * 0.025, 0, f"{a['reference_matches']} match",
                va="center", ha="right", fontsize=7.5, color="white", fontweight="bold")
        labels = ["Assigned requests", f"Completed replies\n{a['provider_errors']} provider failures",
                  f"Parseable programs\n{a['parse_errors']} syntax/format failures",
                  f"Reference agreement\n{a['reference_mismatches']} mismatches"]
        ax.set_yticks([3, 2, 1, 0], labels)
        ax.set_xlim(0, n * 1.08)
        ax.set_ylim(-0.65, 3.55)
        ax.set_xticks([n * i / 4 for i in range(5)])
        ax.set_xlabel(f"Requests (N = {n} assigned)", labelpad=5)
        _style_axes(ax)

        _text(fig, 10, 101, "B  Contract-check evidence", fontsize=8.5, fontweight="bold")
        ax = _axes(fig, 106, 51, 264, 38)
        left = 0
        for key, color in (("unsat_checks", COLORS["blue"]), ("sat_checks", COLORS["orange"]),
                           ("unknown_checks", COLORS["purple"]), ("not_run_contract_checks", COLORS["not_run"])):
            ax.barh(0, a[key], left=left, height=0.43, color=color)
            left += a[key]
        unsat, sat, unknown, not_run = (a[k] for k in ("unsat_checks", "sat_checks", "unknown_checks", "not_run_contract_checks"))
        ax.text(unsat / 2, 0, f"{unsat} UNSAT", ha="center", va="center",
                color="white", fontsize=7.5, fontweight="bold")
        ax.text(left - not_run / 2, 0, f"{not_run} not run", ha="center", va="center", fontsize=7)
        ax.annotate(f"{sat} validated SAT counterexamples", xy=(unsat + sat / 2, 0.21),
                    xytext=(unsat + sat - 2, 0.67), ha="right", va="center", fontsize=7,
                    arrowprops={"arrowstyle": "-", "color": COLORS["muted"], "lw": 0.6})
        if unknown:
            ax.text(0, -0.58, f"{unknown} unknown", fontsize=7)
        ax.set_xlim(0, a["potential_contract_checks"] * 1.08)
        ax.set_ylim(-0.5, 0.9)
        ax.set_xticks([a["potential_contract_checks"] * i / 4 for i in range(5)])
        ax.set_yticks([0], ["Potential checks"])
        ax.set_xlabel(f"Checks (N = {a['potential_contract_checks']} potential, {a['executed_contract_checks']} executed)", labelpad=4)
        _style_axes(ax)
        _text(fig, 10, 8, "UNSAT concerns stated obligations. Reference agreement uses the first-party evaluator.",
              fontsize=7, color=COLORS["muted"])
        return _save_vector_pair(fig, output_stem)
    finally:
        plt.close(fig)


def draw_stress_panels(panels: list[dict[str, Any]], output_stem: Path) -> list[str]:
    fig = _figure(STRESS_HEIGHT_PT)
    try:
        _text(fig, 10, 340, "One-query error detection", fontsize=10, fontweight="bold")
        _text(fig, 10, 325, "Four constructed stress controls · rates normalized within each panel", fontsize=7.5)
        for index, panel in enumerate(panels):
            col, row = index % 2, index // 2
            x = 10 + 195 * col
            top = 295 - 121 * row
            _text(fig, x, top, f"{'ABCD'[index]}  {panel['panel']}", fontsize=8.5, fontweight="bold")
            _text(fig, x, top - 13, f"N = {panel['wrong_behaviors']:,} wrong behaviors", fontsize=7.2)
            ax = _axes(fig, x + 40, top - 98, 130, 73)
            for yy, row_data, spec in zip((3, 2, 1, 0), panel["policies"], POLICY_SPECS):
                rate = row_data["rate"]
                ax.barh(yy, 1, height=0.52, color=COLORS["track"])
                ax.barh(yy, rate, height=0.52, color=spec[2])
                inside = rate > 0.74
                ax.text(rate - 0.025 if inside else rate + 0.025, yy, f"{rate:.1%}", va="center",
                        ha="right" if inside else "left", fontsize=7.5,
                        color="white" if inside else COLORS["ink"], fontweight="bold" if inside else "normal")
            ax.set_xlim(-0.06, 1.06)
            ax.set_ylim(-0.65, 3.65)
            ax.set_yticks([3, 2, 1, 0], ["Fixed", "Uniform*", "Greedy", "Guarded*"])
            ax.set_xticks([0, 0.5, 1], ["0%", "50%", "100%"])
            _style_axes(ax)
        _text(fig, 190, 50, "Wrong behaviors detected (%)", ha="center", fontsize=7.5)
        _text(fig, 10, 33, "* Exact expectations. Fixed and greedy show realized detections.", fontsize=7, color=COLORS["muted"])
        counts = {p["constructed_panels"] for p in panels}
        scope = f"{next(iter(counts)):,} correlated rotations per control." if len(counts) == 1 else "Correlated constructed rotations."
        _text(fig, 10, 22, f"{scope} No inferential intervals.", fontsize=7, color=COLORS["muted"])
        _text(fig, 10, 11, "Greedy may abstain. Guarded uses uniform fallback at zero gain.", fontsize=7, color=COLORS["muted"])
        return _save_vector_pair(fig, output_stem)
    finally:
        plt.close(fig)


def build_figures(repo_root: Path, output_dir: Path, *, from_manifest: Path | None = None) -> dict[str, Any]:
    """Build from a self-contained manifest or the original aggregate audits."""
    data = load_plot_manifest(from_manifest) if from_manifest is not None else collect_plot_data(repo_root)
    _require_matplotlib()
    # Ignore local matplotlibrc files and caller style changes for all exports.
    with matplotlib.rc_context(rc=matplotlib.rcParamsDefault):
        _configure_matplotlib()
        outputs = draw_attrition(data["attrition"], output_dir / "request_to_evidence_attrition")
        outputs += draw_stress_panels(data["stress_panels"], output_dir / "normalized_error_detection")
    data["outputs"] = [Path(path).name for path in outputs]
    data["rendering"] = {"width_pt": WIDTH_PT, "attrition_height_pt": ATTRITION_HEIGHT_PT,
                         "stress_height_pt": STRESS_HEIGHT_PT, "matplotlib_version": matplotlib.__version__}
    manifest = output_dir / "plot_data.json"
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    return {**data, "manifest": str(manifest.resolve()),
            "output_paths": [str(Path(path).resolve()) for path in outputs]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1],
                        help="root for original audit files and the default output directory")
    parser.add_argument("--from-manifest", type=Path,
                        help="render offline from aggregate counts only, without reading dist/ or following provenance paths")
    parser.add_argument("--output-dir", type=Path, help="defaults to <repo-root>/dist/figures")
    args = parser.parse_args(argv)
    root = args.repo_root.expanduser().resolve()
    output = (args.output_dir or root / "dist/figures").expanduser().resolve()
    try:
        result = build_figures(root, output, from_manifest=args.from_manifest.expanduser().resolve() if args.from_manifest else None)
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps({"manifest": result["manifest"], "inputs": result["inputs"],
                      "outputs": result["output_paths"], "rendering": result["rendering"]}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
