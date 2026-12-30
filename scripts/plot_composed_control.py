"""Plot the exact query-budget comparison from the composed mutation control."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:
    matplotlib = None
    plt = None

DEFAULT_INPUT = Path("dist/figures/composed_control_data.json")


def build_figure(data: dict, destination: Path) -> None:
    rows = data.get("query_results_by_budget")
    if not isinstance(rows, list) or len(rows) != 14:
        raise ValueError("expected the 14-budget composed control report")
    budgets = [row["budget"] for row in rows]
    uniform = [row["uniform_expected_detection_rate_pooled"] for row in rows]
    greedy = [row["greedy_detection_rate_pooled"] for row in rows]
    if budgets != list(range(1, 15)) or any(v is None for v in uniform + greedy):
        raise ValueError("invalid or incomplete detection-rate series")
    if matplotlib is None:
        raise RuntimeError("matplotlib is required to render this figure")
    plt.rcParams.update({
        "font.family": "Arial",
        "font.size": 8,
        "svg.fonttype": "none",
        "pdf.fonttype": 42,
        "axes.edgecolor": "#161616",
        "axes.linewidth": 0.7,
    })
    figure, axis = plt.subplots(figsize=(5.2, 2.42), constrained_layout=True)
    axis.plot(budgets, uniform, color="#0072B2", marker="o", markersize=3.0,
              linewidth=1.5, label="Uniform random")
    axis.plot(budgets, greedy, color="#D55E00", marker="s", markersize=3.0,
              linewidth=1.5, label="Greedy disagreement")
    axis.set_xlim(1, 14)
    axis.set_ylim(0, 1.04)
    axis.set_xticks([1, 2, 4, 6, 8, 10, 12, 14])
    axis.set_yticks([0, .2, .4, .6, .8, 1.0])
    axis.set_xlabel("Additional queries")
    axis.set_ylabel("Fraction of wrong behaviors detected")
    axis.grid(axis="y", color="#d6d6d6", linewidth=0.55)
    axis.set_axisbelow(True)
    axis.legend(frameon=False, loc="lower right", fontsize=7.4)
    destination.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(destination, format=destination.suffix.lstrip("."),
                   metadata={"Title": "Detection by query budget"})
    plt.close(figure)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output-dir", type=Path, default=Path("dist/figures"))
    args = parser.parse_args(argv)
    data = json.loads(args.input.read_text(encoding="utf-8"))
    for suffix in ("pdf", "svg"):
        destination = args.output_dir / f"composed_query_detection.{suffix}"
        build_figure(data, destination)
        print(f"Wrote {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
