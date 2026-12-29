"""Run isolated dual-GPU 4K scene holds serially. Create runs/<suite>/STOP to cancel."""
import argparse
from collections import deque
import csv
from itertools import islice
import json
import math
import re
import statistics
import subprocess
import threading
import time

if __package__:
    from . import live, check_live
else:
    import live, check_live

SCENES = ('bob', 'jrb', 'lobby')


def memory_summary(rows):
    """Compare equal observation intervals, excluding the first minute of loading."""
    times = [float(r['unix_s']) for r in rows]
    samples = [float(r['used_mib']) for r in rows]
    def median(start, end):
        data = [v for t,v in zip(times,samples) if start <= t < end]
        return statistics.median(data) if len(data)>=3 else None
    initial = median(times[0]+60,times[0]+120)
    recent = median(times[-1]-60,times[-1]+.01)
    delta = None
    if times[-1]-times[0]>=180 and initial is not None and recent is not None:
        delta = recent-initial
    return dict(n=len(samples),peak_mib=max(samples),recent_mib=recent,delta_mib=delta,
                peak_c=max(float(r['temp_c']) for r in rows),
                max_gap_s=round(max((b-a for a,b in zip(times,times[1:])),default=0),2))


def committed_lines(file):
    for line in file:
        if line.endswith('\n'):
            yield line


def audit_pairs(rows, passes, opts, closed=False):
    """Scan only paired, flushed rows. Keep frame times for one minute at most."""
    level = {'bob':9, 'jrb':12, 'lobby':6}[opts['scene']]
    serial = paired = elapsed = segment = 0
    prev = None
    minutes = []
    current = []
    passes = iter(passes)
    for i in range(0 if opts['no_warmup'] else 2):
        warm = next(passes,None)
        if warm is None and not closed:
            return dict(paired=0, minutes=[])
        if warm is None or warm['key']!='7' or int(warm['serial'])!=i+1:
            raise ValueError('Missing warmup in soak trace')
        serial += 1
    for frame,r in enumerate(rows):
        if int(r['frame'])!=frame:
            raise ValueError('Non-contiguous host frames')
        if not int(r['key']):
            continue
        p = next(passes,None)
        if p is None:
            if closed:
                raise ValueError('Missing GPU rows after close')
            break
        serial += 1
        if int(p['serial'])!=serial:
            raise ValueError(f'GPU serial gap before {serial}')
        entry = check_live.check_pass(r,p,prev,opts)
        prev = r
        paired += 1
        if int(r['level'])!=level:
            continue
        if entry:
            # Do not attribute the time spent loading to a rendered frame.
            current.clear()
            elapsed = 0
            segment += 1
            continue
        dt = float(r['interval_ms'])
        if not 0 < dt < math.inf:
            raise ValueError('Invalid frame interval')
        elapsed += dt
        current.append((dt,int(p['temporal']),int(p['split_y']),int(r['tick'])))
        if elapsed >= 60000:
            times = sorted(v[0] for v in current)
            splits = [v[2] for v in current]
            minutes.append(dict(segment=segment, end_tick=current[-1][3],frames=len(times),
                                fps=round(1000*len(times)/elapsed,3),
                                p99_ms=times[math.ceil(.99*len(times))-1],max_ms=times[-1],
                                over50=sum(t>50 for t in times),temporal=sum(v[1] for v in current),
                                split_range=[min(splits),max(splits)]))
            elapsed = 0
            current.clear()
    if closed and next(passes,None) is not None:
        raise ValueError('Unexpected GPU rows after close')
    return dict(paired=paired, last_key=int(prev['key']) if prev else None,
                segments=segment,minutes=minutes,partial_seconds=round(elapsed/1000,3))


def status(folder, audit=False):
    marker = folder/'status.txt'
    state = marker.read_text().strip() if marker.exists() else 'unfinished'
    with (folder/'devices.csv').open() as file:
        samples = list(csv.DictReader(committed_lines(file)))
    output = dict(status=state, scenes={})
    for scene in SCENES:
        run = folder.parent/(folder.name+'-'+scene)
        if not (run/'plan.json').is_file():
            continue
        opts = json.loads((run/'plan.json').read_text())['options']
        cards = {}
        for r in samples:
            if r['scene']==scene:
                cards.setdefault(r['pci'],[]).append(r)
        info = dict(planned_ticks=opts['ticks'],gpu={k:memory_summary(v) for k,v in cards.items()})
        trace = run/'logic.csv'
        if trace.is_file():
            with trace.open() as file:
                last = next(iter(deque(committed_lines(file),maxlen=1)),None)
                if last and last[0].isdigit():
                    tick,_,level,area,age = last.strip().split(',')
                    info.update(tick=int(tick),level=int(level),area=int(area),in_level=int(age))
                if audit and info.get('tick',0)>=2:
                    file.seek(0)
                    rows = csv.DictReader(committed_lines(file))
                    # Restrict the second pass to the committed prefix above.
                    logic = (dict(r,sub=0,target=0,alpha=1) for r in islice(rows,info['tick']))
                    info['clock'] = check_live.check_clock(logic,info['tick'])
                    # The logic trace contains no render-thread subframe counts.
                    del info['clock']['max_subframes']
            info['last_write_age_s'] = round(time.time()-trace.stat().st_mtime,1)
        if (run/'report.json').is_file():
            info['held_scene'] = json.loads((run/'report.json').read_text())['held_scene']
        if audit and (run/'frames.csv').is_file() and (run/'gpu.live.csv').is_file():
            closed = (run/'exit.txt').is_file() and not (folder/'STOP').exists()
            with (run/'frames.csv').open() as host, (run/'gpu.live.csv').open() as gpu:
                info['audit'] = audit_pairs(csv.DictReader(committed_lines(host)),
                                            csv.DictReader(committed_lines(gpu)),opts,closed)
        output['scenes'][scene]=info
    return output


def devices():
    data = subprocess.check_output([
        'nvidia-smi', '--query-gpu=index,pci.bus_id,utilization.gpu,memory.used,temperature.gpu',
        '--format=csv,noheader,nounits'], text=True, timeout=8)
    return [(int(i), bus, float(busy), float(mem), float(temp))
            for i, bus, busy, mem, temp in csv.reader(data.splitlines(), skipinitialspace=True)]


def monitor(folder, done, scene):
    with (folder/'devices.csv').open('a', newline='') as output:
        writer = csv.writer(output)
        while not done.is_set():
            try:
                for gpu in devices():
                    writer.writerow([time.time(), scene, *gpu])
                output.flush()
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print('Telemetry error', error, flush=True)
            done.wait(15)


def validate(report, scene, seconds):
    target = report['held_scene']
    # Drop the entry interval, which may contain a load or a transition.
    held = target['continuous_s']
    if target['name'] != scene or held < seconds:
        raise ValueError(f'Incomplete scene hold {scene}: {held:.3f}s')
    if abs(report['clock']['hz'] - 30) > .03 or report['clock']['missing_updates']:
        raise ValueError('Unstable logic clock')
    return dict(scene=scene, held_s=held, fps=target['fps'], p99_ms=target['p99_ms'],
                max_ms=target['max_ms'], clock=report['clock'], temporal=report['temporal'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('suite')
    parser.add_argument('--status',action='store_true',help='Read committed rows without starting a game')
    parser.add_argument('--audit',action='store_true',help='Read-only paired frame check with minute statistics')
    parser.add_argument('--seconds', type=int, default=1800)
    parser.add_argument('--scenes', nargs='+', choices=SCENES, default=SCENES)
    parser.add_argument('--gi', type=int, choices=range(1,33), default=2)
    parser.add_argument('--bounces', type=int, choices=range(1,9), default=4)
    a = parser.parse_args()
    if (not re.fullmatch('[a-z0-9][a-z0-9-]+',a.suite) or a.suite=='host-live-play' or
            not 1 <= a.seconds <= 36000 or len(set(a.scenes)) != len(a.scenes)):
        parser.error('Use a new suite ID, distinct scenes and 1..36000 seconds per scene')
    folder = live.ROOT/'runs'/a.suite
    if a.status or a.audit:
        print(json.dumps(status(folder,a.audit),indent=2))
        return
    folder.mkdir()
    stop = folder/'STOP'
    bridge = live.stage_bridge(False, live=True, route=True, suite=a.suite)
    with (folder/'devices.csv').open('x',newline='') as output:
        csv.writer(output).writerow(['unix_s','scene','index','pci','busy_pct','used_mib','temp_c'])
    results = []
    baseline = None
    for scene in a.scenes:
        if stop.exists():
            break
        cards = devices()
        if len(cards)<2 or any(card[2]>25 for card in cards):
            raise RuntimeError(f'Expected two idle GPUs, found {cards}')
        name = f'{a.suite}-{scene}'
        done = threading.Event()
        sampler = threading.Thread(target=monitor,args=(folder,done,scene),daemon=True)
        sampler.start()
        try:
            live.main(['--test',name,'--scene',scene,'--ticks',str(30*a.seconds+900),
                       '--realtime','--width','3840','--gi',str(a.gi),'--bounces',str(a.bounces),
                       '--require-dual'], test_bridge=bridge, stop_file=stop)
        finally:
            done.set()
            sampler.join()
        if stop.exists():
            break
        run = folder.parent/name
        plan = check_live.inspect(run)[0]
        signature = (plan['binaries'],plan['experiment']['MASTER'],plan['experiment']['WORKER'])
        if baseline is not None and signature != baseline:
            raise ValueError('Suite binaries or physical adapters changed')
        baseline = signature
        result = validate(json.loads((run/'report.json').read_text()), scene, a.seconds)
        results.append(result)
        print(result, flush=True)
        (folder/'results.json').write_text(json.dumps(results,indent=2))
    (folder/'status.txt').write_text('stopped' if stop.exists() else 'complete')


if __name__ == '__main__':
    main()
