"""Regenerate the contest study offline, or verify all saved estimates in place."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]


def commands(check=False,workers=1):
    suffix=['--check'] if check else []
    yield 'benchmark_extension',suffix
    yield 'benchmark_extension',['--model','DeepSeek',*suffix]
    yield 'report_benchmarks',suffix
    yield 'report_benchmarks',['--report','dist/study/benchmark_deepseek.json',*suffix]
    for name in ('matched_benchmarks','transfer_benchmarks','benchmark_controls','benchmark_tables'):
        yield name,suffix
    yield 'check_extension_pairs',[]
    yield 'check_extension_pairs',['--data-dir','data/benchmark_extension/deepseek','--report',
                                  'dist/study/benchmark_deepseek.json']
    yield 'check_benchmark_transfer',[]
    yield 'position_study',suffix
    yield 'check_position_study',[]
    for name in ('matched_interventions','insertion_certificate','blind_replay','eligibility_study',
                 'coverage_audit','audit_tables'):
        yield name,suffix
    yield 'model_sweep',['--workers',str(workers),*suffix]
    for name in ('exposure_sweep','common_support','source_diagnostic','order_sensitivity',
                 'strict_sweep','sweep_tables'):
        yield name,suffix

    yield 'cf_reduction',['--check']
    for name in ('count_boundary','placebo_study','balanced_donors','ranking_control','width_attribution',
                 'window_study','task_uncertainty','new_patterns','mbpp_control',
                 'mbpp_balance','cf_replication','livebench','evidence_tables'):
        yield name,suffix
    for name in ('heldout_model', 'proposal_budget', 'target_overlap'):
        yield name,suffix
    yield 'verify_frozen_reports',['--check']


def run():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true',help='compare saved reports and tables without writing')
    p.add_argument('--workers',type=int,choices=range(1,9),default=1)
    p.add_argument('--verbose',action='store_true')
    a=p.parse_args()
    env=os.environ.copy()
    env['PYTHONPATH']=os.pathsep.join([str(ROOT/'src'),env.get('PYTHONPATH','')])
    jobs=list(commands(a.check,a.workers))
    for step,(module,args) in enumerate(jobs,1):
        print(f'[{step:02}/{len(jobs)}] {module}',*args,flush=True)
        result=subprocess.run([sys.executable,'-B','-m','scripts.'+module,*args],
                              cwd=ROOT,env=env,stdout=None if a.verbose else subprocess.PIPE)
        if result.returncode:
            if result.stdout:
                sys.stdout.buffer.write(result.stdout)
            raise SystemExit(f'{module} stopped with status {result.returncode}')
    print('Verified existing reports.' if a.check else 'Recomputed reports in dist/study.')


if __name__=='__main__':
    run()
