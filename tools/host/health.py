"""Verify calibrated host timing and per-device memory for an isolated replay."""
import csv
from dataclasses import dataclass
from itertools import zip_longest
import math
import re
import statistics


TIMESTAMPS = ('start_ms','before_present_ms','after_present_ms','completed_ms')
DURATIONS = ('submit_ms','present_ms','drain_ms','render_ms')
HEALTH_HEADER = ('serial','key',*TIMESTAMPS,'master_luid','master_local','master_budget','master_nonlocal',
                 'worker_luid','worker_local','worker_budget','worker_nonlocal')
LATENCIES = ('logic_to_start_ms','logic_to_before_present_ms','logic_to_completed_ms')
TOLERANCE_MS = .01000001


@dataclass(frozen=True,slots=True)
class HealthRow:
    key: int
    stamps: tuple
    master: tuple
    worker: tuple | None


@dataclass(frozen=True,slots=True)
class PairedFrame:
    health: HealthRow
    tick: int
    level: int
    area: int
    kind: str
    reset: bool
    latencies: tuple


def number(row, field, key):
    try:
        value = float(row[field])
    except (KeyError,TypeError,ValueError,OverflowError) as error:
        raise ValueError(f'Invalid {field} at GPU key {key}') from error
    if not math.isfinite(value) or value<0:
        raise ValueError(f'Invalid {field} at GPU key {key}')
    return value


def byte_count(raw, field, key):
    if not re.fullmatch(r'[0-9]+',raw):
        raise ValueError(f'Invalid {field} in bytes at GPU key {key}')
    value = int(raw)
    if value>=2**64:
        raise ValueError(f'Invalid {field} in bytes at GPU key {key}')
    return value


def memory_sample(row, role, luid, key):
    observed = row[f'{role}_luid']
    if observed.casefold()!=(luid or '').casefold():
        raise ValueError(f'Unexpected {role} LUID at GPU key {key}: {observed!r}')
    local, budget, nonlocal_bytes = (byte_count(row[f'{role}_{field}'],f'{role}_{field}',key)
                                     for field in ('local','budget','nonlocal'))
    if luid is None:
        if local or budget or nonlocal_bytes:
            raise ValueError(f'Unexpected worker memory in single GPU trace at key {key}')
        return None
    if not local or not budget:
        raise ValueError(f'Missing {role} local memory or budget at GPU key {key}')
    return local,budget,nonlocal_bytes


def read_health(path, gpu, master, worker):
    records = []
    with path.open(encoding='utf-8-sig',newline='') as source:
        reader = csv.reader(source,strict=True)
        if next(reader,None)!=list(HEALTH_HEADER):
            raise ValueError('Invalid gpu.health.csv header')
        for raw, timing in zip_longest(reader,gpu):
            if timing is None:
                raise ValueError(f'Unexpected health audit row at CSV line {reader.line_num}')
            serial,key = int(timing['serial']),int(timing['key'])
            if raw is None:
                raise ValueError(f'Missing health audit row at GPU serial {serial}, key {key}')
            if len(raw)!=len(HEALTH_HEADER) or raw[:2]!=[str(serial),str(key)]:
                raise ValueError(f'Health audit serial or key mismatch at GPU serial {serial}, key {key}')
            row = dict(zip(HEALTH_HEADER,raw))
            if any(not re.fullmatch(r'[0-9]+\.[0-9]{6}',row[field]) for field in TIMESTAMPS):
                raise ValueError(f'Invalid QPC timestamp at GPU key {key}')
            stamps = tuple(number(row,field,key) for field in TIMESTAMPS)
            start,before,after,completed = stamps
            if not 0<start<=before<=after<=completed or (records and start<records[-1].stamps[-1]):
                raise ValueError(f'Non-monotonic QPC timestamps at GPU key {key}')
            gap = start-records[-1].stamps[-1] if records else 0
            if abs(number(timing,'prior_gap_ms',key)-gap)>TOLERANCE_MS:
                raise ValueError(f'QPC difference disagrees with prior_gap_ms at GPU key {key}')
            for field, measured in zip(DURATIONS,(before-start,after-before,completed-after,completed-start)):
                if abs(number(timing,field,key)-measured)>TOLERANCE_MS:
                    raise ValueError(f'QPC difference disagrees with {field} at GPU key {key}')
            records.append(HealthRow(key,stamps,memory_sample(row,'master',master,key),
                                     memory_sample(row,'worker',worker,key)))
    return records


def distribution(samples):
    ordered = sorted(samples,key=lambda item:item[0])
    if not ordered:
        return None
    values = [value for value,_ in ordered]
    return dict(p50=statistics.median(values),p95=values[math.ceil(.95*len(values))-1],
                p99=values[math.ceil(.99*len(values))-1],max=values[-1],
                worst_key=next(key for value,key in samples if value==values[-1]))


def latency_summary(frames):
    return {name:distribution([(frame.latencies[i],frame.health.key) for frame in frames])
            for i,name in enumerate(LATENCIES)}


def memory_trend(values, timestamps):
    index = len(values)//2
    latter = values[index:]
    elapsed = [(t-timestamps[index])/1000 for t in timestamps[index:]]
    x_center, y_center = statistics.mean(elapsed),statistics.mean(latter)
    xx = sum((x-x_center)**2 for x in elapsed)
    xy = sum((x-x_center)*(y-y_center) for x,y in zip(elapsed,latter))
    return dict(first=values[0],last=values[-1],minimum=min(values),peak=max(values),
                change=values[-1]-values[0],
                latter_half=dict(frames=len(latter),first=latter[0],last=latter[-1],
                                 change=latter[-1]-latter[0],trend_bytes_per_second=xy/xx if xx else None))


def memory_summary(frames, master, worker):
    stamps = [r.health.stamps[-1] for r in frames]
    result = {}
    for role, luid in (('master',master),('worker',worker)):
        if luid is None:
            result[role] = None
            continue
        local,budget,nonlocal_bytes = zip(*(getattr(r.health,role) for r in frames))
        headroom = [limit-used for limit,used in zip(budget,local)]
        result[role] = dict(luid=luid,local_bytes=memory_trend(local,stamps),
                            budget_bytes=memory_trend(budget,stamps),
                            nonlocal_bytes=memory_trend(nonlocal_bytes,stamps),
                            budget_headroom_bytes=memory_trend(headroom,stamps),
                            over_budget_frames=sum(value<0 for value in headroom))
    return result


def summarize(frames, master, worker):
    kinds = {}
    for frame in frames:
        kinds.setdefault(frame.kind,[]).append(frame)
    return dict(frames=len(frames),first_key=frames[0].health.key,last_key=frames[-1].health.key,
                first_tick=frames[0].tick,last_tick=frames[-1].tick,
                reset_frames=sum(frame.reset for frame in frames),latency_ms=latency_summary(frames),
                latency_by_kind={kind:dict(frames=len(group),latency_ms=latency_summary(group))
                                 for kind,group in kinds.items()},
                memory=memory_summary(frames,master,worker))


def analyze_health(folder, plan, rows, gpu, warm):
    opts, experiment = plan['options'],plan['experiment']
    if (not opts.get('audit_health') or not opts.get('realtime') or not opts.get('test') or
            opts.get('natural') or opts.get('capture')):
        raise ValueError('Health audit requires a scripted realtime test without capture')
    master = experiment['MASTER']
    worker = None if opts['single'] else experiment['WORKER']
    if any(not isinstance(luid,str) or not re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{8}',luid)
           or not int(luid.replace('-',''),16) for luid in (master,worker) if luid is not None):
        raise ValueError('Invalid LUID in health audit plan')
    if not master or (not opts['single'] and (not worker or master.casefold()==worker.casefold())):
        raise ValueError('Missing or repeated LUID in health audit plan')
    history = read_health(folder/'gpu.health.csv',gpu,master,worker)
    if not 0<=warm<=len(history) or any(row.key!=7 for row in history[:warm]) or any(
            row.key<=7 for row in history[warm:]):
        raise ValueError('Invalid warmup prefix in health audit')

    segments = []
    all_frames = []
    previous_index = -2
    for index,row in enumerate(rows):
        key = int(row['key'])
        if not key:
            continue
        sample_index = warm+len(all_frames)
        if sample_index>=len(history) or history[sample_index].key!=key:
            raise ValueError(f'Health audit does not match active host frame key {key}')
        sample = history[sample_index]
        logic = number(row,'logic_ms',key)
        if sample.stamps[0]-logic < -TOLERANCE_MS:
            raise ValueError(f'GPU start precedes host logic at key {key}')
        latencies = tuple(max(0.,sample.stamps[i]-logic) for i in (0,1,3))
        level,area = int(row['level']),int(row['area'])
        entry = index!=previous_index+1 or (level,area)!=(all_frames[-1].level,all_frames[-1].area)
        reset = row['reset']=='1'
        if entry:
            segments.append([])
        kind = 'entry_reset' if entry and reset else 'entry' if entry else 'history_reset' if reset else 'steady'
        frame = PairedFrame(sample,int(row['tick']),level,area,kind,reset,latencies)
        segments[-1].append(frame)
        all_frames.append(frame)
        previous_index = index
    if not all_frames:
        raise ValueError('Health audit found no active host frames')
    overall = summarize(all_frames,master,worker)
    return dict(warmup_frames=warm,gpu_tail_frames=len(history)-warm-len(all_frames),overall=overall,
                segments=[dict(level=segment[0].level,area=segment[0].area,**summarize(segment,master,worker))
                          for segment in segments])
