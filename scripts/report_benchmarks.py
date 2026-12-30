"""Export benchmark comparisons and task-level effects from the exact report."""
import argparse
import csv
from fractions import Fraction
import io
import json
from pathlib import Path
from scripts import benchmark_extension as study


def as_percent(v):
    return '' if v is None else f'{100*float(Fraction(v)):.6f}'


def rows(report):
    for name,data in report['datasets'].items():
        for frame, arms in data['samples'].items():
            for population, analysis in arms.items():
                if analysis=='identical':
                    analysis=arms['primary']
                for size in ('one','three'):
                    row=analysis[size]
                    stats=dict(dataset=name,frame=frame,population=population,
                               visible=row['visible'],aligned=analysis['shapes'].get('aligned',0),
                               usable_rows=analysis['complete_rows'],tasks=row['tasks'],
                               contributing_masks=row['masks'],singleton_masks=row['counts'].get('singletons',0),
                               **{k+'_pct':as_percent(row[k]) for k in
                                  ['uniform','natural','absent','present','ceiling']},
                               insertion_pp=as_percent(row['gain']['macro_mean'] if row['gain'] else None),
                               improved=row['wins'],tied=row['ties'],worse=row['losses'])
                    held=analysis['swap']['held_out'] if size=='one' else None
                    stats['swap_tasks']=analysis['effects']['eligible'] if size=='one' else ''
                    stats['swap_pairs']=held['choices'] if held else ''
                    for field in ['common_member_gain','nonvoter_gain','member_minus_nonvoter']:
                        values=analysis['effects'].get(field) if held else None
                        stats[field+'_pp']=as_percent(values['macro_mean']) if values else ''
                        stats[field+'_median_pp']=as_percent(values['median']) if values else ''
                        for k in ('positive','tied','negative'):
                            stats[field+'_'+k]=values[k] if values else ''
                        for k in ('min','max'):
                            interval=values['leave_one_task_out_mean'] if values else None
                            stats[field+'_loo_'+k+'_pp']=as_percent(interval[k]) if interval else ''
                    yield stats


def write_csv(report,dest,check=False):
    records=list(rows(report))
    # Preserve the original csv.excel line endings on every platform.
    handle=io.StringIO(newline='')
    writer=csv.DictWriter(handle,fieldnames=list(records[0]),lineterminator='\r\n')
    writer.writeheader()
    writer.writerows(records)
    content=handle.getvalue().encode('utf-8')
    if check:
        if dest.read_bytes()!=content:
            raise ValueError(f'{dest.name} differs from the CSV generated from the report')
    else:
        dest.write_bytes(content)


def draw(report,output,secondary=None):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    reports=[report]
    if secondary is not None:
        if report['model']==secondary['model']:
            raise ValueError('expected two different models')
        if report['datasets'].keys()!=secondary['datasets'].keys():
            raise ValueError('reports must cover the same benchmarks')
        reports.append(secondary)
    entries=[(label,r.get('model',''),r['datasets'][label]['samples']['prefix']['primary']['effects'])
             for label in sorted(report['datasets']) for r in reports]
    count=len(entries)
    if any(not arm['eligible'] for _,_,arm in entries):
        raise ValueError('no eligible paired data to plot')
    shades=['#12625b','#647583','#8e3726']
    with plt.rc_context({'font.size':8,'pdf.fonttype':42,'svg.fonttype':'none','svg.hashsalt':'benchmark_extension'}):
        height=1.09+.49*count
        fig,(left,right)=plt.subplots(1,2,figsize=(5.35,height),gridspec_kw={'width_ratios':[1.16,1]})
        fig.subplots_adjust(left=.235,right=.99,top=1-.37/height,bottom=.6/height,wspace=.13)
        marks=[]
        vals=[]
        for j,(label,model,arm) in enumerate(entries):
            n=arm['eligible']
            model='Seed-Coder' if model=='Seed' else model
            marks.append(f'{label}\n{model} ({n})' if model else f'{label}\n({n} tasks)')
            level=count-1-j
            for k,(metric,color,marker,legend) in enumerate([
                    ('common_member_gain','#006999','o','Remaining voters'),
                    ('nonvoter_gain','#a74300','s','Held-out behavior')]):
                y=level+.16-k*.32
                val=100*float(Fraction(arm[metric]['macro_mean']))
                vals.append(val)
                left.hlines(y,0,val,color=color,lw=.9)
                left.plot(val,y,marker=marker,color=color,ms=4,label=legend if not j else None)
                left.annotate(f'{val:.2f}',(val,y),xytext=(4,0),textcoords='offset points',
                              color=color,va='center',fontsize=7.5)
            start=0
            for k,name in enumerate(('positive','tied','negative')):
                num=arm['nonvoter_gain'][name]
                right.barh(level-.18,num/n,left=start,height=.15,color=shades[k])
                right.text((k+.5)/3,level+.1,str(num),color=shades[k],
                           ha='center',va='center',weight='bold')
                start+=num/n
        for ax in (left,right):
            ax.set_ylim(-.5,count-.5)
            if secondary is not None:
                for y in range(2,count,2):
                    ax.axhline(y-.5,color='#bfc8cd',lw=.6)
            ax.spines[:].set_visible(False)
            ax.tick_params(length=0,pad=4)
        left.set_yticks(list(reversed(range(count))),marks)
        lower=min(0,min(vals))
        upper=max(5,max(vals))
        left.set_xlim(lower-.04*(upper-lower),upper+.27*(upper-lower))
        left.locator_params(axis='x',nbins=5,integer=True)
        left.axvline(0,color='#8597a0',lw=.65)
        left.grid(axis='x',color='#b2bec3',linestyle=':',linewidth=.65)
        left.set_title('Mean gain (points)',fontsize=8.5,weight='bold',pad=5)
        right.set(xticks=[],yticks=[],xlim=(0,1))
        right.set_title('Held-out task counts',fontsize=8.5,weight='bold',pad=5)
        for k,word in enumerate(['Better','Tied','Worse']):
            right.text((k+.5)/3,-.5-.33,word,ha='center',va='center',color=shades[k],fontsize=7.6)
        fig.legend(loc='lower center',ncol=2,frameon=False,handlelength=1,borderaxespad=.1)
        for ext in ('.pdf','.svg'):
            fig.savefig(output.with_suffix(ext), metadata={'CreationDate' if ext=='.pdf' else 'Date':None},
                        bbox_inches='tight',pad_inches=.045)
        plt.close(fig)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--report',type=Path,default=study.OUT)
    p.add_argument('--secondary',type=Path,help='second model report for the joint plot')
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--figure',type=Path)
    mode.add_argument('--check',action='store_true',help='verify the adjacent CSV byte for byte without writing')
    args=p.parse_args(argv)
    if args.secondary and not args.figure:
        p.error('--secondary requires --figure')
    dest=args.report.with_suffix('.csv')
    try:
        report=json.loads(args.report.read_text(encoding='utf-8'))
        write_csv(report,dest,check=args.check)
    except OSError as exc:
        name=Path(exc.filename).name if exc.filename else dest.name
        p.exit(1,f'{name} - {exc.strerror}\n')
    except ValueError as exc:
        p.exit(1,f'{exc}\n')
    if args.check:
        print('Verified',dest.name)
    if args.figure:
        args.figure.parent.mkdir(exist_ok=True,parents=True)
        draw(report,args.figure,json.loads(args.secondary.read_text()) if args.secondary else None)


if __name__=='__main__':
    main()
