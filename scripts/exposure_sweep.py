"""Offline one-visible Gini versus uniform after screening the matched prefixes.

Counts use the original zero-based positions. Field audits cover all matched
tasks. A union is unknown if either panel lacks any required field. Flag totals
count only known unions, including tasks that later have too few tests or no
eligible masks. An empty list means a known screen with no lexical matches.
Absence of a match does not establish novelty.
"""
import argparse
import csv
import io
from itertools import permutations
import json
from statistics import mean

from scripts import benchmark_controls as controls
from scripts import transfer_benchmarks as transfer
from scripts.swap_sensitivity import summarize


OUT = controls.OUT.with_name('exposure_sweep.json')
WIDTH = 8
FIELDS = ('examples', 'pairs', 'prompt', 'question')
SCREENS = {'conservative': FIELDS, 'prompt_question': ('prompt', 'question')}


def _read(panel):
    """Keep admission fixed even for columns that will be removed."""
    if panel['m'] != WIDTH or any(len(row) != WIDTH for row in panel['partitions']):
        raise ValueError('expected complete eight-test prefix rows')
    exposure = panel.get('exposure') or {}
    flags = {}
    for field in FIELDS:
        indices = exposure.get(field)
        if indices is not None and any(type(i) is not int or not 0 <= i < WIDTH
                                       for i in indices):
            raise ValueError(f'invalid {field} screen position')
        flags[field] = None if indices is None else set(indices)
    return flags


def _union(*flags):
    return None if None in flags else set().union(*flags)


def _counts():
    return dict(unknown=0, flagged_tasks=0, flagged_positions=0, by_position=[0] * WIDTH)


def _count(counts, flags):
    if flags is None:
        counts['unknown'] += 1
    elif flags:
        counts['flagged_tasks'] += 1
        counts['flagged_positions'] += len(flags)
        for i in flags:
            counts['by_position'][i] += 1


def _project(panel, keep):
    # Collapse rows that now agree, including any newly exact behavior.
    rows = {tuple(row[i] for i in keep) for row in panel['partitions']}
    return dict(m=len(keep), partitions=rows)


def _score(source, target, keep):
    source, target = _project(source, keep), _project(target, keep)
    scores = {}
    for x, original in enumerate(keep):
        voters, choices = controls.freeze(source, x)
        if not voters:
            continue
        wrong = transfer.survivors(target, x)
        if wrong:
            scores[original] = controls.estimate(wrong, choices)
    if not scores:
        return None
    return dict(kept=keep, visible=list(scores), masks=len(scores),
                gini=mean(s['natural'] for s in scores.values()),
                uniform=mean(s['uniform'] for s in scores.values()))


def _evaluate(pool, fields):
    counts = _counts()
    too_few = no_masks = 0
    details = {}
    for key, source, target, flags in pool:
        removed = _union(*(flags[f] for f in fields))
        _count(counts, removed)
        if removed is None:
            continue
        keep = [i for i in range(WIDTH) if i not in removed]
        if len(keep) < 3:
            too_few += 1
            continue
        row = _score(source, target, keep)
        if row is None:
            no_masks += 1
        else:
            details[key] = row
    effects = [r['gini'] - r['uniform'] for r in details.values()]
    return dict(fields=list(fields), **counts, too_few=too_few, no_masks=no_masks,
                tasks=len(details), masks=sum(r['masks'] for r in details.values()),
                gini=mean(r['gini'] for r in details.values()) if details else None,
                uniform=mean(r['uniform'] for r in details.values()) if details else None,
                gain=summarize(effects) if effects else None, details=details)


def analysis(paired):
    """Audit both panels and apply both screens to the same admitted pairs."""
    fields = {f: {side: _counts() for side in ('source', 'target', 'union')} for f in FIELDS}
    seen = set()
    pool = []
    for key, source, target in paired:
        if key in seen:
            raise ValueError('duplicate question')
        seen.add(key)
        a, b = _read(source), _read(target)
        flags = {}
        for f in FIELDS:
            flags[f] = _union(a[f], b[f])
            _count(fields[f]['source'], a[f])
            _count(fields[f]['target'], b[f])
            _count(fields[f]['union'], flags[f])
        pool.append((key, source, target, flags))
    return dict(matched=len(pool), fields=fields,
                screens={name: _evaluate(pool, required) for name, required in SCREENS.items()})


def run():
    """Load the same ordered pairs as the model study, only when running it."""
    from scripts.benchmark_order import MODELS as anchors
    from scripts.import_benchmarks import SIZES
    from scripts.model_import import MODELS
    from scripts.model_sweep import sets

    pending = {(dataset, a, b) for dataset in SIZES for a, b in permutations(MODELS, 2)}
    report = {dataset: {} for dataset in SIZES}
    for dataset, a, b, pairs in sets():
        if (dataset, a, b) not in pending:
            raise ValueError(f'unexpected or repeated direction {dataset} {a} to {b}')
        pending.remove((dataset, a, b))
        group = 'original' if {a, b} == set(anchors) else 'new'
        report[dataset][f'{a}_to_{b}'] = dict(analysis(pairs), group=group, visible=1)
    if pending:
        raise ValueError(f'missing model directions {sorted(pending)}')
    return report


def rows(report):
    """One row per direction and screen. Rates and gains are exact fractions."""
    for dataset, directions in sorted(report.items()):
        for direction, result in sorted(directions.items()):
            for screen in SCREENS:
                stats = result['screens'][screen]
                gain = stats['gain'] or {}
                bounds = gain.get('leave_one_task_out_mean') or {}
                yield dict(dataset=dataset, group=result['group'], direction=direction,
                           screen=screen, visible=result['visible'],
                           matched=result['matched'], unknown=stats['unknown'],
                           flagged_tasks=stats['flagged_tasks'], removed=stats['flagged_positions'],
                           too_few=stats['too_few'], no_masks=stats['no_masks'],
                           tasks=stats['tasks'], masks=stats['masks'],
                           gini=stats['gini'], uniform=stats['uniform'],
                           gini_minus_uniform=gain.get('macro_mean'),
                           positive=gain.get('positive'), tied=gain.get('tied'),
                           negative=gain.get('negative'), loo_min=bounds.get('min'),
                           loo_max=bounds.get('max'))


def write(report, check=False):
    lines = list(rows(report))
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(lines[0]), lineterminator='\n')
    writer.writeheader()
    writer.writerows(lines)
    raw = json.dumps(report, sort_keys=True, separators=(',', ':'), default=str) + '\n'
    for path, text in ((OUT, raw), (OUT.with_suffix('.csv'), buf.getvalue())):
        if check:
            if not path.is_file() or path.read_bytes() != text.encode():
                raise ValueError(f'missing or different exposure report {path.name}')
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='compare both reports without writing')
    args = parser.parse_args(argv)
    report = run()
    write(report, args.check)
    print('Checked' if args.check else 'Wrote', OUT, 'and', OUT.with_suffix('.csv'))


if __name__ == '__main__':
    try:
        main()
    except (ImportError, OSError, ValueError) as error:
        raise SystemExit(f'Exposure sweep failed: {error}') from error
