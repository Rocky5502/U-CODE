"""Plot paired reference-vote effects and an other-problem insertion placebo.

Run python -m scripts.plot_mechanism after replaying the study.
Teal circles represent CodeContests and rust squares represent LiveCodeBench.
Each point is a mean change in wrong-target detection across equally weighted
tasks. The "95% paired task bootstrap interval" spans the 2.5th to 97.5th
percentiles of the bootstrap means, with the five models held fixed.

Removed drops the exact source vote. Observed uses the original ballot and
inserted adds one exact vote to removed. For the placebo, both query choices
come from a donor matched on dataset, test count, visible index and ordered
model pair. Score each choice on the original targets and average uniformly
over eligible other problems. Only the placebo mean is shown, since the
bootstrap covers the two same-problem comparisons.
"""

import argparse
from fractions import Fraction
import json
from pathlib import Path


BASE = Path(__file__).resolve().parents[1]
SOURCE = BASE / "dist" / "study"
FIG = BASE / "dist" / "figures"
INK, GRAY, GRID = "#182F40", "#566B78", "#D5DEDF"
DATASETS = (
    ("CodeContests", "CC", "o", "#006965"),
    ("LiveCodeBench", "LCB", "s", "#A43419"),
)
ROWS = (
    ("Observed votes", "Observed − removed"),
    ("Direct insertion", "Inserted − removed"),
    ("Other-problem placebo", "Inserted − removed"),
)


def estimates(paired, donor):
    """Return (mean, limits) in percentage points in display order."""
    if (paired["task_effects_pp"].keys() != donor["details"].keys()
            or paired["masks"] != donor["masks"]):
        raise ValueError("Paired and placebo reports must cover the same tasks and masks")
    for key in ("observed_minus_removed", "inserted_minus_removed"):
        effect = paired["effects"][key]
        yield effect["mean_pp"], effect["bootstrap_95_pp"]
    # Only the placebo report stores rates as exact fractions of one.
    gain = donor["effects"]["placebo_inserted_minus_removed"]["mean"]
    yield float(100 * Fraction(gain)), None


def mechanism():
    import matplotlib.pyplot as plt
    from matplotlib.legend_handler import HandlerLine2D
    from matplotlib.lines import Line2D

    paired = json.loads((SOURCE / "task_uncertainty.json").read_bytes())["datasets"]
    placebo = json.loads((SOURCE / "placebo_study.json").read_bytes())
    fig, ax = plt.subplots(figsize=(5.45, 2.60))
    fig.subplots_adjust(left=.295, right=.98, top=.86, bottom=.19)
    ax.set(xlim=(-2, 21), ylim=(-.5, 2.5), xticks=range(0, 20, 4), yticks=[])
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0, pad=3)
    ax.grid(axis="x", color=GRID, lw=.45)
    ax.set_axisbelow(True)
    ax.axvline(0, color=GRAY, lw=.9)
    ax.set_xlabel("Change in wrong-target detection (percentage points)", labelpad=4)
    label_x = -.407
    for i, (title, contrast) in enumerate(ROWS):
        y = 2 - i
        ax.text(label_x, y + .13, title, transform=ax.get_yaxis_transform(),
                va="center", weight="bold", fontsize=8.2)
        ax.text(label_x, y - .13, contrast, transform=ax.get_yaxis_transform(),
                va="center", color=GRAY, fontsize=7.8)
        if i:
            ax.axhline(y + .5, xmin=label_x, color=GRID, lw=.5, clip_on=False)

    handles = []
    for (name, short, marker, color), offset in zip(DATASETS, (.17, -.17)):
        data = paired[name]
        label = f"{short} ({data['tasks']} tasks)"
        handles.append(Line2D([], [], marker=marker, color=color, ls="none",
                              ms=5.2, label=label))
        for i, (mean, limits) in enumerate(estimates(data, placebo[name])):
            y = 2 - i + offset
            if limits is not None:
                ax.hlines(y, *limits, color=color, lw=1.4)
                ax.vlines(limits, y - .065, y + .065, color=color, lw=1.0)
            ax.plot(mean, y, marker, ms=6, color=color, markeredgecolor="white",
                    markeredgewidth=.65, zorder=3)
            ax.annotate(f"{mean:+.2f}".replace("-", "−"), (limits[1] if limits else mean, y),
                        xytext=(5, 0), textcoords="offset points", va="center", color=color,
                        bbox=dict(facecolor="white", edgecolor="none", pad=.55))

    whisker = Line2D([], [], color=GRAY, lw=1.2, marker="|", ms=5,
                     label="95% paired task bootstrap interval")
    fig.legend(handles=[*handles, whisker], loc="upper center", frameon=False, ncol=3,
               handlelength=2.2, handletextpad=.35, columnspacing=1.7,
               handler_map={whisker: HandlerLine2D(numpoints=2)})
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=FIG, help="Output directory")
    args = parser.parse_args()
    import matplotlib as mpl
    mpl.use("Agg")
    import matplotlib.pyplot as plt

    args.output.mkdir(parents=True, exist_ok=True)
    with plt.rc_context({"font.family": "DejaVu Sans", "font.size": 8, "pdf.fonttype": 42,
                         "svg.fonttype": "none", "svg.hashsalt": "mechanism",
                         "text.color": INK, "axes.labelcolor": INK, "xtick.color": INK}):
        fig = mechanism()
        fig.savefig(args.output / "mechanism.pdf", metadata={"CreationDate": None, "ModDate": None})
        fig.savefig(args.output / "mechanism.svg", metadata={"Date": None})
        plt.close(fig)
        print("mechanism")


if __name__ == "__main__":
    main()
