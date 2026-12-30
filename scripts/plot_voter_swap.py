"""Plot fixed-width paired gains with left-out-task sensitivity."""
from fractions import Fraction
from pathlib import Path
import argparse
import json
from scripts import swap_sensitivity


def render(report, output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    groups = swap_sensitivity.analyze(report)['groups']
    names = [('external','Codeforces'),('public_assertions','HumanEval'),('mutants','Mutants')]
    with plt.rc_context({'font.size':8.3,'pdf.fonttype':42,'svg.fonttype':'none','svg.hashsalt':'swap'}):
        fig,ax = plt.subplots(figsize=(5.25,2.5))
        fig.subplots_adjust(left=.245,right=.97,top=.81,bottom=.23)
        ax.set(xlim=(-1,23),xticks=[0,5,10,15,20],ylim=(-.55,2.55),
               xlabel='Gain from replacing a wrong voter (percentage points)')
        ax.set_yticks([2,1,0],[f"{title} ({groups[name]['eligible']})" for name,title in names])
        ax.tick_params(length=0,pad=4)
        ax.spines[:].set_visible(False)
        ax.grid(axis='x',linestyle=':',color='#a8b5bd',lw=.7)
        for i,(name,_) in enumerate(names):
            for key,marker,col,offset,label in (
                    ('common_member_gain','o','#006999',.16,'Remaining voters'),
                    ('nonvoter_gain','s','#a74300',-.16,'Held-out behavior')):
                row = groups[name][key]
                y = 2-i+offset
                a,b = [100*float(Fraction(row['leave_one_task_out_mean'][x])) for x in ('min','max')]
                val = 100*float(row['macro_mean'])
                ax.plot([a,b],[y,y],lw=1.5,color=col)
                ax.plot(val,y,marker=marker,ms=5,color=col,label=label if not i else None)
                ax.text(b+.6,y,f'{val:.2f}',color=col,va='center')
        fig.legend(loc='upper center',frameon=False,ncol=2,handlelength=.95)
        for ext in ('.pdf','.svg'):
            fig.savefig(output.with_suffix(ext),metadata={"CreationDate" if ext=='.pdf' else "Date":None})
        plt.close(fig)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    render(json.loads(args.report.read_text()),args.output)
