"""Verify live host/GPU pairing, summarize gameplay or compare two locked replays."""
import argparse
from collections import Counter
import csv
from itertools import groupby, zip_longest
import json
import math
from pathlib import Path
import re
import statistics
import subprocess
if __package__:
    from .live import capture_ticks, check_snapshot_gap
    from .device_index import check_requested_worker
    from . import binding_trace, convergence, diagnostics, entry_history
    from .pipeline import analyze_pipeline
else:
    from live import capture_ticks, check_snapshot_gap
    from device_index import check_requested_worker
    import binding_trace
    import convergence
    import entry_history
    import diagnostics
    from pipeline import analyze_pipeline

ROOT = Path(__file__).resolve().parents[2]


def read(path):
    with path.open() as file:
        return list(csv.DictReader(file))


def stats(rows):
    x = sorted(float(r['interval_ms']) for r in rows)
    if not x or not all(math.isfinite(v) and v > 0 for v in x):
        raise ValueError('Bad or absent frame intervals')
    return dict(frames=len(x),fps=1000/statistics.mean(x),p50_ms=statistics.median(x),
                p95_ms=x[math.ceil(.95*len(x))-1],p99_ms=x[math.ceil(.99*len(x))-1],
                max_ms=x[-1],over50=sum(v>50 for v in x),duration_s=sum(x)/1000)


def pacing(rows):
    # Omit the ends of each scripted visit when inspecting interpolation.
    groups = [list(g) for _,g in groupby(rows,lambda r:r['tick'])]
    counts = Counter(len(g) for g in groups)
    best = None
    for i in range(len(groups)-29):
        first = groups[i][0]
        if int(groups[i+29][0]['tick'])-int(first['tick'])!=29:
            continue
        seq = [r for g in groups[i:i+30] for r in g]
        elapsed = sum(float(r['interval_ms']) for r in seq)
        fps = len(seq)*1000/elapsed
        if not best or fps>best['fps']:
            best = dict(fps=fps,start_tick=int(first['tick']),level=int(first['level']),
                        renders=len(seq),duration_ms=elapsed)
    return dict(updates=len(groups),renders_per_update=dict(sorted(counts.items())),best_30_updates=best)


def check_clock(rows, ticks):
    # Check every published CPU slot, including menu frames and transitions.
    stamps = []
    largest = 0
    for tick, group in groupby(rows,lambda r:int(r['tick'])):
        if tick != len(stamps)+1:
            raise ValueError(f'Game update missing before tick {tick}')
        last_alpha = -1
        for index,r in enumerate(group):
            alpha = float(r['alpha'])
            stamp = float(r['logic_ms'])
            if not index:
                if not math.isfinite(stamp) or (stamps and stamp<=stamps[-1]):
                    raise ValueError('Invalid logic clock')
                stamps.append(stamp)
            if (stamp!=stamps[-1] or int(r['sub'])!=index or
                not last_alpha < alpha <= 1 or alpha < 0 or int(r['target'])):
                raise ValueError(f'Skipped or repeated interpolation at {tick}/{index}')
            last_alpha=alpha
            largest=max(largest,index+1)
    if len(stamps)!=ticks or ticks<2:
        raise ValueError('Unexpected update count')
    elapsed=(stamps[-1]-stamps[0])/1000
    rate=(ticks-1)/elapsed
    intervals=sorted(b-a for a,b in zip(stamps,stamps[1:]))
    return dict(updates=ticks,elapsed_s=elapsed,hz=rate,missing_updates=0,max_subframes=largest,
                max_tick_ms=intervals[-1],p99_tick_ms=intervals[math.ceil(.99*len(intervals))-1],
                ticks_over50=sum(v>50 for v in intervals),
                longest_tick_ending_at=1+max(range(1,ticks),key=lambda i:stamps[i]-stamps[i-1]),
                max_phase_error_ms=max(abs(t-stamps[0]-i*1000/30) for i,t in enumerate(stamps)))


def check_realtime(rows, logic, ticks):
    if len(logic)!=ticks or not rows or int(rows[-1]['tick'])!=ticks:
        raise ValueError('Incomplete real-time trace')
    clock=check_clock((dict(t,sub=0,target=0,alpha=1) for t in logic),ticks)
    rendered=largest=previous=events=0
    missing=Counter()
    longest=[]
    for tick, frames in groupby(rows,lambda r:int(r['tick'])):
        if not previous<tick<=ticks:
            raise ValueError('Unpublished or out-of-order snapshot')
        if tick>previous+1:
            # A single gap can span a load or a room change. Only the
            # published updates know which scenes lost a render opportunity.
            events+=1
            for i in range(previous,tick-1):
                entry=logic[i]
                missing[int(entry['level']),int(entry['area'])]+=1
            longest.append(dict(first=previous+1,last=tick-1,count=tick-previous-1))
            longest.sort(key=lambda gap:-gap['count'])
            del longest[5:]
        previous=tick
        expected=logic[tick-1]
        last=-1
        rendered+=1
        for i,r in enumerate(frames):
            alpha=float(r['alpha'])
            if (any(r[k]!=expected[k] for k in ('tick','logic_ms','level','area','in_level')) or
                int(r['sub'])!=i or not last<alpha<=1 or alpha<0 or int(r['target'])):
                raise ValueError('Snapshot does not match the published update')
            last=alpha
            largest=max(largest,i+1)
    clock.update(rendered_updates=rendered,replaced_snapshots=ticks-rendered,max_subframes=largest)
    clock['snapshot_gaps']=dict(events=events,longest=longest,
                                by_scene=[dict(level=level,area=area,count=count)
                                          for (level,area),count in sorted(missing.items())])
    return clock


def check_entry_snapshots(rows,target=0,cut_ticks=()):
    entries = []
    if target not in (0,30,60,120,240):
        raise ValueError('Invalid entry snapshot target')
    for r in rows:
        tick,sub = int(r['tick']),int(r['sub'])
        entry = int(r['in_level'])==1 or tick in cut_ticks
        if target:
            count = target//30
            if (int(r['target'])!=target or not 0<=sub<count or
                    (not entry and float(r['alpha'])!=(sub+1)/count)):
                raise ValueError(f'Invalid capped interpolation at tick {tick}/{sub}')
        if not entry:
            continue
        if (float(r['alpha'])!=1 or (sub and (not target or not entries or entries[-1]!=tick))
                or (not sub and int(r['key']) and r['reset']!='1')):
            raise ValueError(f"Stale interpolation or history at scene entry tick {r['tick']}")
        if not sub:
            entries.append(tick)
    return [t for t in entries if t not in cut_ticks]


def capped_cadence(rows,target):
    """Separate unseen update numbers from omitted subframes of observed updates."""
    if not rows or target not in (30,60,120,240):
        raise ValueError('Invalid capped cadence input')
    count = target//30
    visits = []
    previous_tick = previous_stamp = None
    for tick,group in groupby(rows,lambda r:int(r['tick'])):
        frames = list(group)
        first = frames[0]
        stamp = float(first['logic_ms'])
        if (not math.isfinite(stamp) or (previous_tick is not None and
                (tick<=previous_tick or stamp<=previous_stamp)) or int(first['sub']) or
                any(float(r['logic_ms'])!=stamp or any(r[k]!=first[k] for k in ('level','area','in_level'))
                    for r in frames) or len(frames)>count):
            raise ValueError(f'Inconsistent capped snapshot at tick {tick}')
        previous_tick,previous_stamp = tick,stamp
        if not int(first['in_level']):
            continue
        level,area,index = (int(first[k]) for k in ('level','area','in_level'))
        origin = tick-index+1
        if not visits or (level,area,origin)!=(visit['level'],visit['area'],visit['entry_tick']):
            visit = dict(level=level,area=area,entry_tick=origin,first_seen=tick,
                         observed_updates=0,rendered_frames=0,omitted_subframes=0,entry_frames=0)
            visits.append(visit)
        visit['observed_updates'] += 1
        visit['last_seen'] = tick
        visit['unseen_updates'] = index-visit['observed_updates']
        visit['rendered_frames'] += len(frames)
        if index==1:
            visit['entry_frames'] = len(frames)
        # The host closes its trace immediately after subframe 0 of the last
        # update. Subsequent presents cannot be classified as skipped.
        if tick!=int(rows[-1]['tick']):
            visit['omitted_subframes'] += count-len(frames)
    return dict(target=target,subframes_per_update=count,visits=visits)


def history_cadence(rows, passes):
    """Classify history breaks by the observable tick gap, separately per visit."""
    visits = []
    previous = None
    active = (r for r in rows if int(r['key']))
    for row,p in zip_longest(active,passes):
        if row is None or p is None or row['key']!=p['key']:
            raise ValueError('History cadence host/GPU key mismatch')
        level,area,tick = (int(row[k]) for k in ('level','area','tick'))
        if previous is None or (level,area)!=(visit['level'],visit['area']) or (
                int(row['frame'])!=int(previous['frame'])+1):
            visit = dict(level=level,area=area,first_tick=tick,frames=0,steps={},
                         gap_resets=0,other_resets=0,temporal_frames=0,
                         longest_without_temporal=0,retained_splits=0)
            visits.append(visit)
            streak = 0
            previous = None
        reset = row['reset']=='1'
        if previous is None:
            if not reset:
                raise ValueError('Missing history reset on entry')
        else:
            step = tick-int(previous['tick'])
            if step<0 or (step>2 and not reset):
                raise ValueError(f"History carried across an invalid tick gap at key {row['key']}")
            visit['steps'][str(step)] = visit['steps'].get(str(step),0)+1
            if reset:
                visit['gap_resets' if step>2 else 'other_resets'] += 1
        temporal = p['temporal']=='1'
        streak = 0 if temporal else streak+1
        visit['longest_without_temporal'] = max(visit['longest_without_temporal'],streak)
        visit['temporal_frames'] += int(temporal)
        visit['retained_splits'] += int(p.get('keep_split','0'))
        visit['frames'] += 1
        visit['last_tick'] = tick
        previous = row
    return visits


def check_window(active,opts):
    initial = opts.get('window_width') or opts['width']
    sizes = [size for size,_ in groupby(active,lambda r:(int(r['width']),int(r['height'])))]
    expected = [initial]
    if opts.get('cycle_window'):
        expected += [1920 if initial==1280 else 1280,initial]
    if sizes != [(w,w*9//16) for w in expected]:
        raise ValueError(f'Unexpected client size sequence: {sizes[:8]}')
    return expected


STRIPE_ROWS = {'stripe64': 64, 'stripe128': 128}
WORKER_PASSES = ('worker_gi_ms','copy_out_ms','copy_in_ms','merge_ms')
TRANSPORT_ROWS = ('worker_primary_rows','copy_segments','tail_rows')
TRANSPORT_TIMES = ('worker_primary_ms','worker_gi_end_ms','export_begin_ms',
                   'early_export_ms','early_import_ms')
TRANSPORT_COLUMNS = set(TRANSPORT_ROWS+TRANSPORT_TIMES)
PAYLOAD_COLUMNS = {'payload_bytes','pack_ms'}


def partition_mode(opts):
    # Older launchers supported adaptive and single only, with no
    # partition or worker_percent options in plan.json.
    partition = opts.get('partition','adaptive')
    if partition not in ('adaptive','bottom','sample',*STRIPE_ROWS):
        raise ValueError(f'Unsupported GI partition {partition!r}')
    percent = opts.get('worker_percent',50)
    if type(percent) is not int or not 1<=percent<=99 or (partition!='bottom' and percent!=50):
        raise ValueError('Invalid GI worker percentage')
    if not opts['single'] and partition=='sample' and (opts['gi']<2 or not opts.get('bounces')):
        raise ValueError('Sample partition requires path GI and at least two samples')
    return 'single' if opts['single'] else partition


def check_worker_probe(plan):
    opts, experiment = plan['options'],plan['experiment']
    check_requested_worker(plan)
    probe=plan.get('worker_probe')
    if not opts.get('probe_worker'):
        if probe is not None:
            raise ValueError('Unrequested worker preflight')
        return
    if plan.get('fallback'):
        if probe is not None and (not isinstance(probe,dict) or probe.get('ok') is not False):
            raise ValueError('Invalid preflight fallback')
        return
    if opts['single'] or not isinstance(probe,dict) or probe.get('ok') is not True:
        raise ValueError('No successful dual GPU preflight')
    expected=dict(master=experiment.get('MASTER'),worker=experiment.get('WORKER'),segments=4,frames=4,
                  case={1280:'720p',1920:'1080p',3840:'4k'}.get(opts['width']))
    if any(v is None or probe.get(k)!=v for k,v in expected.items()):
        raise ValueError('Preflight device or transfer settings changed')


def transport_control_requested(opts):
    return (opts.get('copy_segments') is not None or opts.get('full_primary',False)
            or opts.get('no_stream',False) or opts.get('direct_copy',False))


def check_transport_controls(opts, partition):
    segments = opts.get('copy_segments')
    full_primary = opts.get('full_primary',False)
    direct = opts.get('direct_copy',False)
    no_stream = opts.get('no_stream',False)
    if segments is not None and (type(segments) is not int or segments not in (1,4)):
        raise ValueError('Explicit copy segments must be 1 or 4')
    if type(full_primary) is not bool or type(no_stream) is not bool or type(direct) is not bool:
        raise ValueError('Invalid transport control flag')
    if not transport_control_requested(opts):
        return
    if (opts['single'] or not opts.get('test') or opts.get('natural') or opts.get('realtime') or
            not (opts.get('fixed_work') or opts.get('capture'))):
        raise ValueError('Transport controls require a scripted dual GPU fixed-work or capture test')
    if (segments is not None or full_primary or direct) and partition!='bottom':
        raise ValueError('Queue, segment and full Primary controls require bottom GI partition')
    if no_stream and partition!='adaptive':
        raise ValueError('Disabling stream requires adaptive GI partition')


def check_packed_gi(opts, experiment, partition):
    packed = opts.get('packed_gi',False)
    setting = experiment.get('PACKED')
    if type(packed) is not bool or (packed and (type(setting) is not int or setting!=1)) or (
            not packed and 'PACKED' in experiment):
        raise ValueError('Inconsistent packed GI settings')
    if packed and (opts['single'] or not opts.get('test') or opts.get('natural') or opts.get('realtime') or
                  not opts.get('bounces') or not (opts.get('capture') or opts.get('fixed_work')) or
                  opts.get('audit_import') or partition not in ('bottom',*STRIPE_ROWS)):
        raise ValueError('Packed GI requires a scripted dual GPU bottom or stripe path GI capture or fixed-work test without import audit')
    rounded = opts.get('round_gi',False)
    if type(rounded) is not bool:
        raise ValueError('Invalid packed GI rounding option')
    if rounded and not packed:
        raise ValueError('GI rounding requires packed GI')
    setting = experiment.get('ROUND_GI')
    if (rounded and (type(setting) is not int or setting!=1)) or (not rounded and 'ROUND_GI' in experiment):
        raise ValueError('Inconsistent packed GI rounding settings')


def check_fast_rebalance(opts, experiment, partition):
    fast = opts.get('fast_rebalance',False)
    if type(fast) is not bool or fast!=('FAST_REBALANCE' in experiment):
        raise ValueError('Inconsistent fast rebalance settings')
    if not fast:
        return
    if (type(experiment['FAST_REBALANCE']) is not int or experiment['FAST_REBALANCE']!=1 or
            partition!='adaptive' or opts.get('no_stream') or opts.get('natural') or
            not opts.get('test') or opts.get('realtime') or bool(opts.get('fixed_work'))==bool(opts.get('capture')) or
            opts['gi']<4 or (opts.get('bounces') or 0)<2):
        raise ValueError('Invalid fast rebalance settings')


def check_batch_history(opts, experiment):
    enabled = opts.get('batch_history', False)
    flag = experiment.get('BATCH_HISTORY', 0)
    if type(enabled) is not bool or type(flag) is not int or flag != int(enabled):
        raise ValueError('Inconsistent batch history setting')
    if enabled and (not opts.get('test') or opts.get('natural') or not opts.get('single') or
                    opts.get('bounces') or not opts.get('capture') or experiment.get('BOUNCES') != 0 or
                    experiment.get('DENOISE') != 1 or experiment.get('MODE') != 'single'):
        raise ValueError('Batch history requires a scripted single-device legacy capture')


def check_partition_plan(plan, *, allow_test_fallback=False):
    opts, experiment = plan['options'], plan['experiment']
    check_batch_history(opts,experiment)
    check_worker_probe(plan)
    reverse = opts.get('reverse_pair',False)
    if type(reverse) is not bool or (reverse and (
            opts.get('single') or not opts.get('test') or opts.get('natural') or not opts.get('capture')
            or not opts.get('probe_worker') or plan.get('fallback') or not plan.get('adapter_pci'))):
        raise ValueError('Reversed adapters require a preflighted scripted dual capture')
    partition = partition_mode(opts)
    check_transport_controls(opts,partition)
    check_packed_gi(opts,experiment,partition)
    check_fast_rebalance(opts,experiment,partition)
    expected_mode = 'stripe' if partition in STRIPE_ROWS else partition
    if (experiment.get('MODE')!=expected_mode or experiment.get('SPLIT_PASS')!='gi' or
            experiment.get('WIDTH')!=opts['width'] or experiment.get('HEIGHT')!=opts['width']*9//16 or
            experiment.get('GI')!=opts['gi']):
        raise ValueError('Host options and GPU GI partition plan disagree')
    if partition=='adaptive':
        expected = dict(SPLIT=25,SEGMENTS=4,LOCAL_PRIMARY=1,WIDE=1,POSE=1,STREAM=int(not opts.get('no_stream')))
    elif partition=='bottom':
        expected = dict(SPLIT=opts.get('worker_percent',50),LOCAL_PRIMARY=int(not opts.get('full_primary')))
        if opts.get('copy_segments') is not None:
            expected['SEGMENTS'] = opts['copy_segments']
        if opts.get('direct_copy'):
            expected['DIRECT_COPY'] = 1
    elif partition in STRIPE_ROWS:
        expected = dict(STRIPE=STRIPE_ROWS[partition])
    else:
        expected = {}
    controls = ('SPLIT','STRIPE','SEGMENTS','LOCAL_PRIMARY','WIDE','POSE','STREAM','DIRECT_COPY')
    if any(experiment.get(k)!=expected.get(k) for k in controls):
        raise ValueError(f'Inconsistent controls for {partition} GI partition')

    fallback = plan.get('fallback',False)
    if allow_test_fallback and (fallback is not True or not opts.get('test') or
                                not opts.get('probe_worker') or not plan.get('worker_probe')):
        raise ValueError('Expected an isolated failed worker preflight')
    if fallback and (not opts['single'] or (opts.get('test') and not allow_test_fallback) or opts.get('require_dual')):
        raise ValueError('Unexpected single GPU fallback')
    if partition=='single' and not fallback and opts.get('partition','adaptive')!='adaptive':
        raise ValueError('A dual GPU partition was selected for single GPU')
    roles = ('master',) if partition=='single' else ('master','worker')
    for role in roles:
        luid = experiment.get(role.upper())
        if not isinstance(luid,str) or not re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{8}',luid):
            raise ValueError(f'Missing or invalid {role} adapter LUID')
    if partition=='single' and experiment.get('WORKER') is not None:
        raise ValueError('Unexpected worker in single GPU plan')
    if partition!='single' and experiment['MASTER'].lower()==experiment['WORKER'].lower():
        raise ValueError('Master and worker adapter LUIDs must be distinct')

    # Only use adapter identities saved with this run. An old LUID cannot
    # be correlated reliably with an inventory taken in a different session.
    if 'adapter_pci' in plan:
        pci = plan['adapter_pci']
        if not isinstance(pci,dict):
            raise ValueError('Invalid recorded render PCI addresses')
        for role in roles:
            bus = pci.get(role)
            if not isinstance(bus,str) or not re.fullmatch(r'[0-9a-fA-F]{2}:[01][0-9a-fA-F]\.[0-7]',bus):
                raise ValueError(f'Missing or invalid recorded {role} render PCI address')
        if partition=='single' and pci.get('worker') is not None:
            raise ValueError('Unexpected worker render PCI address in single GPU plan')
        if partition!='single' and pci['master'].lower()==pci['worker'].lower():
            raise ValueError('Master and worker share a physical render PCI address')


def worker_rows(height, percent):
    return min(height-1,max(1,(height*percent+50)//100))


def check_split(split, opts, reset=False):
    height = opts['width']*9//16
    mode = partition_mode(opts)
    if mode=='single':
        valid = split==height
    elif mode=='sample':
        valid = split==0
    elif mode=='bottom':
        valid = split==height-worker_rows(height,opts.get('worker_percent',50))
    elif mode in STRIPE_ROWS:
        stripe = STRIPE_ROWS[mode]
        pairs, tail = divmod(height,2*stripe)
        # The worker owns the first stripe in each pair and any partial
        # first stripe at the end. C++ falls back to a half split if the
        # entire viewport fits in one stripe.
        worker = (height+1)//2 if height<=stripe else pairs*stripe+min(tail,stripe)
        valid = split==height-worker
    else:
        margin = (height+19)//20
        heavy = (opts.get('bounces') or 0)>=2 and opts.get('gi',0)>=4
        probe = worker_rows(height,12 if heavy else 5)
        valid = margin<=split<=height-min(margin,probe)
        if reset and opts.get('partition')=='adaptive':
            valid = split in (height-worker_rows(height,25),height-probe)
    if height<2 or not valid:
        raise ValueError(f'GPU split_y {split} does not match {mode} GI partition at height {height}')


def check_transport_pass(p, opts):
    if ('direct_copy' in opts or 'direct_copy' in p) and p.get('direct_copy')!=str(int(opts.get('direct_copy',False))):
        raise ValueError(f"Transfer queue mismatch at {p['key']}")
    if 'direct_copy' not in p and not TRANSPORT_COLUMNS.intersection(p) and not transport_control_requested(opts):
        return
    if not TRANSPORT_COLUMNS.issubset(p) or any(p[k] is None for k in TRANSPORT_COLUMNS):
        raise ValueError(f"Incomplete GPU transport telemetry at {p['key']}")
    try:
        counts = {k:int(p[k]) for k in TRANSPORT_ROWS}
        times = {k:float(p[k]) for k in TRANSPORT_TIMES}
    except (TypeError, ValueError) as error:
        raise ValueError(f"Invalid GPU transport telemetry at {p['key']}") from error
    if any(not math.isfinite(t) or t<0 for t in times.values()):
        raise ValueError(f"Invalid GPU transport timing at {p['key']}")

    mode = partition_mode(opts)
    if mode=='single':
        if any(counts.values()) or any(times.values()):
            raise ValueError(f"Worker transport recorded in single GPU trace at {p['key']}")
        return

    height = opts['width']*9//16
    worker = height-int(p['split_y'])
    adaptive = mode=='adaptive'
    local = adaptive or (mode=='bottom' and not opts.get('full_primary'))
    segments = 4 if adaptive else opts.get('copy_segments') or 1
    parts = min(worker,segments)
    tail = 0
    if adaptive and not opts.get('no_stream') and parts==4:
        # Equivalent to transfer_detail::Layout::tail: reserve a seventh
        # of the worker rows, plus any excess over three allocated pieces.
        tail = max((worker+6)//7,worker-3*((height+3)//4))
    expected = dict(worker_primary_rows=worker if local else height,copy_segments=parts,tail_rows=tail)
    if counts!=expected:
        raise ValueError(f"Unexpected worker Primary or transfer layout at {p['key']}: {counts}, expected {expected}")
    if any(times[k]<=0 for k in ('worker_primary_ms','worker_gi_end_ms','export_begin_ms')):
        raise ValueError(f"Missing worker Primary or transfer timestamp at {p['key']}")

    for early, total in [('early_export_ms','copy_out_ms'),('early_import_ms','copy_in_ms')]:
        value = float(p[total])
        # Different queues share calibrated QPC, but finite calibration
        # precision can put an early interval slightly over its GPU duration.
        if not math.isfinite(value) or value<0 or times[early]>value+max(.02,.02*value):
            raise ValueError(f"Early transfer exceeds measured {total} at {p['key']}")


def check_payload_pass(p, opts):
    if 'round_gi' in opts or 'round_gi' in p:
        expected = '1' if opts.get('round_gi',False) else '0'
        if p.get('round_gi')!=expected:
            raise ValueError(f"GPU round_gi mismatch at {p['key']}: expected {expected}")
    if 'packed_gi' not in opts and not PAYLOAD_COLUMNS.intersection(p):
        return
    if not PAYLOAD_COLUMNS.issubset(p) or any(p[k] is None for k in PAYLOAD_COLUMNS):
        raise ValueError(f"Incomplete GPU payload telemetry at {p['key']}")
    try:
        payload = int(p['payload_bytes'])
        pack_ms = float(p['pack_ms'])
    except (TypeError, ValueError) as error:
        raise ValueError(f"Invalid GPU payload telemetry at {p['key']}") from error
    packed = not opts['single'] and opts.get('packed_gi',False)
    height = opts['width']*9//16
    rows = 0 if opts['single'] else height-int(p['split_y'])
    expected = opts['width']*rows*(4 if packed else 8)
    if payload!=expected:
        raise ValueError(f"Incorrect payload_bytes at {p['key']}: {payload}, expected {expected}")
    if not math.isfinite(pack_ms) or (pack_ms<=0 if packed else pack_ms!=0):
        raise ValueError(f"Invalid pack_ms at {p['key']}")


def check_pass(r, p, prev, opts):
    entry = None
    level = int(r['level'])
    key = int(r['key'])
    expected_key = (8*int(r['tick'])+int(r['sub']) if opts['target'] else
                    8+int(r['frame'])%9999990)
    if (key != int(p['key']) or key != expected_key or
        int(r['target'])!=(30 if opts['capture'] else opts['target']) or
        not level or int(r['area'])<=0 or (not opts['natural'] and int(r['demo']))):
        raise ValueError(f'Host frame mismatch at {key}')
    if prev is None or int(r['frame'])!=int(prev['frame'])+1 or (r['level'],r['area'])!=(prev['level'],prev['area']):
        if r['reset']!='1':
            raise ValueError(f'History carried through load at {key}')
        entry = dict(tick=int(r['tick']),level=level,area=int(r['area']),
                     draw_ms=float(r['draw_ms']),interval_ms=float(r['interval_ms']))
    if (p['filter']!='1' or p['reset']!=r['reset'] or r['reset'] not in ('0','1') or
            p['temporal'] not in ('0','1') or (r['reset']=='1' and p['temporal']!='0')):
        raise ValueError(f'History/filter mismatch at {key}')
    expected = '0' if opts['single'] else p['temporal']
    if p['resolve']!=expected:
        raise ValueError(f'Unexpected history resolve at {key}')
    keep = p.get('keep_split','0')
    if 'fast_rebalance' in p or 'rate_recovered' in p or opts.get('fast_rebalance'):
        fast = opts.get('fast_rebalance',False)
        if (p.get('fast_rebalance')!=str(int(fast)) or p.get('rate_recovered') not in ('0','1') or
                (fast and not {'payload_bytes','worker_ready_ms','master_ready_ms','pose_cut'}.issubset(p)) or
                (p['rate_recovered']=='1' and (not fast or r['reset']=='1' or p.get('pose_cut')!='0'))):
            raise ValueError(f'Invalid fast rebalance trace at {key}')
    if keep not in ('0','1') or (keep=='1' and (
            entry is not None or not (opts.get('realtime') or opts.get('snapshot_gap')) or r['reset']!='1' or
            partition_mode(opts)!='adaptive' or int(r['tick'])-int(prev['tick'])<=2 or
            r['demo']!=prev['demo'] or 'master_ready_ms' not in p)):
        raise ValueError(f'Unexpected retained partition at {key}')
    check_split(int(p['split_y']),opts,r['reset']=='1' and keep=='0')
    keys = ['gi_ms']
    # Older captures predate calibrated ready times. Accept those only when
    # the entire group is absent, never a partial or broken measurement.
    ready = {'master_ready_ms','worker_ready_ms','pose_cut'}
    if ready.intersection(p) or TRANSPORT_COLUMNS.intersection(p):
        if not ready.issubset(p) or any(p[k] is None for k in ready):
            raise ValueError(f'Incomplete GPU readiness at {key}')
        keys.append('master_ready_ms')
        if opts['single']:
            if float(p['worker_ready_ms'])!=0:
                raise ValueError(f'Unexpected worker ready time at {key}')
        else:
            keys.append('worker_ready_ms')
        if p['pose_cut'] not in ('0','1') or (p['pose_cut']=='1' and (
                opts['single'] or opts.get('partition')!='adaptive' or r['reset']=='1')):
            raise ValueError(f'Unexpected pose cut at {key}')
    if opts['single']:
        if any(float(p[k])!=0 for k in WORKER_PASSES):
            raise ValueError(f'Worker pass in single GPU trace at {key}')
    else:
        keys.extend(WORKER_PASSES)
    if any(not (0 < float(p[k]) < 30000) for k in keys):
        raise ValueError(f'Missing GPU pass at {key}')
    check_transport_pass(p,opts)
    check_payload_pass(p,opts)
    if entry is not None:
        # A load can dominate the slowest frame even when the pass median
        # barely changes. Preserve the actual matched timestamps for diagnosis.
        fields = ('gi_ms','worker_gi_ms','copy_out_ms','copy_in_ms','merge_ms',
                  'pack_ms','worker_primary_ms','master_ready_ms','worker_ready_ms')
        entry.update(frame=int(r['frame']),key=key,
                     gpu={k:float(p[k]) for k in fields if k in p})
    return entry


def transport_report(passes):
    result = dict(frames=len(passes))
    if 'merge_ms' in passes[0]:
        result['mean_merge_ms'] = statistics.mean(float(p['merge_ms']) for p in passes)
    if PAYLOAD_COLUMNS.issubset(passes[0]):
        payload = [int(p['payload_bytes']) for p in passes]
        result['payload_bytes_range'] = [min(payload),max(payload)]
        result['payload_bytes_total'] = sum(payload)
        result['mean_payload_bytes'] = statistics.mean(payload)
        result['mean_pack_ms'] = statistics.mean(float(p['pack_ms']) for p in passes)
    if not TRANSPORT_COLUMNS.intersection(passes[0]):
        return result
    if 'direct_copy' in passes[0] and int(passes[0]['copy_segments']):
        result['queue'] = 'DIRECT' if passes[0]['direct_copy']=='1' else 'COPY'
    for key in TRANSPORT_ROWS:
        values = [int(p[key]) for p in passes]
        result[f'{key}_range'] = [min(values),max(values)]
    for key in (*TRANSPORT_TIMES,'copy_out_ms','copy_in_ms'):
        result[f'mean_{key}'] = statistics.mean(float(p[key]) for p in passes)
    for phase, total in [('export','copy_out_ms'),('import','copy_in_ms')]:
        active = result[f'mean_{total}']
        result[f'early_{phase}_fraction'] = result[f'mean_early_{phase}_ms']/active if active else None
    # Only the interval after *both* independent branches have reached
    # their endpoints can be attributed to the remaining return path.
    # This includes waits and synchronization, not just active COPY work.
    if result['copy_segments_range'][0] and 'worker_ready_ms' in passes[0]:
        residual = sorted(max(0.,float(p['worker_ready_ms'])-
                              max(float(p['master_ready_ms']),float(p['worker_gi_end_ms']))) for p in passes)
        result['post_gi_wait'] = dict(mean_ms=statistics.mean(residual),p50_ms=statistics.median(residual),
                                      p95_ms=residual[math.ceil(.95*len(residual))-1],
                                      frames=sum(wait>0 for wait in residual))
    return result


def recovery_events(active, passes):
    """Audit the worker rates used for large corrections against the paired CSV."""
    events=[]
    prior=[]
    for i,(r,p) in enumerate(zip(active,passes)):
        if p['reset']=='1' or p['pose_cut']=='1':
            prior.clear()
        if p['pose_cut']=='1':
            continue
        payload=int(p['payload_bytes'])
        gi=float(p['worker_gi_ms'])/payload
        out=float(p['copy_out_ms'])/payload
        if p['rate_recovered']=='1':
            # The CSV rounds the durations. Both changes must use one reference.
            ref=next(((tick,g/gi,c/out) for tick,g,c in reversed(prior)
                      if g>=gi*(2-1e-8) and c>=out*(3-1e-8)),None)
            if not ref or float(p['worker_ready_ms'])*2>float(p['master_ready_ms'])*(1+1e-8):
                raise ValueError(f"Unsubstantiated fast rebalance at {r['tick']}")
            event=dict(tick=int(r['tick']),reference_tick=ref[0],gi_rate_ratio=ref[1],
                       export_rate_ratio=ref[2],split_y=int(p['split_y']))
            if i+1<len(passes) and passes[i+1]['reset']=='0' and passes[i+1]['pose_cut']=='0':
                after=passes[i+1]
                event.update(next_split_y=int(after['split_y']),
                             next_gap_ms=float(after['master_ready_ms'])-float(after['worker_ready_ms']))
            events.append(event)
            prior.clear()
        prior.append((int(r['tick']),gi,out))
        prior=prior[-2:]
    return events


def balance_report(active, passes):
    # Work from the already paired rows. In particular, do not allow an
    # unpaired WM_CLOSE subframe to complete a streak at the end of the run.
    by_serial = {int(p['serial']):r for r,p in zip(active,passes)}
    settings = dict(threshold=.05,consecutive=3)
    report = dict(settings=settings,retained_splits=sum(p.get('keep_split')=='1' for p in passes))
    if 'rate_recovered' in passes[0]:
        report['rate_recovery_ticks'] = [int(r['tick']) for r,p in zip(active,passes) if p['rate_recovered']=='1']
        if passes[0]['fast_rebalance']=='1':
            report['rate_events'] = recovery_events(active,passes)
    times = [(float(p['master_ready_ms']),float(p['worker_ready_ms'])) for p in passes]
    delays = sorted(abs(a-b) for a,b in times)
    report['ready_gap'] = dict(frames=len(times),worker_later=sum(b>a for a,b in times),
                               p50_ms=statistics.median(delays),p95_ms=delays[math.ceil(.95*len(times))-1],
                               under_5pct=sum(convergence.relative_gap(a,b)<.05 for a,b in times))
    for event,other in [('pose_cut','reset'),('reset','pose_cut')]:
        frames = [convergence.Frame(int(p['serial']),convergence.relative_gap(a,b),
                  p[event]=='1',int(p['key']),other if p[other]=='1' else None) for p,(a,b) in zip(passes,times)]
        result = convergence.analyze(frames,**settings)
        for item in result['events']:
            row = by_serial[item['cut_frame']]
            item.update({k:int(row[k]) for k in ('tick','level','area')})
        report[event] = result
    return report


def verify_gap(rows, passes, opts, logic):
    gap = opts['snapshot_gap']
    ticks = opts['ticks']
    check_snapshot_gap(gap,ticks,opts['capture'],opts.get('capture_start'))
    if (not logic or opts.get('natural') or opts.get('fixed_work') or opts.get('realtime') or
            opts['target']!=30 or partition_mode(opts) not in ('adaptive','single')):
        raise ValueError('Expected a scripted lockstep snapshot gap')
    # This capture has backpressure. Check the update sequence, not its rate.
    check_clock((dict(t,sub=0,target=0,alpha=1) for t in logic),ticks)
    if [int(r['tick']) for r in rows] != [i for i in range(1,ticks+1) if i not in (gap,gap+1)]:
        raise ValueError('Unexpected missing or extra snapshot')
    for r in rows:
        t = logic[int(r['tick'])-1]
        if (int(r['sub']) or float(r['alpha'])!=1 or int(r['target'])!=30 or
                any(int(r[k])!=int(t[k]) for k in ('level','area','in_level')) or
                not abs(float(r['logic_ms'])-float(t['logic_ms']))<.00001):
            raise ValueError('Capture does not match the published snapshot')
    paired = {int(p['key'])//8:p for p in passes}
    expected = range(opts['capture_start'],ticks+1)
    if not all(i in paired for i in expected if i not in (gap,gap+1)):
        raise ValueError('Snapshot gap must be inside an active capture')
    section = logic[opts['capture_start']-1:]
    if (len({(r['level'],r['area']) for r in section})!=1 or
            any(int(b['in_level'])!=int(a['in_level'])+1 for a,b in zip(section,section[1:]))):
        raise ValueError('Snapshot gap crossed a scene transition')
    resumed = paired[gap+2]
    if (resumed['reset']!='1' or resumed['temporal']!='0' or resumed['resolve']!='0' or
            resumed.get('keep_split')!=str(int(not opts['single'])) or
            any(paired[t]['temporal']!='1' for t in (gap-1,gap+3))):
        raise ValueError('Missing history reset, retained partition or history recovery')
    return dict(updates=ticks,draws=len(rows),replaced=[gap,gap+1],resumed=gap+2,
                split_before=int(paired[gap-1]['split_y']),split_after=int(resumed['split_y']),
                retained=resumed['keep_split']=='1')


def verify(rows, passes, opts, logic=None):
    if [int(r['frame']) for r in rows] != list(range(len(rows))):
        raise ValueError('Missing host frame')
    if any((int(a['tick']),int(a['sub'])) >= (int(b['tick']),int(b['sub']))
           for a,b in zip(rows,rows[1:])):
        raise ValueError('Non-monotonic game time')
    active = [r for r in rows if int(r['key'])]
    if not active or len(active)!=len(passes):
        raise ValueError('Unpaired frames')
    widths = check_window(active,opts)
    if int(rows[-1]['tick']) < opts['ticks']:
        raise ValueError('Early exit')
    gap = opts.get('snapshot_gap')
    if gap is None and opts['capture'] and [int(r['tick']) for r in rows] != list(range(1,opts['ticks']+1)):
        raise ValueError('Capture skipped a game update')
    if opts.get('fixed_work') and (len(rows)!=opts['ticks'] or any(
            int(r['tick'])!=i or int(r['sub']) or float(r['alpha'])!=1 for i,r in enumerate(rows,1))):
        raise ValueError('Expected one complete render per simulation update')
    splits = []
    cuts = []
    prev = None
    for r,p in zip(active,passes):
        entry = check_pass(r,p,prev,opts)
        if entry:
            cuts.append(entry)
        prev = r
        splits.append(int(p['split_y']))
    temporal = sum(int(p['temporal']) for p in passes)
    if temporal==0:
        raise ValueError('No temporal accumulation')
    window = rows[int(active[0]['frame']):int(active[-1]['frame'])+1]
    result = dict(entries=cuts,client_widths=widths,temporal=temporal,filtered=len(active),split_range=[min(splits),max(splits)],
                  levels={level:stats([r for r in active if r['level']==level])
                          for level in sorted({r['level'] for r in active})})
    if gap is not None:
        result['snapshot_gap'] = verify_gap(rows,passes,opts,logic)
    if not opts['capture']:
        result.update(gameplay=stats(window),active=stats(active))
        pipeline = analyze_pipeline(active,passes,opts['single'])
        if pipeline is not None:
            result['pipeline'] = pipeline
        entry_frames = {e['frame'] for e in cuts}
        remaining = [r for r in active if int(r['frame']) not in entry_frames]
        result['after_entry'] = stats(remaining) if remaining else None
        result['pacing']=pacing([r for r in active if 5<int(r['in_level'])<215])
        if not opts['target']:
            result['clock']=(check_realtime(rows,logic,opts['ticks']) if opts.get('realtime')
                             else check_clock(rows,opts['ticks']))
            result['active_draw_ms']=statistics.mean(float(r['draw_ms']) for r in active)
            result['scene_updates']=[(c['tick'],c['level'],c['area']) for c in cuts]
    return result


def check_borderless(log, opts):
    observed = []
    for line in log.splitlines():
        if not line.startswith('Host borderless '):
            continue
        match = re.fullmatch(r'Host borderless tick=(\d+) before=([01]) after=([01]) '
                             r'width=(\d+) height=(\d+) ok=1',line)
        if not match:
            raise ValueError(f'Borderless transition failed: {line}')
        observed.append(tuple(map(int,match.groups())))
    w, h = opts['width'],opts['width']*9//16
    initial = int(opts.get('borderless',False))
    expected = [(245,initial,1-initial,w,h),(300,1-initial,initial,w,h)]
    if observed!=expected:
        raise ValueError(f'Unexpected borderless transition sequence: {observed}')
    return [dict(tick=t,before=a,after=b,width=w,height=h) for t,a,b,w,h in observed]


def audit_import_frame(folder, tick, split, width, height, spp):
    packed_rows = height-split
    if not 1<=packed_rows<=height:
        raise ValueError(f'Tick {tick} has invalid packed import height {packed_rows}')
    pixels = width*packed_rows
    packed = folder/f'gpu-{tick}-import.rgba16f'
    hits = folder/f'gpu-{tick}-hits.r32s'
    for path, bytes_per_pixel in ((packed,8),(hits,4)):
        try:
            size = path.stat().st_size
        except OSError as error:
            raise ValueError(f'Tick {tick} cannot read import audit file {path}') from error
        if size!=pixels*bytes_per_pixel:
            raise ValueError(f'Tick {tick} import audit byte count mismatch for {path.name}: '
                             f'{size}, expected {pixels*bytes_per_pixel}')

    args = [ROOT/'build/gi_range.exe',str(width),str(packed_rows),'--verify-alpha',str(spp),packed,hits]
    run = subprocess.run(args,capture_output=True,encoding='utf-8',errors='replace',timeout=120)
    try:
        metric = json.loads(run.stdout)
    except (ValueError,TypeError) as error:
        raise ValueError(f'Tick {tick} gi_range failed (exit {run.returncode}): '
                         f'{run.stderr.strip() or "missing JSON report"}') from error
    if not isinstance(metric,dict):
        raise ValueError(f'Tick {tick} invalid gi_range report')
    expected = dict(width=width,height=packed_rows,files=1,pixels=pixels)
    if any(type(metric.get(k)) is not int or metric[k]!=v for k,v in expected.items()):
        raise ValueError(f'Tick {tick} gi_range dimensions or pixel count mismatch')
    counts = ('hits','misses','alpha_mismatches','nonfinite_pixels','negative_pixels','above_one_pixels')
    if (any(type(metric.get(k)) is not int or not 0<=metric[k]<=pixels for k in counts) or
            metric['hits']+metric['misses']!=pixels):
        raise ValueError(f'Tick {tick} invalid gi_range hit, miss or error counts')
    first = metric.get('first_mismatch_index')
    if metric['alpha_mismatches']:
        valid_index = type(first) is int and 0<=first<pixels
    else:
        valid_index = 'first_mismatch_index' in metric and first is None
    if not valid_index:
        raise ValueError(f'Tick {tick} invalid gi_range first mismatch index {first!r}')
    if run.returncode or metric['alpha_mismatches'] or metric['nonfinite_pixels']:
        detail = f", first_mismatch_index={first}" if first is not None else ''
        raise ValueError(f"Tick {tick} import audit failed (exit {run.returncode}): "
                         f"alpha_mismatches={metric['alpha_mismatches']}, "
                         f"nonfinite_pixels={metric['nonfinite_pixels']}{detail}")

    rgb_fields = ('r11g11b10_rgb_rmse','r11g11b10_rgb_max_abs_error')
    for key in rgb_fields:
        value = metric.get(key)
        if type(value) not in (int,float) or not math.isfinite(value) or value<0:
            raise ValueError(f'Tick {tick} missing or invalid gi_range {key}')
    rgb_max = metric.get('rgb_max')
    if not isinstance(rgb_max,list) or len(rgb_max)!=3 or any(
            type(v) not in (int,float) or not math.isfinite(v) for v in rgb_max):
        raise ValueError(f'Tick {tick} missing or invalid gi_range rgb_max')
    return dict(tick=tick,rows=packed_rows,pixels=pixels,rgb_max=rgb_max,
                **{k:metric[k] for k in (*counts,'first_mismatch_index',*rgb_fields)})


def audit_captures(passes, planned, label):
    captures = {}
    for p in passes:
        tick = int(p['key'])//8
        if tick not in planned:
            continue
        if tick in captures:
            raise ValueError(f'Tick {tick} has duplicate {label} audit capture keys')
        captures[tick] = int(p['split_y'])
    if not captures:
        raise ValueError(f'{label.capitalize()} audit found no active GPU frames at scheduled capture ticks')
    return sorted(captures.items())


def audit_import(folder, passes, opts):
    planned = capture_ticks(opts['ticks'],opts['capture'],opts.get('capture_start'))
    width, spp = opts['width'],opts['gi']
    if opts['single'] or not planned or width<1 or not 1<=spp<=32:
        raise ValueError('Import audit requires a dual GPU capture and GI SPP in 1..32')
    height = width*9//16
    frames = [audit_import_frame(folder,tick,split,width,height,spp)
              for tick,split in audit_captures(passes,planned,'import')]
    counts = ('pixels','hits','misses','alpha_mismatches','nonfinite_pixels','negative_pixels','above_one_pixels')
    return dict(width=width,spp=spp,frame_count=len(frames),frames=frames,
                **{k:sum(f[k] for f in frames) for k in counts},
                rgb_max=[max(f['rgb_max'][i] for f in frames) for i in range(3)],
                max_r11g11b10_rgb_rmse=max(f['r11g11b10_rgb_rmse'] for f in frames),
                max_r11g11b10_rgb_max_abs_error=max(f['r11g11b10_rgb_max_abs_error'] for f in frames))


PRIMARY_ERRORS = ('id_mismatches','depth_mismatches','normal_mismatches','nonfinite_pixels')
PRIMARY_MAXIMA = ('max_depth_abs','max_normal_abs')


def check_primary_audit_setting(opts, experiment):
    enabled = opts.get('audit_primary',False)
    flag = experiment.get('AUDIT_PRIMARY')
    if type(enabled) is not bool or (enabled and (type(flag) is not int or flag!=1)) or (
            not enabled and 'AUDIT_PRIMARY' in experiment):
        raise ValueError('Inconsistent Primary audit settings')
    if enabled and (not opts.get('test') or opts.get('natural') or opts['single'] or
                    not opts['capture'] or opts.get('packed_gi')):
        raise ValueError('Primary audit requires an unpacked scripted dual GPU capture')
    return enabled


def audit_primary_frame(folder, tick, width, rows, global_y, *, check_coverage=False,slot_count=None):
    if rows<1 or global_y<0:
        raise ValueError(f'Tick {tick} has invalid Primary capture rows {rows} at y={global_y}')
    pixels = width*rows
    bases = [folder/f'gpu-{tick}-{role}' for role in ('master','worker')]
    for base in bases:
        for suffix, stride in (('id.r32s',4),('depth.r32f',4),('normal.rgba16f',8)):
            path = base.with_name(f'{base.name}-{suffix}')
            try:
                size = path.stat().st_size
            except OSError as error:
                raise ValueError(f'Tick {tick} cannot read Primary audit file {path}') from error
            if size!=pixels*stride:
                raise ValueError(f'Tick {tick} Primary audit byte count mismatch for {path.name}: '
                                 f'{size}, expected {pixels*stride}')
    args = [ROOT/'build/primary_diff.exe',str(width),str(rows),*bases]
    if check_coverage:
        args.append(folder/f'gpu-{tick}.rgba16f')
    if slot_count is not None:
        args.extend(['--slots',str(slot_count)])
    try:
        run = subprocess.run(args,capture_output=True,encoding='utf-8',errors='replace',timeout=120)
    except (OSError,subprocess.TimeoutExpired) as error:
        raise ValueError(f'Tick {tick} could not run primary_diff: {error}') from error
    try:
        metric = json.loads(run.stdout)
    except (ValueError,TypeError) as error:
        raise ValueError(f'Tick {tick} primary_diff failed (exit {run.returncode}): '
                         f'{run.stderr.strip() or "missing JSON report"}') from error
    if not isinstance(metric,dict):
        raise ValueError(f'Tick {tick} invalid primary_diff report')

    counts = ('hits','misses',*PRIMARY_ERRORS)
    details = ', '.join(f'{key}={metric.get(key)!r}' for key in (*counts,*PRIMARY_MAXIMA))
    first = metric.get('first_mismatch_index')
    has_location = type(first) is int and 0<=first<pixels
    if has_location:
        y, x = divmod(first,width)
        details += f', first_mismatch_index={first}, first_mismatch_global=(x={x}, y={y+global_y})'
    else:
        details += f', first_mismatch_index={first!r}'
    expected = dict(width=width,rows=rows,pixels=pixels)
    if any(type(metric.get(k)) is not int or metric[k]!=v for k,v in expected.items()):
        raise ValueError(f'Tick {tick} primary_diff dimensions or pixel count mismatch: {details}')
    if (any(type(metric.get(k)) is not int or not 0<=metric[k]<=pixels for k in counts) or
            metric['hits']+metric['misses']!=pixels):
        raise ValueError(f'Tick {tick} invalid primary_diff counts: {details}')
    if any(type(metric.get(k)) not in (int,float) or not math.isfinite(metric[k]) or metric[k]<0
           for k in PRIMARY_MAXIMA):
        raise ValueError(f'Tick {tick} invalid primary_diff error range: {details}')
    mismatch = any(metric[k] for k in PRIMARY_ERRORS)
    if 'first_mismatch_index' not in metric or (not has_location if mismatch else first is not None):
        raise ValueError(f'Tick {tick} invalid primary_diff first mismatch index: {details}')
    if run.returncode or mismatch or any(metric[k] for k in PRIMARY_MAXIMA):
        raise ValueError(f'Tick {tick} Primary audit failed (exit {run.returncode}): {details}')
    extra = {}
    if slot_count is not None:
        hits = metric.get('slot_hits')
        if (not isinstance(hits,list) or len(hits)!=slot_count or not hits or
                any(type(n) is not int or n<0 for n in hits) or sum(hits)!=metric['hits']):
            raise ValueError(f'Tick {tick} invalid DXR slot hit counts')
        extra['slot_hits'] = hits
    if check_coverage:
        upper = metric.get('upper_hits')
        if (metric.get('mask_mismatches')!=0 or type(upper) is not int
                or not 0<=upper<=min(metric['hits'],width*(rows//2))
                or metric['hits']-upper>width*(rows-rows//2)):
            raise ValueError(f'Tick {tick} inconsistent Primary/GI hit coverage')
        extra.update(upper_hits=upper,lower_hits=metric['hits']-upper,coverage=metric['hits']/pixels,
                     mask_mismatches=0)
    return dict(tick=tick,rows=rows,global_y=global_y,pixels=pixels,**extra,
                **{k:metric[k] for k in (*counts,*PRIMARY_MAXIMA,'first_mismatch_index')})


def audit_primary(folder, passes, opts, *, slot_counts=None):
    planned = capture_ticks(opts['ticks'],opts['capture'],opts.get('capture_start'))
    width = opts['width']
    height = width*9//16
    if opts['single'] or not planned or height<1:
        raise ValueError('Primary audit requires a dual GPU capture')
    mode = partition_mode(opts)
    local = mode=='adaptive' or (mode=='bottom' and not opts.get('full_primary'))
    frames = []
    for tick, split in audit_captures(passes,planned,'primary'):
        start = split if local else 0
        kwargs = dict(slot_count=slot_counts[tick]) if slot_counts is not None else {}
        if opts.get('audit_camera') and opts.get('bounces') and not start:
            frames.append(audit_primary_frame(folder,tick,width,height,0,check_coverage=True,**kwargs))
        else:
            frames.append(audit_primary_frame(folder,tick,width,height-start,start,**kwargs))
    totals = ('pixels','hits','misses',*PRIMARY_ERRORS)
    return dict(width=width,frame_count=len(frames),frames=frames,
                **{key:sum(f[key] for f in frames) for key in totals},
                **{key:max(f[key] for f in frames) for key in PRIMARY_MAXIMA})


def output_buffers(log, width, single):
    """Count complete view allocations for the host's fixed internal size."""
    expected = f'Render buffer: {width}X{width*9//16}'
    entries = [line.strip() for line in log.splitlines() if line.lstrip().startswith('Render buffer:')]
    views = 1 if single else 2
    if len(entries) < views or any(line != expected for line in entries):
        raise ValueError(f'Render buffer mismatch: expected at least {views} lines of {expected}')
    # Legacy stdout has no device identifier. Only the aggregate is known.
    return dict(views=views, creations=len(entries), extra_creations=len(entries)-views)


HISTORY_COUNTS = ('pixels','hits','reused','moved_to_worker','moved_to_master',
                  'reused_to_worker','reused_to_master','motion_crossed')


def check_history_setting(opts, experiment):
    enabled = opts.get('audit_history',False)
    if type(enabled) is not bool or ('AUDIT_HISTORY' in experiment)!=enabled:
        raise ValueError('Inconsistent history audit settings')
    if enabled and (type(experiment['AUDIT_HISTORY']) is not int or experiment['AUDIT_HISTORY']!=1 or
                    not opts.get('test') or opts.get('natural') or opts['single'] or not opts.get('bounces') or
                    opts.get('partition')!='adaptive' or opts['capture']!=1 or opts.get('packed_gi') or
                    (opts.get('capture_start') or 1)>=opts['ticks'] or experiment.get('DENOISE')!=1):
        raise ValueError('History audit requires consecutive adaptive dual path captures')
    return enabled


def history_pair(folder, width, height, samples, previous, current):
    tick, split = current
    before, old = previous
    args = [ROOT/'build/history_diff.exe',str(width),str(height),str(samples),str(old),str(split),
            folder/f'gpu-{before}',folder/f'gpu-{tick}']
    proc = subprocess.run(args,capture_output=True,text=True,timeout=120)
    if proc.returncode:
        raise ValueError(f'Tick {tick} history audit failed: {proc.stderr.strip()}')
    counts = json.loads(proc.stdout)
    if (not isinstance(counts,dict) or
            any(type(counts.get(k)) is not int or not 0<=counts[k]<=width*height for k in HISTORY_COUNTS) or
            counts['pixels']!=width*height or counts['hits']<counts['reused'] or
            counts['moved_to_worker']!=width*max(0,old-split) or
            counts['moved_to_master']!=width*max(0,split-old) or
            counts['reused_to_worker']+counts['reused_to_master']>counts['reused'] or
            counts['motion_crossed']>counts['reused'] or
            counts['reused_to_worker']>width*(height-split) or counts['reused_to_master']>width*split):
        raise ValueError(f'Tick {tick} inconsistent history counts')
    return dict(previous_tick=before,tick=tick,previous_split=old,split_y=split,
                **{k:counts[k] for k in HISTORY_COUNTS})


def history_reset(folder, width, height, samples, tick):
    args = [ROOT/'build/history_diff.exe',str(width),str(height),str(samples),'--reset',folder/f'gpu-{tick}']
    proc = subprocess.run(args,capture_output=True,text=True,timeout=120)
    if proc.returncode:
        raise ValueError(f'Tick {tick} reset audit failed: {proc.stderr.strip()}')
    counts = json.loads(proc.stdout)
    if (not isinstance(counts,dict) or type(counts.get('pixels')) is not int or
            counts['pixels']!=width*height or type(counts.get('hits')) is not int or
            not 0<=counts['hits']<=counts['pixels']):
        raise ValueError(f'Tick {tick} inconsistent reset counts')
    return dict(tick=tick,pixels=counts['pixels'],hits=counts['hits'])


def check_merged_rows(folder, tick, width, height, split, temporal):
    """Compare the uncompressed worker import with the merged GI before reprojection."""
    imported = folder/f'gpu-{tick}-import.rgba16f'
    suffix = '-batch' if temporal else ''  # Reset frames skip the temporal pass entirely.
    merged = folder/f'gpu-{tick}{suffix}.rgba16f'
    stride = width*8
    if (not 0<split<height or imported.stat().st_size!=(height-split)*stride or
            merged.stat().st_size!=height*stride):
        raise ValueError(f'Tick {tick} incomplete merge capture')
    with imported.open('rb') as source, merged.open('rb') as target:
        target.seek(split*stride)
        for y in range(split,height,32):
            size = stride*min(32,height-y)
            a,b = source.read(size),target.read(size)
            if len(a)!=size or len(b)!=size:
                raise ValueError(f'Tick {tick} short merge read')
            if a!=b:
                offset = next(i for i,(before,after) in enumerate(zip(a,b)) if before!=after)
                x = (offset%stride)//8
                channel = 'RGBA'[(offset%8)//2]
                raise ValueError(f'Tick {tick} merge mismatch at ({x},{y+offset//stride}) channel {channel}')
    return width*(height-split)


def audit_history(folder, passes, opts):
    width = opts['width']
    height = width*9//16
    planned = capture_ticks(opts['ticks'],opts['capture'],opts.get('capture_start'))
    captured = audit_captures(passes,planned,'history')
    lookup = {int(p['key'])//8:p for p in passes}
    pairs, resets = [], []
    merge_pixels = 0
    previous = None
    payload = 0
    for tick,split in captured:
        row = lookup[tick]
        amount = int(row['payload_bytes'])
        if not 0<split<height or amount!=width*(height-split)*8:
            raise ValueError(f'Tick {tick} history transfer size mismatch')
        payload += amount
        temporal = row['temporal']=='1'
        if temporal!=(row['resolve']=='1') or (temporal and row['reset']=='1'):
            raise ValueError(f'Tick {tick} unexpected temporal resolve')
        if opts.get('audit_import'):
            merge_pixels += check_merged_rows(folder,tick,width,height,split,temporal)
        for suffix,stride in [('batch.rgba16f',8),('prev.rgba16f',8),('flow.rg16f',4)]:
            path = folder/f'gpu-{tick}-{suffix}'
            if (temporal and (not path.is_file() or path.stat().st_size!=width*height*stride)
                    or not temporal and path.exists()):
                raise ValueError(f'Tick {tick} missing, stale or incomplete history input {suffix}')
        if not temporal:
            resets.append(history_reset(folder,width,height,opts['gi'],tick))
        elif previous:
            if tick!=previous[0]+1:
                raise ValueError(f'Tick {tick} temporal resolve across an uncaptured gap')
            pairs.append(history_pair(folder,width,height,opts['gi'],previous,(tick,split)))
        previous = tick,split
    if not pairs:
        raise ValueError('No consecutive temporal pairs for history verification')
    return dict(captured=len(captured),pairs=pairs,reset_frames=resets,
                skipped_temporal_ticks=[r['tick'] for r in resets],
                merge_pixels_checked=merge_pixels,
                payload_bytes=payload,full_frame_bytes=width*height*8*len(captured),
                **{k:sum(r[k] for r in pairs) for k in HISTORY_COUNTS})


RESOURCE_KINDS = ('scene','view','texture','shader','mesh','instance')
RESOURCE_WORK = ('mesh_writes','instance_writes','rebinds','light_updates')
RESOURCE_LIFETIMES = tuple(f'{kind}_{field}' for kind in RESOURCE_KINDS
                           for field in ('created','dropped','live'))
RESOURCE_HEADER = ('key','lights',*RESOURCE_WORK,'bindings',*RESOURCE_LIFETIMES)
RESOURCE_CUMULATIVE = RESOURCE_WORK + tuple(f'{kind}_{field}' for kind in RESOURCE_KINDS
                                            for field in ('created','dropped'))


def audit_resources(path, rows):
    """Verify cumulative host bridge counters for every active frame."""
    active = (r for r in rows if int(r['key']))
    per_level = {}
    first = previous = None
    frames = 0
    with path.open(encoding='utf-8-sig',newline='') as source:
        reader = csv.reader(source,strict=True)
        if next(reader,None)!=list(RESOURCE_HEADER):
            raise ValueError('Invalid resources.csv header')
        for raw, frame in zip_longest(reader,active):
            if raw is None:
                raise ValueError(f"Missing resource audit row for active frame key {frame['key']}")
            if frame is None:
                raise ValueError(f'Unexpected resource audit row at CSV line {reader.line_num}')
            if len(raw)!=len(RESOURCE_HEADER) or any(not re.fullmatch(r'[0-9]+',v) for v in raw):
                raise ValueError(f'Invalid nonnegative resource counts at CSV line {reader.line_num}')
            current = dict(zip(RESOURCE_HEADER,map(int,raw)))
            key = current['key']
            if key!=int(frame['key']) or current['lights']!=int(frame['lights']):
                raise ValueError(f"Resource key or light count mismatch at active frame key {frame['key']}")
            if any(current[f'{kind}_live']!=current[f'{kind}_created']-current[f'{kind}_dropped']
                   for kind in RESOURCE_KINDS):
                raise ValueError(f'Unbalanced live resource counts at key {key}')
            if current['bindings']!=current['instance_live'] or current['rebinds']>current['instance_writes']:
                raise ValueError(f'Invalid instance bindings or rebind counts at key {key}')
            # The host emits one description for each static or dynamic draw.
            if not current['bindings'] or current['bindings']!=int(frame['static'])+int(frame['dynamic']):
                raise ValueError(f'Instance count differs from host draws at key {key}')
            if previous is not None and any(current[k]<previous[k] for k in RESOURCE_CUMULATIVE):
                raise ValueError(f'Resource audit cumulative count regressed at key {key}')
            writes = current['instance_writes'] - (previous['instance_writes'] if previous else 0)
            rebinds = current['rebinds'] - (previous['rebinds'] if previous else 0)
            # At startup and across inactive draws the counters also include
            # work omitted from the active-only trace.
            adjacent = previous and current['light_updates']==previous['light_updates']+1
            if writes<max(current['bindings'],rebinds) or (adjacent and writes!=current['bindings']):
                raise ValueError(f'Unexpected instance update count at key {key}')
            if current['light_updates']<=(previous['light_updates'] if previous else 0):
                raise ValueError(f'Light updates did not advance at key {key}')

            first = first or current
            previous = current
            frames += 1
            level = str(frame['level'])
            group = per_level.get(level)
            if group is None:
                group = dict(frames=0,first=current,peak={k:current[k] for k in RESOURCE_HEADER[1:]})
                per_level[level] = group
            else:
                for k,v in group['peak'].items():
                    group['peak'][k] = max(v,current[k])
            group['frames'] += 1
            group['last'] = current
    if not frames:
        raise ValueError('Resource audit found no active GPU frames')
    return dict(frames=frames,first=first,last=previous,
                cumulative={k:previous[k] for k in RESOURCE_CUMULATIVE},levels=per_level)


DEVICE_HEADER = ('key','master_luid','worker_luid','instances','unique_blas',
                 'raygen','miss','hit_groups','descriptors','samplers')


def check_device_audit_setting(opts, experiment):
    enabled = opts.get('audit_devices',False)
    flag = experiment.get('AUDIT_DEVICES')
    if type(enabled) is not bool or (enabled and (type(flag) is not int or flag!=1)) or (
            not enabled and 'AUDIT_DEVICES' in experiment):
        raise ValueError('Inconsistent device audit settings')
    if enabled and (opts.get('audit_resources') is not True or not opts.get('test') or
                    opts.get('natural') or opts['single'] or not opts['capture']):
        raise ValueError('Device audit requires a scripted dual GPU capture with resource auditing')
    return enabled


def audit_devices(path, passes, *, warm=0, experiment=None, resources=None):
    """Validate device audit rows already compared across both adapters."""
    active = (int(p['key']) for p in passes if int(p['key'])>0)
    luids = None
    frames = instances = hit_groups = 0
    preload = 0
    limits = {}
    with path.open(encoding='utf-8-sig',newline='') as source:
        reader = csv.reader(source,strict=True)
        if next(reader,None)!=list(DEVICE_HEADER):
            raise ValueError('Invalid gpu.devices.csv header')
        for raw, key in zip_longest(reader,active):
            if raw is None:
                raise ValueError(f'Missing device audit row for active GPU key {key}')
            if key is None:
                raise ValueError(f'Unexpected device audit row at CSV line {reader.line_num}')
            if len(raw)!=len(DEVICE_HEADER) or any(not re.fullmatch(r'[0-9]+',v) for v in raw):
                raise ValueError(f'Invalid decimal device audit data at CSV line {reader.line_num}')
            row = dict(zip(DEVICE_HEADER,map(int,raw)))
            if row['key']!=key:
                raise ValueError(f"Device audit key mismatch: expected {key}, got {row['key']}")
            pair = row['master_luid'],row['worker_luid']
            if pair[0]==pair[1] or any(not 0<luid<2**64 for luid in pair):
                raise ValueError(f'Invalid device audit LUIDs at key {key}')
            if luids is not None and pair!=luids:
                raise ValueError(f'Device audit LUIDs changed at key {key}')
            if not 0<row['unique_blas']<=row['instances']:
                raise ValueError(f'Invalid DXR instance or unique BLAS counts at key {key}')
            if row['raygen']!=5 or row['miss']!=2 or row['hit_groups']!=2*row['instances']:
                raise ValueError(f'Invalid DXR shader table counts at key {key}')
            if not row['descriptors'] or not row['samplers']:
                raise ValueError(f'Invalid DXR descriptor heap capacities at key {key}')

            luids = pair
            if preload < warm:
                if key!=7 or row['instances']!=1:
                    raise ValueError('Incorrect DXR warmup scene')
                preload += 1
                continue
            if resources is not None:
                binding = next(resources,None)
                if (binding is None or int(binding['key'])!=key or
                        row['instances']>int(binding['instance_live']) or
                        row['unique_blas']>int(binding['mesh_live'])):
                    raise ValueError(f'DXR scene exceeds live host resources at key {key}')
            frames += 1
            instances += row['instances']
            hit_groups += row['hit_groups']
            for field in ('unique_blas','descriptors','samplers'):
                value = row[field]
                bounds = limits.setdefault(f'{field}_range',[value,value])
                bounds[0] = min(bounds[0],value)
                bounds[1] = max(bounds[1],value)
    if not frames:
        raise ValueError('Device audit found no active GPU frames')
    if resources is not None and next(resources,None) is not None:
        raise ValueError('Unmatched host resources after device audit')
    if experiment is not None:
        for side,number in zip(('MASTER','WORKER'),luids):
            if experiment.get(side,'').upper()!=f'{number>>32:08X}-{number&0xffffffff:08X}':
                raise ValueError(f'Device audit disagrees with {side} adapter selection')
    return dict(frames=frames,warmup_frames=preload,instances=instances,hit_groups=hit_groups,
                master_luid=str(luids[0]),worker_luid=str(luids[1]),raygen=5,miss=2,**limits)


FILTER_HEADER = ('serial','key','slot','passes','groups_x','groups_y')


def check_filter_audit_setting(opts, experiment):
    enabled = opts.get('audit_filter',False)
    flag = experiment.get('AUDIT_FILTER')
    if type(enabled) is not bool or (enabled and (type(flag) is not int or flag!=1)) or (
            not enabled and 'AUDIT_FILTER' in experiment):
        raise ValueError('Inconsistent filter audit settings')
    if enabled and (not opts.get('test') or opts.get('natural') or not opts.get('capture') or
                    not opts.get('bounces') or opts.get('packed_gi') or experiment.get('DENOISE')!=1):
        raise ValueError('Filter audit requires an unpacked scripted path GI capture with denoising')
    return enabled


def filtered_capture(folder, tick, width, height):
    path = folder/f'gpu-{tick}-filtered.rgba16f'
    if not path.is_file() or path.stat().st_size!=8*width*height:
        raise ValueError(f'Tick {tick} missing or invalid filtered capture byte count: {path}')
    return path


def audit_filter(folder, gpu, opts, warm):
    """Audit the filter dispatch on every frame, including the preload."""
    planned = capture_ticks(opts['ticks'],opts['capture'],opts.get('capture_start'))
    width = opts['width']
    height = width*9//16
    groups_x,groups_y = (width+7)//8,(height+7)//8
    slots = set()
    frames = warmup_frames = 0
    with (folder/'gpu.filter.csv').open(encoding='utf-8-sig',newline='') as source:
        reader = csv.reader(source,strict=True)
        if next(reader,None)!=list(FILTER_HEADER):
            raise ValueError('Invalid gpu.filter.csv header')
        for raw, p in zip_longest(reader,gpu):
            if p is None:
                raise ValueError(f'Unexpected filter audit row at CSV line {reader.line_num}')
            serial,key = int(p['serial']),int(p['key'])
            if raw is None:
                raise ValueError(f'Missing filter audit row at GPU serial {serial}, key {key}')
            slot = -1 if opts['single'] else (serial-1)%3
            expected = (serial,key,slot,5,groups_x,groups_y)
            if raw!=[str(v) for v in expected]:
                raise ValueError(f'Filter dispatch mismatch at GPU serial {serial}, key {key}: '
                                 f'expected {expected}, got {raw}')
            preload = serial<=warm
            if (preload and key!=7) or (not preload and key<=7):
                raise ValueError(f'Unexpected filter warmup or active key at GPU serial {serial}, key {key}')
            warmup_frames += int(preload)
            frames += int(not preload)
            slots.add(slot)
    if warmup_frames!=warm or not frames:
        raise ValueError('Filter audit missing expected warmup or active GPU frames')
    captures = audit_captures(gpu[warm:],planned,'filter')
    for tick,_ in captures:
        filtered_capture(folder,tick,width,height)
    return dict(frames=frames,warmup_frames=warmup_frames,total_passes=5*frames,
                passes_per_frame=5,groups_x=groups_x,groups_y=groups_y,
                slots=sorted(slots),captured_frames=len(captures))


def filtered_bytes_equal(folder, reference, tick, width, height):
    a = filtered_capture(folder,tick,width,height)
    b = filtered_capture(reference,tick,width,height)
    with a.open('rb') as current, b.open('rb') as prior:
        for block in iter(lambda:current.read(1024*1024),b''):
            if block!=prior.read(len(block)):
                return False
        return not prior.read(1)


def check_texture_probe(enabled, warmup, log, first):
    marker = 'Live texture probe rebound and retired'
    if enabled is not warmup or log.splitlines().count(marker)!=int(enabled):
        raise ValueError('Texture probe does not match warmup and log')
    if enabled and not (first['texture_dropped'] and first['rebinds']):
        raise ValueError('Missing warmup texture retirement or rebind')
    return enabled


def inspect(folder, *, write_report=True, include_report=False, allow_test_fallback=False):
    plan = json.loads((folder/'plan.json').read_text())
    opts = plan['options']
    check_partition_plan(plan,allow_test_fallback=allow_test_fallback)
    depth = plan['experiment'].get('BOUNCES',0)
    if plan['experiment'].get('GLOSSY',0)!=int(opts.get('glossy',False)):
        raise ValueError('Inconsistent indirect material settings')
    material = opts.get('material_pt',False)
    debug = opts.get('medium_debug',False)
    if (type(debug) is not bool or plan['experiment'].get('MEDIUM_DEBUG',0)!=int(debug)
            or debug and not (material and opts.get('test') and opts.get('capture'))):
        raise ValueError('Inconsistent material event capture')
    material_setting = plan['experiment'].get('MATERIAL_PT')
    if (type(material) is not bool
            or material and (type(material_setting) is not int or material_setting!=1
                             or type(depth) is not int or not 1<=depth<=8 or opts.get('glossy'))
            or not material and 'MATERIAL_PT' in plan['experiment']):
        raise ValueError('Inconsistent material path transport settings')
    audit = opts.get('audit_import',False)
    if type(audit) is not bool or plan['experiment'].get('AUDIT_IMPORT',0)!=int(audit):
        raise ValueError('Inconsistent import audit settings')
    if audit and (not opts.get('test') or opts.get('natural') or opts['single'] or
                  not depth or not opts['capture']):
        raise ValueError('Import audit requires a scripted dual GPU path GI capture')
    primary_audit = check_primary_audit_setting(opts,plan['experiment'])
    history_audit = check_history_setting(opts,plan['experiment'])
    entry_trace,entry_pixels = entry_history.settings(plan)
    resources = opts.get('audit_resources',False)
    if type(resources) is not bool or (resources and (
            not opts.get('test') or opts.get('natural') or opts['single'] or not opts['capture'])):
        raise ValueError('Resource audit requires a scripted dual GPU capture')
    devices = check_device_audit_setting(opts,plan['experiment'])
    bindings_enabled = opts.get('audit_bindings',False)
    if type(bindings_enabled) is not bool or bindings_enabled and not devices:
        raise ValueError('Binding audit requires a paired device audit')
    if bindings_enabled!=(folder/'bindings.csv').is_file():
        raise ValueError('Missing or unexpected bindings.csv')
    slots = binding_trace.slot_settings(plan,folder)
    health = diagnostics.enabled(opts,plan['experiment'])
    capped = (opts.get('target') in (30,60,120,240) and not opts.get('capture') and opts.get('test')
              and not any(opts.get(k) for k in ('natural','realtime','fixed_work'))
              and plan.get('entry_snapshot')=='current')
    uncapped = (opts.get('target')==0 and opts.get('test') and plan.get('entry_cut_trace') is True
                and not any(opts.get(k) for k in ('natural','realtime','fixed_work','capture')))
    live_camera = ((health or capped or uncapped) and not opts['single'] and opts.get('partition')=='adaptive'
                   and opts.get('probe_worker') is True and not plan.get('fallback') and plan.get('adapter_pci'))
    camera = opts.get('audit_camera',False)
    textures = opts.get('audit_textures',False)
    if type(textures) is not bool or (textures and not camera):
        raise ValueError('Texture audit requires a camera trace')
    horizontal = opts.get('level_camera',False)
    if (type(camera) is not bool or type(horizontal) is not bool or
            plan['experiment'].get('AUDIT_CAMERA',0)!=int(camera) or
            plan['experiment'].get('LEVEL_CAMERA',0)!=int(horizontal) or
            (camera and not (devices or live_camera)) or (horizontal and not (
                camera and primary_audit and depth and opts.get('full_primary') and opts.get('scene')
                and opts.get('capture_start') and opts['partition']=='bottom'))):
        raise ValueError('Inconsistent camera audit settings')
    filter_audit = check_filter_audit_setting(opts,plan['experiment'])
    if (plan['experiment'].get('CAPTURE_START')!=opts.get('capture_start') or
            plan['experiment']['CAPTURE_EVERY']!=opts['capture']):
        raise ValueError('Inconsistent capture scheduling')
    if depth != (opts.get('bounces') or 0) or not 0 <= depth <= 8:
        raise ValueError('Inconsistent GI depth')
    if (folder/'exit.txt').read_text().strip()!='0':
        raise ValueError('Unsuccessful game exit')
    buffers = output_buffers((folder/'out.log').read_text(errors='replace'),opts['width'],opts['single'])
    rows = read(folder/'frames.csv')
    gpu = read(folder/'gpu.live.csv')
    if [int(p['serial']) for p in gpu] != list(range(1,len(gpu)+1)):
        raise ValueError('Skipped transfer serial')
    warm = 0 if opts['no_warmup'] else 2
    if [p['key'] for p in gpu[:warm]]!=['7']*warm:
        raise ValueError('Preload missing')
    # WM_CLOSE is posted asynchronously on the first subframe of the last tick.
    # A final interpolation or one queued CPU update can finish before shutdown.
    tail = [p for p in gpu[warm:] if int(p['key']) > int(rows[-1]['tick'])*8 + int(rows[-1]['sub'])] if opts['target'] else []
    if tail and (opts['capture'] or tail!=gpu[-len(tail):] or
                 any(int(p['key'])//8 > int(rows[-1]['tick'])+1 for p in tail)):
        raise ValueError('Unexpected frames after trace')
    passes = gpu[warm:len(gpu)-len(tail)]
    logic=read(folder/'logic.csv') if opts.get('realtime') or opts.get('snapshot_gap') is not None else None
    report = verify(rows,passes,opts,logic)
    log=(folder/'err.log').read_text(errors='replace')
    marks = re.findall(r'(?m)^SM64RT_MATERIAL_PT_V1 (master|worker) emitters=(\d+)$',log)
    expected_roles = {'master'} if opts['single'] else {'master','worker'}
    if {r for r,_ in marks} != (expected_roles if material else set()):
        raise ValueError('Material PT dispatch log differs from requested roles')
    if material:
        report['material_pt'] = True
        if debug:
            report['medium_debug'] = True
        report['emitter_table_seen'] = any(int(count)>0 for _,count in marks)
    cut_ticks = entry_history.cuts(log,rows) if 'EntryCut ' in log or plan.get('entry_cut_trace') else set()
    if 'entry_cut_trace' in plan:
        if (plan['entry_cut_trace'] is not True or opts.get('fixed_work') or
                not opts['target'] and (plan.get('entry_snapshot')!='current' or opts.get('capture')
                                        or entry_trace!=camera)):
            raise ValueError('Invalid post-entry cut settings')
        report['entry_cut_ticks'] = sorted(cut_ticks)
    elif cut_ticks:
        raise ValueError('Unexpected post-entry cut')
    if 'entry_snapshot' in plan:
        if plan['entry_snapshot']!='current' or opts['capture']:
            raise ValueError('Invalid entry snapshot policy')
        report['current_entry_ticks'] = check_entry_snapshots(rows,opts['target'],cut_ticks)
        if opts['target']:
            report['capped_cadence'] = capped_cadence(rows,opts['target'])
    if opts.get('realtime') or uncapped:
        report['history_cadence'] = history_cadence(rows,passes)
    report['output_buffers'] = buffers
    if (TRANSPORT_COLUMNS|PAYLOAD_COLUMNS).intersection(passes[0]):
        report['transport'] = transport_report(passes)
        active = [r for r in rows if int(r['key'])]
        report['transport']['levels'] = {
            level:transport_report([p for r,p in zip(active,passes) if r['level']==level])
            for level in sorted({r['level'] for r in active})}
    if not opts['single'] and 'master_ready_ms' in passes[0]:
        report['balance'] = balance_report([r for r in rows if int(r['key'])],passes)
    if opts.get('scene'):
        level={'bob':'9','jrb':'12','lobby':'6'}[opts['scene']]
        target=[r for r in rows if r['level']==level and int(r['key'])]
        if not target or int(target[-1]['tick']) < opts['ticks']-2:
            raise ValueError('Requested scene not active at the end of the run')
        # A return to the same level after a load cannot extend a hold.
        start = int(target[-1]['frame'])
        # A camera cut may clear history in the same room.
        while (start and rows[start-1]['level']==level and rows[start-1]['area']==target[-1]['area']
               and int(rows[start-1]['key'])):
            start -= 1
        end = int(target[-1]['frame'])
        report['held_scene']=dict(name=opts['scene'],first=int(rows[start]['tick']),
                                  last=int(target[-1]['tick']),
                                  resets=sum(int(r['reset']) for r in rows[start:end+1]),
                                  continuous_s=sum(float(r['interval_ms']) for r in rows[start+1:end+1])/1000,
                                  **stats(rows[start:end+1]))
    report['close_subframes']=len(tail)
    if entry_trace:
        if tail:
            raise ValueError('Entry trace contains draws after closure')
        report['entry_views'] = entry_history.decisions(log,rows,passes,cut_ticks,uncapped=not opts['target'])
        if entry_pixels:
            report['entry_history'] = entry_history.verify_pixels(folder,report['entry_views'],opts,history_pair)
    elif 'EntryView ' in log:
        raise ValueError('Unexpected entry view trace')
    if opts.get('cycle_borderless'):
        report['borderless_events']=check_borderless(log,opts)
    elif opts.get('borderless') and 'Host borderless tick=0 ' in log:
        raise ValueError('Borderless launch failed')
    if warm:
        report['warmup_ms']=int(re.search(r'Live warmup_ms=(\d+)',log)[1])
    if audit:
        report['import_audit'] = audit_import(folder,passes,opts)
    if history_audit:
        report['history_audit'] = audit_history(folder,passes,opts)
    if resources:
        report['resource_audit'] = audit_resources(folder/'resources.csv',rows)
        if 'texture_probe' in plan:
            data = report['resource_audit']
            data['texture_probe'] = check_texture_probe(plan['texture_probe'],bool(warm),log,data['first'])
    if devices:
        bindings = iter(read(folder/'resources.csv'))
        report['device_audit'] = audit_devices(folder/'gpu.devices.csv',gpu,warm=warm,
                                               experiment=plan['experiment'],resources=bindings)
    if primary_audit:
        counts = ({int(r['key'])//8:int(r['instances']) for r in read(folder/'gpu.devices.csv')
                   if int(r['key'])>=8} if slots else None)
        report['primary_audit'] = audit_primary(folder,passes,opts,slot_counts=counts)
    if bindings_enabled:
        report['binding_audit'] = binding_trace.audit(folder,rows,slots=slots,
                                                      primary=report.get('primary_audit') if slots else None)
    if filter_audit:
        report['filter_audit'] = audit_filter(folder,gpu,opts,warm)
    if camera:
        if horizontal and report['held_scene']['first']!=opts['capture_start']:
            raise ValueError('Horizontal control must begin at the target scene entry')
        if __package__:
            from .camera import annotate_balance, audit_camera
        else:
            from camera import annotate_balance, audit_camera
        report['camera_audit'] = audit_camera(folder,passes,opts,report.get('primary_audit'),
                                              rows=rows,tail=tail,cut_ticks=cut_ticks,entry_trace=entry_trace)
        if live_camera:
            annotate_balance(report['camera_audit']['frames'],report['balance'])
    if health or textures:
        report['diagnostics'] = diagnostics.scan(folder)
        if not report['diagnostics']['ok']:
            raise ValueError('Host log requires review. Run tools/host/diagnostics.py on this directory')
    if textures:
        if __package__:
            from . import texture_trace
        else:
            import texture_trace
        report['texture_audit'] = texture_trace.audit((folder/'out.log').read_text(errors='replace'),log,
                                                     rows,report['camera_audit']['frames'])
    elif 'TextureTrace ' in log:
        raise ValueError('Unexpected texture trace')
    if health:
        if __package__:
            from .health import analyze_health
        else:
            from health import analyze_health
        report['health'] = analyze_health(folder,plan,rows,gpu,warm)
    if write_report:
        (folder/'report.json').write_text(json.dumps(report,indent=2))
        print(folder.name,'active DXR',report.get('active','capture'),report.get('clock',{}),
              'scene entries',len(report['entries']),flush=True)
    return (plan,rows,passes,report) if include_report else (plan,rows,passes)


def check_rmse(metric, field, limit):
    value = metric.get(field)
    if value is None or not math.isfinite(value) or value < 0:
        raise ValueError(f"Tick {metric['tick']} missing or invalid {field}")
    if value > limit:
        raise ValueError(f"Tick {metric['tick']} {field} {value} exceeds {limit}")


def check_quality(metrics, min_ssim=.995, exact=False, *, max_gi_rmse=None,
                  max_gi_temporal_rmse=None, max_gi_seam_temporal_rmse=None,
                  max_gi_hdr_rmse=None, packed_gi=False):
    if not metrics or not 0 <= min_ssim <= 1:
        raise ValueError('Missing capture pairs or invalid SSIM threshold')
    temporal_limits = {
        'gi_temporal_rmse': max_gi_temporal_rmse,
        'gi_seam_temporal_rmse': max_gi_seam_temporal_rmse,
    }
    temporal_limits = {field: limit for field, limit in temporal_limits.items() if limit is not None}
    for field, limit in {'gi_rmse': max_gi_rmse, 'gi_hdr_rmse': max_gi_hdr_rmse, **temporal_limits}.items():
        if limit is not None and (not math.isfinite(limit) or limit < 0):
            raise ValueError(f'Maximum {field} must be finite and nonnegative')

    previous_tick = None
    transitions = 0
    highlights = 0
    for m in metrics:
        if not math.isfinite(m['ssim']) or m['ssim'] < min_ssim:
            raise ValueError(f"Tick {m['tick']} SSIM {m['ssim']} below {min_ssim}")
        if exact and any(m[k]!=0 for k in ('rgb_max','gi_rmse','history_max')):
            raise ValueError(f"Tick {m['tick']} differs in RGB, GI or history")
        if exact and m.get('filtered_bytes_equal',True) is not True:
            raise ValueError(f"Tick {m['tick']} differs in filtered GI bytes")
        # RGB quantization is expected, but the reconstructed history is exact.
        if packed_gi and m.get('history_max')!=0:
            raise ValueError(f"Tick {m['tick']} packed GI history mismatch")
        if max_gi_hdr_rmse is not None:
            n = m.get('gi_hdr_pixels')
            if type(n) is not int or n<0:
                raise ValueError(f"Tick {m['tick']} missing or invalid gi_hdr_pixels")
            if n:
                check_rmse(m,'gi_hdr_rmse',max_gi_hdr_rmse)
                highlights += n
            elif m.get('gi_hdr_rmse') is not None:
                raise ValueError(f"Tick {m['tick']} nonempty HDR error for empty reference mask")
        if max_gi_rmse is not None:
            check_rmse(m, 'gi_rmse', max_gi_rmse)
        if max_gi_seam_temporal_rmse is not None and (m.get('partition')=='sample' or m.get('split_y')==0):
            raise ValueError('GI seam temporal RMSE requires a spatial partition')
        if temporal_limits and previous_tick is not None:
            tick = m['tick']
            if tick != previous_tick+1:
                raise ValueError(f'GI temporal RMSE requires consecutive captures, got ticks {previous_tick} and {tick}')
            # History resets end a segment. Resume with the next adjacent pair.
            if not m.get('reset', False):
                if m.get('previous_tick') != previous_tick:
                    raise ValueError(f'Tick {tick} missing adjacent capture metrics')
                for field, limit in temporal_limits.items():
                    check_rmse(m, field, limit)
                transitions += 1
        previous_tick = m['tick']
    if temporal_limits and not transitions:
        raise ValueError('GI temporal RMSE requires at least one adjacent capture pair without a history reset')
    if max_gi_hdr_rmse is not None and not highlights:
        raise ValueError('HDR check requires reference GI above one')


def compare(folder, ref, depth_control=False, material_control=False, *, min_ssim=.995, exact=False,
            max_gi_rmse=None, max_gi_temporal_rmse=None, max_gi_seam_temporal_rmse=None,
            max_gi_hdr_rmse=None):
    a, rows, passes, report = inspect(folder,include_report=True)
    b, other, _ = inspect(ref)
    opts=a['options']
    if opts.get('medium_debug') or b['options'].get('medium_debug'):
        raise ValueError('Material event captures cannot be used for image quality comparison')
    if opts.get('level_camera') or b['options'].get('level_camera'):
        raise ValueError('A diagnostic camera override cannot be used for image quality comparison')
    filtered = opts.get('audit_filter',False)
    if filtered!=b['options'].get('audit_filter',False):
        raise ValueError('Filter audit comparison requires both captures to enable --audit-filter')
    settings = ('MASTER','DI','GI','DENOISE','WIDTH','HEIGHT','REFLECTIONS','SPLIT_PASS','PRESENT')
    depth = a['experiment'].get('BOUNCES',0)
    other_depth = b['experiment'].get('BOUNCES',0)
    materials = tuple((plan['experiment'].get('GLOSSY',0),plan['experiment'].get('MATERIAL_PT',0))
                      for plan in (a,b))
    if (material_control or depth_control) and a['experiment'].get('PACKED',0)!=b['experiment'].get('PACKED',0):
        raise ValueError('Material and depth controls require matching packed GI settings')
    if (material_control or depth_control) and a['experiment'].get('ROUND_GI',0)!=b['experiment'].get('ROUND_GI',0):
        raise ValueError('Material and depth controls require matching packed GI rounding')
    if (material_control or depth_control) and a['experiment'].get('FAST_REBALANCE',0)!=b['experiment'].get('FAST_REBALANCE',0):
        raise ValueError('Material and depth controls require matching fast rebalance settings')
    if material_control:
        if (depth_control or not depth or depth!=other_depth or b['options']['single']
                or materials[0] not in ((1,0),(0,1)) or materials[1]!=(0,0)
                or any(a['experiment'].get(k)!=b['experiment'].get(k)
                       for k in ('MODE','WORKER','SPLIT','STRIPE','LOCAL_PRIMARY','SEGMENTS','STREAM','DIRECT_COPY'))):
            raise ValueError('Compare dual glossy or material path transport to dual diffuse at identical GI settings')
    elif depth_control:
        if other_depth != 1 or depth < 2 or b['options']['single']:
            raise ValueError('Depth control requires dual PT with a single-bounce dual reference')
    elif depth != other_depth or not b['options']['single']:
        raise ValueError('Use a single GPU reference at the same GI depth')
    if (not opts['capture'] or opts['single'] or
        opts.get('capture_start')!=b['options'].get('capture_start') or
        opts.get('snapshot_gap')!=b['options'].get('snapshot_gap') or
        (not material_control and materials[0]!=materials[1]) or
        a['revision']!=b['revision'] or a['config']!=b['config'] or
        any(a['experiment'][k]!=b['experiment'][k] for k in settings) or
        a['binaries']!=b['binaries'] or any(opts[k]!=b['options'][k] for k in ('capture','gi','width','ticks'))):
        raise ValueError('Use paired capture builds')
    def signature(r):
        return tuple(r[k] for k in ('tick','key','level','area','static','dynamic','lights','reset'))
    if list(map(signature,rows)) != list(map(signature,other)):
        raise ValueError('Replay mismatch')
    if opts.get('snapshot_gap') is not None:
        def updates(directory):
            return [(t['tick'],t['level'],t['area'],t['in_level']) for t in read(directory/'logic.csv')]
        if updates(folder)!=updates(ref):
            raise ValueError('Unmatched published snapshot tracks')
    metrics = []
    by_tick = {int(r['tick']):r for r in rows}
    planned = capture_ticks(opts['ticks'],opts['capture'],opts.get('capture_start'))
    for p in passes:
        tick = int(p['key'])//8
        if tick not in planned:
            continue
        base = f'gpu-{tick}'
        w,h=opts['width'],opts['width']*9//16
        for directory in (ref,folder):
            if ((directory/(base+'.rgba16f')).stat().st_size != 8*w*h or
                (directory/(base+'.ppm')).stat().st_size != 3*w*h+len(f'P6\n{w} {h}\n255\n')):
                raise ValueError('Capture byte count mismatch')
        stripe=a['experiment'].get('STRIPE',0)
        previous = metrics[-1] if metrics and metrics[-1]['tick']==tick-1 and p['reset']=='0' else None
        args = [ROOT/'build/compare.exe',ref/base,folder/base,str(w),str(h),p['split_y'],str(opts['gi'])]
        if stripe or previous:
            args.append(str(stripe))
        if previous:
            prior = f'gpu-{tick-1}'
            args.extend([ref/prior,folder/prior,str(previous['split_y'])])
        out = subprocess.check_output(args)
        values=json.loads(out)
        if previous:
            values['previous_tick']=tick-1
        if opts.get('partition')=='sample':
            for k in ('master_reused','worker_reused','seam_rmse','gi_seam_rmse'):
                values[k]=None
            if previous:
                values.update(seam_temporal_rmse=None,gi_seam_temporal_rmse=None)
        values.update(stripe_rows=stripe,partition=opts.get('partition','adaptive'))
        if materials[0][1] or materials[1][1]:
            values.update(material_pt=bool(materials[0][1]),reference_material_pt=bool(materials[1][1]))
        if not depth and not other_depth:
            values['reference_history'] = 'batch' if b['options'].get('batch_history') else 'per_sample'
            values['reference_run'] = ref.name
        values.update(tick=tick,level=int(by_tick[tick]['level']),split_y=int(p['split_y']),reset=p['reset']=='1')
        if filtered:
            values['filtered_bytes_equal'] = filtered_bytes_equal(folder,ref,tick,w,h)
        if values['rgb_rmse']:
            values['psnr_db']=20*math.log10(255/values['rgb_rmse'])
        # A fixed unit white keeps the scale comparable across HDR frames.
        # An exact match has infinite PSNR, which JSON cannot represent.
        values['gi_psnr_unit_db'] = -20*math.log10(values['gi_rmse']) if values['gi_rmse'] else None
        metrics.append(values)
    if 'history_audit' in report:
        by_tick = {m['tick']:m for m in metrics}
        for pair in report['history_audit']['pairs']:
            frame = by_tick[pair['tick']]
            if any(frame[k]!=pair[k] for k in ('hits','reused','previous_tick','split_y')):
                raise ValueError(f"Tick {pair['tick']} history and image counts differ")
        for reset in report['history_audit']['reset_frames']:
            tick = reset['tick']
            if by_tick[tick]['reused'] or by_tick[tick]['hits']!=reset['hits']:
                raise ValueError(f'Tick {tick} inconsistent history without temporal resolve')
    if opts.get('snapshot_gap') is not None:
        gap = opts['snapshot_gap']
        frames = {m['tick']:m for m in metrics}
        if (frames[gap+2]['reused'] or frames[gap+2]['history_max'] or
                any(not frames[t]['worker_reused'] or not frames[t]['master_reused']
                    for t in (gap-1,gap+3))):
            raise ValueError('Incorrect pixel history before, during or after the snapshot gap')
    output = 'material-diff.json' if material_control else 'depth-diff.json' if depth_control else 'quality.json'
    (folder/output).write_text(json.dumps(metrics,indent=2))
    if opts.get('partition')=='sample':
        if not metrics or not any(m['reused'] for m in metrics):
            raise ValueError('No temporal accumulation after sample merge')
    elif not metrics or not any(m['worker_reused'] and m['master_reused'] for m in metrics):
        raise ValueError('No evidence of two-sided history')
    print(len(metrics),'pairs, worst',max(metrics,key=lambda m:m['rgb_rmse']))
    if not (depth_control or material_control):
        # A controlled replacement creates two separate contiguous captures.
        # Require a valid temporal comparison on each side independently.
        gap = opts.get('snapshot_gap')
        segments = [metrics] if gap is None else [
            [m for m in metrics if m['tick']<gap], [m for m in metrics if m['tick']>gap+1]]
        for segment in segments:
            check_quality(segment,min_ssim,exact,max_gi_rmse=max_gi_rmse,
                          max_gi_hdr_rmse=max_gi_hdr_rmse,packed_gi=opts.get('packed_gi',False),
                          max_gi_temporal_rmse=max_gi_temporal_rmse,
                          max_gi_seam_temporal_rmse=max_gi_seam_temporal_rmse)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    refs=parser.add_mutually_exclusive_group()
    refs.add_argument('--reference',type=Path)
    refs.add_argument('--depth-reference',type=Path,help='Compare to a 1-bounce dual capture, not a quality score')
    refs.add_argument('--material-reference',type=Path,
                      help='Compare glossy or material path transport to diffuse path GI')
    parser.add_argument('--min-ssim',type=float,help='Minimum SSIM per same-setting frame, default 0.995')
    parser.add_argument('--exact',action='store_true',help='Require zero RGB, GI and history errors')
    parser.add_argument('--max-gi-rmse',type=float,help='Maximum linear GI RMSE in each capture')
    parser.add_argument('--max-gi-hdr-rmse',type=float,
                        help='Limit RGB RMSE at pixels with any reference GI channel above one')
    parser.add_argument('--max-gi-temporal-rmse',type=float,
                        help='Maximum linear GI residual change RMSE across consecutive captures')
    parser.add_argument('--max-gi-seam-temporal-rmse',type=float,
                        help='Maximum linear GI residual change RMSE at spatial partition seams')
    args=parser.parse_args(argv)
    limits = dict(max_gi_rmse=args.max_gi_rmse,max_gi_hdr_rmse=args.max_gi_hdr_rmse,
                  max_gi_temporal_rmse=args.max_gi_temporal_rmse,
                  max_gi_seam_temporal_rmse=args.max_gi_seam_temporal_rmse)
    if (args.min_ssim is not None or args.exact or any(v is not None for v in limits.values())) and not args.reference:
        parser.error('Quality thresholds require --reference')
    if args.reference:
        compare(args.folder,args.reference,min_ssim=.995 if args.min_ssim is None else args.min_ssim,
                exact=args.exact,**limits)
    elif args.depth_reference:
        compare(args.folder,args.depth_reference,True)
    elif args.material_reference:
        compare(args.folder,args.material_reference,material_control=True)
    else:
        inspect(args.folder)


if __name__ == '__main__':
    main()
