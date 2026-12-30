"""Compare one-source and four-source votes at two proposal budgets."""
import argparse
from fractions import Fraction as F
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "dist/study"
DATASETS = ("CodeContests", "LiveCodeBench")
TARGETS = ("Seed", "DeepSeek", "Qwen", "ReasonFlux", "AZR")
TEAL, RUST, INK = "#006D6A", "#9F421B", "#142E42"


def gains(full, limited):
    rows = {}
    for key in (*TARGETS, "Mean"):
        x, y = (d["targets"][key] if key in TARGETS else d["macro"]
                for d in (full, limited))
        for field in ("masks", "tasks", "wrong_survivors"):
            if x.get(field) != y.get(field):
                raise ValueError("mismatched target populations")
        base = F(x["rates"]["random_source"])
        if F(y["rates"]["random_source"]) != base:
            raise ValueError("mismatched single-source policies")
        rows[key] = tuple(100 * float(F(d["rates"]["consensus"]) - base)
                          for d in (y, x))
    return rows


def render(output):
    import matplotlib as mpl
    mpl.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    def report(name):
        return json.loads((SOURCE / (name + ".json")).read_bytes())["datasets"]

    full, limited = report("heldout_model"), report("proposal_budget")
    output.mkdir(parents=True, exist_ok=True)
    with plt.rc_context({"font.family": "sans-serif",
                         "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
                         "font.size": 8.5, "pdf.fonttype": 42, "svg.fonttype": "none",
                         "svg.hashsalt": "source-budget", "text.color": INK,
                         "xtick.color": INK, "ytick.color": INK, "axes.labelcolor": INK}):
        fig, axes = plt.subplots(1, 2, figsize=(5.42, 2.65), sharey=True)
        fig.subplots_adjust(left=.162, right=.966, bottom=.205, top=.769, wspace=.172)
        for ax, dataset in zip(axes, DATASETS):
            vals = gains(full[dataset]["primary"], limited[dataset]["primary"])
            ax.set_title(dataset, fontsize=9.4, fontweight="bold", color=INK, pad=6)
            ax.set(xlim=(-.45, 12.75), ylim=(-.67, 5.6), xticks=range(0, 13, 3),
                   yticks=list(range(5, -1, -1)), yticklabels=list(vals))
            for edge in ax.spines.values():
                edge.set_visible(False)
            ax.tick_params(length=0, pad=3)
            ax.axvline(0, color="#9CABB6", lw=.7)
            ax.grid(axis="x", ls=(0, (3, 3)), color="#C9D2D9", linewidth=.5)
            ax.axhline(.55, color="#BECBD1", lw=.65)
            for j, (small, large) in enumerate(vals.values()):
                y = 5-j
                ax.plot([small, large], [y, y], lw=1.2, color="#B7C4CB", zorder=1)
                for x, marker, color in [(small, "o", TEAL), (large, "s", RUST)]:
                    ax.plot(x, y, marker=marker, color=color, markersize=4.5)
                    if j == 5:
                        ax.annotate(f"{x:.2f}", (x, y), xytext=(5 if x < 4 else -5, 0),
                                    textcoords="offset points", va="center",
                                    ha="left" if x < 4 else "right",
                                    fontsize=8.1, color=color, fontweight="bold",
                                    bbox={"pad": .4, "facecolor": "white", "edgecolor": "none"})
        axes[0].get_yticklabels()[-1].set_fontweight("bold")
        fig.legend([Line2D([], [], ls="none", marker=m, color=c, markersize=5)
                    for m,c in [("o",TEAL),("s",RUST)]],
                   ["4 per source (16 total)", "16 per source (64 total)"],
                   loc="upper center", ncol=2, frameon=False, handletextpad=.4,
                   handlelength=1, columnspacing=2.0, bbox_to_anchor=(.54, .998))
        fig.text(.55, .032, "Detection gain over one source with 16 proposals (percentage points)",
                 fontsize=8.3, ha="center")
        for ext, meta in (("pdf", {"CreationDate": None, "ModDate": None}), ("svg", {"Date": None})):
            fig.savefig(output / ("proposal_budget." + ext), metadata=meta)
        plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/figures")
    render(parser.parse_args().output)
