"""Pair uncapped game runs. Exclude upload-only intervals from the speedup."""
import argparse
from collections import namedtuple
import json
from pathlib import Path
import statistics
if __package__:
    from .check_live import inspect, stats, transport_report
else:
    from check_live import inspect, stats, transport_report

SETTINGS = ('MASTER','WIDTH','HEIGHT','DI','GI','REFLECTIONS','DENOISE','SPLIT_PASS','PRESENT')
Signature = namedtuple('Signature','revision binaries config no_warmup fixed settings depth track')


def load_run(folder, single, *, write_report=True, include_report=False):
    if write_report:
        plan, rows, passes = inspect(folder)
    else:
        plan, rows, passes, report = inspect(folder,write_report=False,include_report=True)
    opts = plan['options']
    cfg = plan['experiment']
    expected=opts.get('partition','adaptive')
    if expected.startswith('stripe'):
        expected='stripe'
    if (opts.get('window_width') or opts.get('cycle_borderless') or opts.get('realtime') or opts.get('audit_health') or
            opts['target'] or opts['capture'] or opts['natural'] or opts['single'] != single or
            cfg['MODE'] != ('single' if single else expected) or cfg['PRESENT']!='tearing' or
            plan['config']['vsync']!='false' or not cfg['DENOISE']):
        raise ValueError(f'Expected an uncapped scripted run: {folder}')
    if write_report:
        report = json.loads((folder/'report.json').read_text())
    fixed = opts.get('fixed_work',False)
    if (not fixed and abs(report['clock']['hz']-30) > .03) or report['close_subframes']:
        raise ValueError(f'Clock drift or extra frame: {folder}')
    active = [r for r in rows if int(r['key'])]
    # Only simulation times and scene IDs are shared across rates. Comparing
    # subframe ordinals would select different points on the camera trajectory.
    track = [(r['tick'],r['level'],r['area'],r['in_level'],bool(int(r['key'])))
             for r in rows if r['sub']=='0']
    if fixed:
        track = [(r['tick'],r['key'],r['level'],r['area'],r['in_level'],r['static'],r['dynamic'],
                  r['lights'],r['reset']) for r in rows]
    signature = Signature(plan['revision'],plan['binaries'],plan['config'],opts['no_warmup'],fixed,
                          dict({k.lower():cfg[k] for k in SETTINGS},glossy=cfg.get('GLOSSY',0),
                               material_pt=opts.get('material_pt',False),borderless=opts.get('borderless',False)),
                          cfg.get('BOUNCES',0),track)
    info = dict(name=folder.name,clock=report['clock'],active=report['active'],
                partition=dict({k:cfg.get(k) for k in ('MODE','SPLIT','STRIPE','WORKER','LOCAL_PRIMARY','SEGMENTS',
                                                       'STREAM','DIRECT_COPY','PACKED','ROUND_GI','FAST_REBALANCE')},
                               probe_worker=opts.get('probe_worker',False)),
                levels=report['levels'],excluded=report['gameplay']['frames']-len(active),
                draw_ms=report['active_draw_ms'],
                gpu_ms={key:statistics.mean(float(p[key]) for p in passes)
                        for key in ('gi_ms','worker_gi_ms','copy_out_ms','copy_in_ms','merge_ms')})
    if fixed and not single and 'master_ready_ms' in passes[0]:
        info['window_timings'] = window_timings(active,passes)
    result = signature,info,active
    return (*result,report) if include_report else result


def ratio(a,b):
    if set(a['levels'])!=set(b['levels']):
        raise ValueError('Different levels')
    return dict(speedup=b['active']['fps']/a['active']['fps'],
                by_level={k:b['levels'][k]['fps']/a['levels'][k]['fps'] for k in a['levels']})


def window_groups(rows):
    # Seven disjoint 30-update windows per complete visit, omitting the
    # load and fade. A partial interval is never compared as a full second.
    groups={}
    for r in rows:
        age=int(r['in_level'])-6
        if 0 <= age < 210:
            start=int(r['tick'])-age%30
            groups.setdefault((start,r['level']),[]).append(r)
    return {key:g for key,g in groups.items() if len({r['tick'] for r in g})==30}


def windows(rows):
    return {key:stats(group)['fps'] for key,group in window_groups(rows).items()}


def window_timings(active,passes):
    # Fixed work gives each tick one key, even across scene transitions.
    by_key = {int(p['key']):p for p in passes}
    result = {}
    for (tick,level),group in window_groups(active).items():
        samples = [by_key[int(r['key'])] for r in group]
        gaps = [float(p['worker_ready_ms'])-float(p['master_ready_ms']) for p in samples]
        timing = dict(level=level,ready_gap_ms=statistics.mean(map(abs,gaps)),
                      master_wait_ms=statistics.mean(max(0.,gap) for gap in gaps))
        tail = transport_report(samples).get('post_gi_wait')
        if tail is not None:
            timing['post_gi_wait_ms'] = tail['mean_ms']
        result[str(tick)] = timing
    return result


def window_stats(results):
    """Keep distinct runs separate when checking the same 30-update interval."""
    grouped = {}
    for pair in results:
        for w in pair['windows']:
            grouped.setdefault(w['level'], []).append((w['speedup'], w['tick'], pair['dual']['name']))
    if not grouped:
        return None

    def describe(samples):
        rates = [x[0] for x in samples]
        minimum,tick,run = min(samples)
        return dict(count=len(rates),above_1_8=sum(x>1.8 for x in rates),
                    minimum=minimum,median=statistics.median(rates),maximum=max(rates),
                    worst_tick=tick,worst_run=run)

    report = describe([sample for samples in grouped.values() for sample in samples])
    report['by_level'] = {level:describe(samples) for level,samples in grouped.items()}
    return report


def summarize(pairs):
    combined = [[],[]]
    results = []
    baseline = None
    used = set()
    for single,dual in pairs:
        info = []
        short = []
        for i,folder in enumerate((single,dual)):
            if folder.resolve() in used:
                raise ValueError('Repeated run')
            used.add(folder.resolve())
            signature,run,active = load_run(folder,i==0)
            if baseline is None:
                baseline = signature
            if signature != baseline:
                raise ValueError(f'Settings, binaries or game update mismatch: {folder}')
            combined[i].extend(active)
            info.append(run)
            short.append(windows(active))
        if short[0].keys()!=short[1].keys():
            raise ValueError('Different short windows')
        checks=[dict(tick=t,level=k,speedup=short[1][t,k]/v) for (t,k),v in short[0].items()]
        if baseline.fixed:
            for item in checks:
                key = item['tick'],item['level']
                item['single_ms'] = 1000/short[0][key]
                item['dual_ms'] = 1000/short[1][key]
                item['budget_ms'] = item['single_ms']/1.8
        results.append(dict(single=info[0],dual=info[1],windows=checks,**ratio(*info)))
    if any(pair['dual']['partition']!=results[0]['dual']['partition'] for pair in results):
        raise ValueError('Cannot pool different dual GPU configurations')
    pooled = []
    for group in combined:
        pooled.append(dict(active=stats(group),
                           levels={level:stats([r for r in group if r['level']==level])
                                   for level in sorted({r['level'] for r in group})}))
    return dict(mode='fixed_work' if baseline.fixed else 'realtime',bounces=baseline.depth,
                settings=baseline.settings,binaries=baseline.binaries,updates=len(baseline.track),
                windows=window_stats(results),
                pairs=results,median=statistics.median(r['speedup'] for r in results),
                pooled=dict(single=pooled[0],dual=pooled[1],**ratio(*pooled)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pair',action='append',nargs=2,type=Path,required=True,metavar=('SINGLE','DUAL'))
    parser.add_argument('--out',type=Path,required=True)
    args = parser.parse_args()
    result = summarize(args.pair)
    args.out.write_text(json.dumps(result,indent=2))
    print(result['mode'],'median',result['median'],'pooled',result['pooled']['speedup'],
          '30-update windows',result['windows'])
