"""Draw the matched interventions, position controls and paired model comparisons."""
from fractions import Fraction as F
import argparse
import json
import math
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
SOURCE=BASE/'dist'/'study'
FIG=BASE/'dist'/'figures'
SETS=('CodeContests','LiveCodeBench')
MODELS=('Seed','DeepSeek','Qwen','ReasonFlux','AZR')
CODES=('S','D','Q','R','A')
INK='#182F40'
TEAL='#006965'
RUST='#A43419'
GRID='#D5DEDF'
GRAY='#566B78'


def read(stem):
    return json.loads((SOURCE/(stem+'.json')).read_bytes())


def pp(value):
    return 100*float(F(value))


def linear(ax):
    ax.grid(axis='x',lw=.45,color=GRID)
    ax.set_axisbelow(True)
    ax.tick_params(length=0,pad=3)
    for spine in ax.spines.values():
        spine.set_visible(False)


def paired():
    import matplotlib.pyplot as plt
    groups=read('matched_interventions')['groups']
    order=['HumanEval_expressions','Codeforces','CodeContests_Seed','CodeContests_DeepSeek',
           'LiveCodeBench_Seed','LiveCodeBench_DeepSeek']
    labels=['HumanEval','Codeforces','CC, Seed','CC, DeepSeek','LCB, Seed','LCB, DeepSeek']
    fig,axes=plt.subplots(1,2,figsize=(5.45,2.35),sharex=True,sharey=True)
    fig.subplots_adjust(left=.255,bottom=.245,right=.975,top=.745,wspace=.18)
    for ax,arm,title in zip(axes,['insertion','replacement'],['Add the reference','Replace one voter']):
        linear(ax)
        ax.set_title(title,fontsize=8.5,pad=6,weight='bold',color=INK)
        ax.set_xlim(-1.8,23)
        ax.set_xticks([0,5,10,15,20])
        ax.set_ylim(-.55,5.55)
        ax.axvline(0,lw=.8,color=GRAY)
        for i,key in enumerate(order):
            x=groups[key]['all']
            vals=[pp(x['effects'][k][arm]['macro_mean']) for k in ('common_member','held_out')]
            ax.plot(vals,[5-i,5-i],lw=1.2,color=GRAY,zorder=2)
            for v,m,c,label in zip(vals,['o','s'],[TEAL,RUST],['Other voters','Held-out behavior']):
                ax.plot(v,5-i,m,color=c,label=label if i==0 else None,ms=4.7,
                        markeredgewidth=.5,markeredgecolor='white',zorder=3)
    axes[0].set_yticks(range(5,-1,-1),[f"{n} ({groups[k]['all']['tasks']})" for n,k in zip(labels,order)])
    fig.legend(*axes[0].get_legend_handles_labels(),loc='upper center',frameon=False,ncol=2,
               bbox_to_anchor=(.577,1.03),handlelength=1.1,handletextpad=.4)
    fig.text(.608,.025,'Change in detection (percentage points)',ha='center')
    return fig


def position():
    import matplotlib.pyplot as plt
    table=read('position_study')
    fig,axes=plt.subplots(1,2,figsize=(5.45,2.47),sharey=True,sharex=True)
    fig.subplots_adjust(left=.212,right=.97,top=.735,bottom=.23,wspace=.12)
    labels=[]
    for k,ax,title in zip(('1','3'),axes,['One visible answer','Three visible answers']):
        linear(ax)
        ax.set_title(title,fontsize=8.5,pad=6,weight='bold')
        ax.set_xlim(-6,23)
        ax.set_ylim(-.55,3.55)
        ax.axvline(0,lw=.7,color=INK)
        ax.set_xticks([-5,0,5,10,15,20])
        for i,(dataset,direction) in enumerate((ds,d) for ds in SETS for d in ('Seed_to_DeepSeek','DeepSeek_to_Seed')):
            v=table[dataset][direction][k]
            if k=='1':
                labels.append(('CC' if i<2 else 'LCB')+(', S to D' if i%2==0 else ', D to S'))
            for key,m,c,offset,label in [('uniform','o',GRAY,.15,'Against uniform'),('oracle','s',TEAL,-.15,'Against best position')]:
                x=pp(v['differences'][key]['macro_mean'])
                y=3-i+offset
                ax.hlines(y,0,x,color=c,lw=1)
                ax.plot(x,y,m,ms=4.2,color=c,label=label if i==0 else None)
                if key=='oracle':
                    bounds=[pp(v['refitted_deletion_range'][b]) for b in ['min','max']]
                    ax.hlines(y,*bounds,color=c,lw=1.6)
                    ax.vlines(bounds,y-.065,y+.065,color=c,lw=.8)
                    ax.annotate(f'{x:+.2f}',(max(bounds+[0]),y),xytext=(5,0),textcoords='offset points',
                                color=c,fontsize=7.2,va='center')
    axes[0].set_yticks(range(3,-1,-1),labels)
    fig.legend(*axes[0].get_legend_handles_labels(),loc='upper center',frameon=False,ncol=2,
               bbox_to_anchor=(.557,1.025),handlelength=1.1,handletextpad=.4)
    fig.text(.585,.025,'Gini advantage (percentage points)',ha='center')
    return fig


def shared():
    import matplotlib.pyplot as plt
    data=read('common_support')
    fig,ax=plt.subplots(figsize=(5.45,1.98))
    fig.subplots_adjust(left=.257,right=.977,bottom=.273,top=.79)
    linear(ax)
    ax.axvline(0,color=GRAY,lw=.85)
    ax.set_xticks([-4,0,4,8,12,16])
    ax.set_xlim(-4.45,17.1)
    ax.set_yticks([2,1,0],['Exact vote out','Observed votes','Exact vote in'])
    ax.set_ylim(-.53,2.53)
    for name,color,marker,offset in zip(SETS,[TEAL,RUST],['o','s'],[.18,-.18]):
        result=data[name]
        for i,arm in enumerate(['removed','observed','inserted']):
            y=2-i+offset
            low,high=map(pp,result['refitted_ranges'][arm])
            val=pp(result['effects'][arm+'_minus_oracle']['mean'])
            ax.hlines(y,low,high,color=color,lw=1)
            ax.vlines([low,high],y-.07,y+.07,color=color,lw=.9)
            ax.plot(val,y,marker,ms=4,color=color,label=name if i==0 else None)
            ax.annotate(f'{val:+.2f}'.replace('-','−'),(max(0,high),y),xytext=(4,0),
                        textcoords='offset points',va='center',fontsize=7.3,color=color)
    fig.legend(*ax.get_legend_handles_labels(),loc='upper center',frameon=False,ncol=2,
               bbox_to_anchor=(.56,1.012),handlelength=1.1,handletextpad=.4)
    fig.text(.59,.022,'Gini minus best position (percentage points)',ha='center')
    return fig


def matrices(visible):
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap
    import numpy as np
    source=read('model_sweep')['prefix']
    vals={}
    for ds in SETS:
        if len(source[ds])!=20:
            raise ValueError('incomplete model grid')
        for i,a in enumerate(MODELS):
            for j,b in enumerate(MODELS):
                if i!=j:
                    for k in ('1','3'):
                        s=source[ds][f'{a}_to_{b}'][k]
                        vals[ds,k,i,j]=pp(s['differences']['oracle']['macro_mean'])
    high=2*math.ceil(max(map(abs,vals.values()))/2)
    colors=LinearSegmentedColormap.from_list('gain',[RUST,'#F5F7F6',TEAL],N=257)
    fig,axes=plt.subplots(1,2,figsize=(5.45,2.92))
    fig.subplots_adjust(left=.099,right=.983,bottom=.224,top=.84,wspace=.17)
    for k,(ax,ds) in enumerate(zip(axes,SETS)):
        arr=np.array([[vals.get((ds,str(visible),i,j),np.nan) for j in range(5)] for i in range(5)])
        if not np.isfinite(arr).sum()==20:
            raise ValueError('unscored direction')
        im=ax.imshow(arr,aspect='auto',vmin=-high,vmax=high,cmap=colors,interpolation='none')
        ax.set_xticks(range(5),CODES)
        ax.set_yticks(range(5),CODES)
        ax.tick_params(axis='both',length=0,pad=3)
        ax.xaxis.tick_top()
        if not k:
            ax.set_ylabel('Source model',labelpad=4)
        ax.set_title(ds,fontsize=9,weight='bold',pad=5)
        for spine in ax.spines.values():
            spine.set_visible(False)
        for i in range(5):
            for j in range(5):
                v=arr[i,j]
                if i==j:
                    continue
                color='white' if abs(v)>high*.61 else INK
                ax.text(j,i,f'{v:+.1f}'.replace('-','−'),ha='center',va='center',fontsize=7.6,
                        color=color,weight='bold' if i<2 and j<2 else 'normal')
        for i in range(4):
            ax.axhline(i+.5,lw=1,color='white')
            ax.axvline(i+.5,lw=1,color='white')
    bar=fig.colorbar(im,cax=fig.add_axes([.206,.124,.65,.029]),orientation='horizontal',
                     ticks=[-high,-high/2,0,high/2,high])
    bar.outline.set_visible(False)
    bar.ax.tick_params(length=0,pad=1,labelsize=7.2)
    fig.text(.535,.012,'Gini minus best position (percentage points)',ha='center')
    return fig


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,default=FIG)
    p.add_argument('--anchors-only',action='store_true')
    args=p.parse_args()
    import matplotlib as mpl
    mpl.use('Agg')
    import matplotlib.pyplot as plt
    args.output.mkdir(parents=True,exist_ok=True)
    with plt.rc_context({'font.family':'DejaVu Sans','font.size':8,'pdf.fonttype':42,
                         'svg.fonttype':'none','svg.hashsalt':'transfer_study',
                         'axes.labelcolor':INK,'axes.titlecolor':INK,'text.color':INK,
                         'xtick.color':INK,'ytick.color':INK}):
        figures={'matched_reference':paired(),'position_control':position()}
        if not args.anchors_only:
            figures['shared_reference']=shared()
            for k in (1,3):
                figures[f'model_matrix_{k}']=matrices(k)
        for name,fig in figures.items():
            for ext in ['pdf','svg']:
                meta={'CreationDate':None,'ModDate':None} if ext=='pdf' else {'Date':None}
                fig.savefig(args.output/f'{name}.{ext}',metadata=meta)
            plt.close(fig)
            print(name)


if __name__=='__main__':
    main()
