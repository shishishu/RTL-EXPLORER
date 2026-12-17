#!/usr/bin/env python3
"""Map the RTL-OPT pairs (or held-out LLM implementations), then measure two STA profiles."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from zipfile import ZipFile, ZIP_DEFLATED

sys.dont_write_bytecode = True
import reproduce as run
from summarize import local_sta, synth_stats, read

ROOT = run.PROJECT / 'build/rtl-opt-calibration'
SUITE = run.PROJECT / 'build/rtl-opt-suite'
STRATEGIES = {
    # Name: (full Yosys synthesis frontend, ABC options)
    'default': (False, ''),
    'timed': (False, '-D 100 -constr abc.constr'),
    'fast': (False, '-fast -D 100 -constr abc.constr'),
    'full': (True, ''),
    'full-timed': (True, '-D 100 -constr abc.constr'),
    'full-fast': (True, '-fast -D 100 -constr abc.constr'),
}
DRIVER = 'set_driving_cell BUF_X1\nset_load 1.0\n'
STA_PROFILES = ('dc_like', 'ordered')
LARGE = threading.Lock()


def load(path):
    return json.loads(path.read_text())


def suite_cases():
    with (SUITE / 'comparison.csv').open(encoding='utf-8-sig') as f:
        return {r['案例']: r['纳入通过子集'] == '是' for r in csv.DictReader(f)}


def steps(name, method):
    full, flags = STRATEGIES[method]
    # This specific baseline timed out on the default ABC script in the original study.
    # Use the same predeclared fast mapper exception in all runs and flag it in exports.
    if name == 'divider_32bit' and '-fast' not in flags:
        flags = ('-fast ' + flags).strip()
    front = (f'synth -flatten -noabc -top {name}' if full
             else 'proc; fsm; opt; memory; opt\ntechmap; opt')
    return f"""read -sv {name}.rtl.sv
hierarchy -check -top {name}
{front}
dfflibmap -liberty nangate45.lib
abc {flags} -liberty nangate45.lib
tee -o {name}.yosys.rpt stat -top {name} -liberty nangate45.lib
clean
write_verilog -noattr {name}.yosys.v"""


def measure(t, name, netlist, profile):
    # Start a separate process for each profile to avoid activity/clock state carryover.
    prefix = f'{name}.yosys.{profile}'
    env = dict(os.environ, RTL_OPT_DESIGN=name, RTL_OPT_REPORT=prefix,
               RTL_OPT_NETLIST=netlist, RTL_OPT_TIMING_LIMIT_NS='0.1',
               RTL_OPT_USE_VCD='1', RTL_OPT_PROFILE=profile)
    status = run.command(t, prefix+'.sta',
                         [run.STA, '-no_init', '-exit', str(run.HERE/'analyze.tcl')], 120, env)
    report = local_sta(t, prefix, status, 'ok')
    if status != 'ok' or any(report[k] is None for k in ('delay', 'slack', 'power')):
        raise RuntimeError(f'{profile} OpenSTA {status}: {read(t/(prefix+".sta.log"))[-400:]}')
    if profile == 'ordered' and (report['vcd'] is None or report['unannotated'] is None):
        raise RuntimeError('missing VCD annotations')
    return {k: str(v) for k, v in report.items() if v is not None and k != 'sta_status'}


def evaluate(t, row, source, interface, strict):
    case, name, method = (row[k] for k in ('case', 'name', 'method'))
    ref = SUITE / case
    reset = run.RESETS.get(case)
    shutil.copyfile(run.LIBRARY, t/'nangate45.lib')
    shutil.copyfile(source, t/f'{name}.rtl.sv')
    if method == 'dc-netlist':
        for ext in ['source.sv', 'dc.v', 'dc.rpt']:
            shutil.copyfile(ref/f'{name}.{ext}', t/f'{name}.{ext}')
        netlist = run.netlist_path(t, name, 'dc')
        row['dc_like'] = measure(t, name, netlist, 'dc_like')
        stats = synth_stats(read(t/f'{name}.dc.rpt'))
    else:
        (t/'abc.constr').write_text(DRIVER)
        status = run.yosys(t, 'map', steps(name, method), timeout=180)
        netlist = f'{name}.yosys.v'
        if status != 'ok' or not (t/netlist).is_file():
            raise RuntimeError(f'map {status}: {read(t/"map.log")[-400:]}')
        stats = synth_stats(read(t/f'{name}.yosys.rpt'))
        row['dc_like'] = measure(t, name, netlist, 'dc_like')
        shutil.copyfile(ref/'cells.v', t/'cells.v')
        sim = run.simulation(t, name, interface, reset, 'yosys', 'ordered')
        if sim['status'] != 'ok':
            raise RuntimeError(f"gate simulation {sim['status']}")
        # Testbench connects pins by name; both versions use identical sorted stimuli.
        reference = case if row['set'] == 'llm' else name
        trace = load(ref/'evaluation.json')['rtl'][reference]['ordered']
        ref_vectors = ref/f'{reference}.rtl.ordered.vectors.hex'
        if ref_vectors.read_bytes() != (t/f'{name}.yosys.ordered.vectors.hex').read_bytes():
            raise RuntimeError('stimuli differ from original')
        shutil.copyfile(ref/trace['trace'], t/trace['trace'])
        row['gate'] = run.compare_traces(t, trace, sim)['status']
        row['ordered'] = measure(t, name, netlist, 'ordered')
        if strict:
            row['sat'] = run.verify(t, name, None, interface, reset, 'yosys')
    row.update(area=str(stats['area']), cells=stats['cells'],
               netlist_sha256=hashlib.sha256((t/netlist).read_bytes()).hexdigest())
    if stats['area'] is None:
        raise RuntimeError('missing cell area')


def run_one(job):
    case, name, method, strict, dataset, resume, config_hash = job
    dest = ROOT/dataset/method
    dest.mkdir(parents=True, exist_ok=True)
    path = dest/f'{name}.json'
    source = (ROOT/'llm-prep'/name if dataset == 'llm' else SUITE/case) / f'{name}.rtl.sv'
    interface = load(SUITE/case/'evaluation.json')['interfaces'][case if dataset == 'llm' else name]
    key = hashlib.sha256(source.read_bytes()+config_hash+method.encode()).hexdigest()
    if resume and path.exists() and path.with_suffix('.zip').exists():
        prev = load(path)
        if prev.get('key') == key and 'error' not in prev:
            return
    row = dict(case=case, name=name, method=method, strict=strict, set=dataset, key=key,
               fast_exception=name=='divider_32bit' and method not in ('dc-netlist','fast','full-fast'))
    with tempfile.TemporaryDirectory(prefix='rtlcal-') as tmp:
        t = Path(tmp)
        try:
            evaluate(t, row, source, interface, strict)
        except Exception as exc:
            row['error'] = str(exc)
        # Waveforms, executables and library copies are large and reproducible.
        with ZipFile(path.with_suffix('.zip'), 'w', ZIP_DEFLATED, compresslevel=3) as z:
            for file in sorted(t.iterdir()):
                if file.suffix in ('.ys','.rpt','.log','.constr','.hex','.sv','.v') and file.name!='cells.v':
                    z.write(file, file.name)
        run.write_json(path, row)
    print(f"{dataset} {method} {name} {row.get('error', 'ok')} {row.get('gate','')} {row.get('sat','')}", flush=True)


def worker(job):
    if job[1] == 'divider_32bit':
        with LARGE:
            return run_one(job)
    return run_one(job)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--jobs', type=int, default=3)
    p.add_argument('--methods', nargs='+', choices=[*STRATEGIES, 'dc-netlist'])
    p.add_argument('--cases', nargs='+')
    p.add_argument('--resume', action='store_true')
    p.add_argument('--llm', action='store_true')
    args = p.parse_args()
    ROOT.mkdir(exist_ok=True, parents=True)
    dataset = 'llm' if args.llm else 'pairs'
    methods = args.methods or [*STRATEGIES, *([] if args.llm else ['dc-netlist'])]
    if args.llm and 'dc-netlist' in methods:
        p.error('dc-netlist control is for the paired study only')
    versions = run.provenance()
    if versions != load(SUITE/'provenance.json'):
        raise RuntimeError('Suite toolchain or upstream changed; rebuild the reference suite')
    hashes = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in
              (Path(__file__), run.HERE/'analyze.tcl',run.HERE/'reproduce.py',run.HERE/'summarize.py')}
    metadata = dict(versions=versions, sha256=hashes, strategies=STRATEGIES, driver=DRIVER)
    config_hash = json.dumps(metadata,sort_keys=True).encode()
    run.write_json(ROOT/f'{dataset}-config.json', metadata)
    cases = suite_cases()
    if args.cases and set(args.cases)-cases.keys():
        p.error('unknown case')
    if args.llm:
        designs = [(r['case'],r['name']) for r in load(ROOT/'llm-prep/manifest.json') if r['eligible']]
    else:
        designs = [(case, name) for case in cases for name in (case,case+'_ref')]
    jobs = [(c,n,m,cases[c],dataset,args.resume,config_hash) for m in methods for c,n in designs
            if not args.cases or c in args.cases]
    # Start the slow jobs early without serialising the queue behind the divider lock.
    jobs.sort(key=lambda job: (methods.index(job[2]),job[1]!='divider_32bit',job[1]))
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(worker,jobs))
    errors = [n for c,n,m,*_ in jobs if 'error' in load(ROOT/dataset/m/(n+'.json'))]
    if errors:
        sys.exit(f'{len(errors)} errors: {errors}')


if __name__ == '__main__':
    main()
