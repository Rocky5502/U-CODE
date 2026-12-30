"""Plot the paired reference-insertion experiment from exact rational rates."""
import argparse
from fractions import Fraction
import json
from pathlib import Path


def build_figure(data, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    styles = {"font.family": "sans-serif", "font.size": 8.5, "pdf.fonttype": 42,
              "font.sans-serif": ["Arial", "Liberation Sans", "DejaVu Sans"],
              "svg.fonttype": "none", "svg.hashsalt": "inclusion"}
    with plt.rc_context(styles):
        fig, axes = plt.subplots(1, 2, figsize=(5.25, 2.25), sharey=True)
        fig.subplots_adjust(left=.18, right=.99, bottom=.24, top=.73, wspace=.12)
        for ax, name, label in zip(axes, ("binary", "mutation"), ("Binary census", "Composed mutants")):
            record = data[name]
            ax.set_title(label, fontweight="bold", pad=7, fontsize=9)
            ax.set(xlim=(20, 80), ylim=(-.5, 2.5), xticks=[20, 40, 60, 80])
            ax.set_yticks([2, 1, 0], ["Max Gini", "Guarded", "Uniform"])
            ax.spines[:].set_visible(False)
            ax.grid(axis="x", linestyle=":", color="#c4cbd0", linewidth=.65)
            ax.tick_params(length=0, pad=3)
            for y, prefix in ((2, ""), (1, "guarded_")):
                a = 100 * float(Fraction(record[prefix + "absent"]))
                b = 100 * float(Fraction(record[prefix + "present"]))
                ax.plot([a, b], [y, y], color="#8594a0", linewidth=1.25, zorder=2)
                for x, color, marker, side, legend in (
                    (a, "#006fa6", "o", -1, "Reference absent"),
                    (b, "#b44700", "s", 1, "Reference added"),
                ):
                    ax.plot(x, y, marker=marker, ms=5, linestyle="none", color=color,
                            label=legend if y == 2 else None, zorder=3)
                    ax.annotate(f"{x:.1f}", (x, y), (5 * side, 0), textcoords="offset points",
                                va="center", ha="right" if side < 0 else "left", color=color)
            u = 100 * float(Fraction(record["uniform"]))
            ax.plot(u, 0, "D", color="#374651", ms=4.5, label="Unchanged")
            ax.annotate(f"{u:.1f}", (u, 0), (6, 0), textcoords="offset points", va="center")
        fig.legend(*axes[0].get_legend_handles_labels(), ncol=3, loc="upper center",
                   frameon=False, handlelength=.95, columnspacing=1.5)
        fig.text(.56, .025, "Wrong behaviors detected by one query (%)", ha="center")
        path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path, metadata={"CreationDate": None} if path.suffix == ".pdf" else {"Date": None})
        plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    data = json.loads(args.data.read_text())
    for extension in (".pdf", ".svg"):
        build_figure(data, args.data.with_suffix(extension))


if __name__ == "__main__":
    main()
