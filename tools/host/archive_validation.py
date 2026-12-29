"""Freeze a locally verified DLL, plans, diagnostic maps and both timing modes under build/."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

if __package__:
    from . import benchmark, check_live
else:
    import benchmark
    import check_live

ROOT = Path(__file__).resolve().parents[2]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def child(parent, name):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', name):
        raise ValueError(f'Expected a simple run name: {name}')
    path = parent/name
    if path.resolve().parent != parent.resolve():
        raise ValueError(f'Path outside {parent}')
    return path


def save(path, data):
    path.write_text(json.dumps(data,indent=2,allow_nan=False)+'\n',encoding='utf-8')


def archive(name, capture, fixed, realtime):
    build = ROOT/'build'
    target = child(build,name)
    if target.exists():
        raise FileExistsError(target)
    tree = (build/'dev-path.txt').read_text().strip().replace('\\','/')
    if not re.fullmatch(r'build/rt64-[0-9a-f]{16}',tree):
        raise ValueError('Invalid generated renderer path')
    dll = ROOT/tree/'bin/Release/rt64lib.dll'
    runs = []
    baseline = None
    ids = set()
    for pair in (capture,fixed,realtime):
        for index,run in enumerate(pair):
            folder = child(ROOT/'runs',run)
            plan = json.loads((folder/'plan.json').read_text())
            opts, cfg = plan['options'],plan['experiment']
            settings = (plan['binaries'],plan['revision'],opts.get('glossy',False),opts.get('material_pt',False),
                        *[cfg.get(k) for k in (*benchmark.SETTINGS,'BOUNCES')])
            if baseline is None:
                baseline = settings
            if (baseline!=settings or opts['test']!=run or opts['single']!=(index==0)
                    or cfg['MODE']!=('single' if index==0 else 'adaptive')
                    or plan.get('fallback') or run in ids or not opts.get('bounces')):
                raise ValueError(f'Inconsistent run {run}')
            if index and len(runs)>1 and cfg['WORKER']!=runs[1][1]['experiment']['WORKER']:
                raise ValueError('Worker changed across runs')
            ids.add(run)
            runs.append((folder,plan))
    if digest(dll)!=baseline[0]['rt64lib.dll']:
        raise ValueError('Current DLL does not match the recorded game runs')
    single,dual = runs[0][0],runs[1][0]
    if not all(plan['options'].get('audit_filter') for _,plan in runs[:2]):
        raise ValueError('Both runs require --audit-filter')
    check_live.compare(dual,single,exact=True)
    quality = json.loads((dual/'quality.json').read_text())
    result = benchmark.summarize([(runs[2][0],runs[3][0])])
    if result['mode']!='fixed_work':
        raise ValueError('Expected fixed workload timing pair')
    # Real-time runs can discard different snapshots. Keep individual results
    # and check published logical updates, without computing a throughput ratio.
    tracks = []
    real = {}
    for folder,plan in runs[4:]:
        if not plan['options'].get('realtime'):
            raise ValueError('Expected explicit real-time mode')
        _,_,_,report = check_live.inspect(folder,include_report=True)
        tracks.append([(r['tick'],r['level'],r['area'],r['in_level'])
                       for r in check_live.read(folder/'logic.csv')])
        real[folder.name] = {k:report[k] for k in ('clock','active','levels')}
    if tracks[0]!=tracks[1]:
        raise ValueError('Real-time logical routes differ')
    timings = dict(fixed_work=result,realtime=real)

    # Only create a new destination. A failed copy cannot replace a previous run.
    target.mkdir()
    shutil.copyfile(dll,target/'rt64lib.dll')
    if digest(target/'rt64lib.dll')!=baseline[0]['rt64lib.dll']:
        raise ValueError('Archived DLL checksum mismatch')
    for folder,plan in runs:
        dest=target/folder.name
        dest.mkdir()
        save(dest/'plan.json',plan)
        shutil.copyfile(folder/'report.json',dest/'report.json')
    for mode,result in timings.items():
        save(target/(mode+'.json'),result)
    save(target/'quality.json',quality)
    opts=runs[0][1]['options']
    width=opts['width']
    maps={}
    for metric in quality:
        tick=metric['tick']
        base=f'gpu-{tick}'
        out=subprocess.check_output([build/'filter_diff.exe',str(width),str(width*9//16),
                                     single/base,dual/base,target/base])
        stats=json.loads(out)
        if stats['before']['changed'] or stats['after']['changed']:
            raise ValueError(f'Nonzero RGB error at tick {tick}')
        maps[tick]=stats
    save(target/'maps.json',maps)
    files={p.relative_to(target).as_posix():digest(p) for p in sorted(target.rglob('*')) if p.is_file()}
    save(target/'manifest.json',dict(tree=tree,files=files))
    print(target,len(files),'files',len(maps),'capture pairs')
    return target


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True)
    for field in ('capture','fixed','realtime'):
        parser.add_argument('--'+field,nargs=2,required=True,metavar=('SINGLE_RUN','DUAL_RUN'))
    args=parser.parse_args()
    archive(args.output,args.capture,args.fixed,args.realtime)
