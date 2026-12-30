"""Draw the paired task contrasts from the exact mask-level report."""
import argparse
from fractions import Fraction
import json
from pathlib import Path
from statistics import mean


def effects(report):
    pairs = []
    for task in report["tasks"]:
        if task["panels"]:
            pairs.append(tuple(100 * mean(Fraction(p[name]) - Fraction(p["uniform"])
                                          for p in task["panels"])
                               for name in ("absent", "present")))
    return sorted(pairs)


def draw(report, output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    pairs = effects(report)
    with plt.rc_context({"font.size": 8, "pdf.fonttype": 42, "svg.fonttype": "none",
                         "svg.hashsalt": "task_effects"}):
        fig, ax = plt.subplots(figsize=(5.25, 2.27))
        fig.subplots_adjust(left=.11, right=.99, top=.78, bottom=.23)
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, pad=3)
        ax.set(xticks=[1, 5, 10, 15, 20, 25, 30, len(pairs)], xlim=(.2, len(pairs)+.8),
               yticks=range(-20, 61, 20), ylim=(-22, 64), ylabel="Gain over uniform (pp)",
               xlabel="Task rank by gain without the reference")
        ax.grid(axis='y', color='#d1d9dd', linewidth=.6, linestyle=':')
        ax.axhline(0, color='#657887', lw=.8)
        x = range(1, len(pairs)+1)
        below, above = zip(*pairs)
        ax.vlines(x, [float(y) for y in below], [float(y) for y in above],
                  color="#8297a6", linewidth=.85)
        ax.plot(x, above, 's', color='#b44700', ms=4.6, label='Reference added')
        ax.plot(x, below, 'o', color='#006fa6', ms=3.4, label='Reference absent')
        handles, labels = ax.get_legend_handles_labels()
        fig.legend(handles[::-1], labels[::-1], loc='upper center', ncol=2, frameon=False,
                   handlelength=1, columnspacing=2)
        output.parent.mkdir(parents=True, exist_ok=True)
        for ext in ('.pdf', '.svg'):
            fig.savefig(output.with_suffix(ext), metadata={"CreationDate" if ext=='.pdf' else "Date":None})
        plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1] / 'data/literal_control/report.json'
    draw(json.loads(source.read_text()), args.output)
