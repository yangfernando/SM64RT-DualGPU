"""Measure load balance after camera cuts using calibrated per-frame ready times.

Both times are relative to the same frame origin. The main device time ends
at the merge point. The worker time ends after its result has been imported.
Use Sample .passes.csv or host gpu.live.csv with both ready-time columns.
"""
import argparse
import csv
from dataclasses import dataclass
import json
import math
from pathlib import Path
import statistics


@dataclass(frozen=True)
class Frame:
    number: int
    ready_gap: float | None
    event: bool
    host_key: int | None = None
    boundary: str | None = None


def relative_gap(main, worker):
    return abs(main-worker)/max(main,worker) if main and worker else None


def read_frames(path, use_pose_cut=True, *, host_resets=False):
    with path.open(encoding='utf-8-sig',newline='') as source:
        rows = csv.DictReader(source)
        columns = set(rows.fieldnames or ())
        host = 'serial' in columns
        if host_resets and not host:
            raise ValueError(f'{path}: reset analysis requires host gpu.live.csv')
        number_key = 'serial' if host else 'frame'
        event_key = 'reset' if host_resets else 'pose_cut' if use_pose_cut else None
        other_event = 'pose_cut' if host_resets else 'reset'
        required = {number_key,'master_ready_ms','worker_ready_ms'}
        if host:
            required.add('key')
        if event_key:
            required.add(event_key)
        missing = required-columns
        if missing:
            raise ValueError(f"{path}: missing required columns {', '.join(sorted(missing))}")
        frames = []
        previous = -1
        for row in rows:
            try:
                if None in row or any(row[key] is None for key in required):
                    raise ValueError('invalid CSV row width')
                frame = int(row[number_key])
                if frame<=previous:
                    raise ValueError('frame numbers must be increasing and nonnegative')
                previous = frame
                host_key = int(row['key']) if host else None
                if host_key==7 and not frames:
                    continue
                if host and host_key<8:
                    raise ValueError('invalid active host frame key')
                event = row[event_key] if event_key else '0'
                if event not in ('0','1'):
                    raise ValueError(f'{event_key} must be 0 or 1')
                boundary = row.get(other_event,'0') if host else '0'
                if boundary not in ('0','1'):
                    raise ValueError(f'{other_event} must be 0 or 1')
                times = []
                for key in ('master_ready_ms','worker_ready_ms'):
                    value = row[key]
                    if not value.strip():
                        times.append(None)
                        continue
                    value = float(value)
                    if not math.isfinite(value) or value<0:
                        raise ValueError(f'{key} must be finite and nonnegative')
                    times.append(value or None)
            except ValueError as error:
                raise ValueError(f'{path}:{rows.line_num}: {error}') from error
            main, worker = times
            gap = relative_gap(main,worker)
            frames.append(Frame(frame,gap,event=='1',host_key,other_event if boundary=='1' else None))
    return frames


def observe_cut(frames, cut, next_cut, last, threshold, consecutive):
    end = last if next_cut is None else next_cut-1
    reason = 'record_end' if next_cut is None else 'next_cut'
    streak = longest = observed = 0
    first_balanced = confirmed = None
    min_gap = None
    for frame in range(cut,end+1):
        if frame not in frames:
            reason = 'frame_gap'
            break
        if frame!=cut and frames[frame].boundary:
            reason = frames[frame].boundary
            end = frame-1
            break
        gap = frames[frame].ready_gap
        if gap is None:
            reason = 'missing_ready_time'
            break
        observed += 1
        min_gap = gap if min_gap is None else min(min_gap,gap)
        streak = streak+1 if gap<threshold else 0
        longest = max(longest,streak)
        if streak==consecutive and first_balanced is None:
            first_balanced = frame-consecutive+1
            confirmed = frame

    if confirmed is not None:
        status = 'converged'
    elif not observed:
        status = 'no_observation'
    elif not longest:
        status = 'no_qualifying_frame'
    else:
        status = 'insufficient_consecutive_frames'
    last_observed = cut+observed-1 if observed else None
    event = dict(cut_frame=cut, next_cut_frame=next_cut, window_end_frame=end,
                 last_observed_frame=last_observed,termination=reason,status=status,observed_frames=observed,
                 longest_qualifying_streak=longest,min_relative_gap=min_gap,
                 first_balanced_frame=first_balanced,confirmation_frame=confirmed,
                 frames_to_balance=first_balanced-cut if confirmed is not None else None,
                 frames_to_confirm=confirmed-cut if confirmed is not None else None)
    if frames[next(iter(frames))].host_key is not None:
        points = dict(cut=cut,next_cut=next_cut,last_observed=last_observed,
                      first_balanced=first_balanced,confirmation=confirmed)
        event['host_keys'] = {name:frames[number].host_key if number in frames else None
                              for name,number in points.items()}
    return event


def analyze(frames, *, start_frame=0, threshold=.05, consecutive=3, cut_period=None, first_cut=None):
    if not math.isfinite(threshold) or not 0<threshold<=1 or consecutive<1 or start_frame<0:
        raise ValueError('Expected threshold in (0, 1], a positive streak and a nonnegative start frame')
    if (cut_period is not None and cut_period<1) or (first_cut is not None and
            (cut_period is None or first_cut<0)):
        raise ValueError('A scheduled first cut needs a positive cut period and nonnegative frame')
    retained = {f.number:f for f in frames if f.number>=start_frame}
    if not retained:
        raise ValueError('No frames at or after the observation start')
    first, last = next(iter(retained)), next(reversed(retained))
    if not any(f.ready_gap is not None for f in retained.values()):
        raise ValueError('No paired calibrated ready times in the observation range')

    if cut_period is None:
        cuts = [f.number for f in retained.values() if f.event]
    else:
        origin = cut_period if first_cut is None else first_cut
        if origin<first:
            origin += (first-origin+cut_period-1)//cut_period*cut_period
        cuts = list(range(origin,last+1,cut_period))
    events = [observe_cut(retained,cut,cuts[i+1] if i+1<len(cuts) else None,last,threshold,consecutive)
              for i,cut in enumerate(cuts)]
    recovered = [e['frames_to_balance'] for e in events if e['status']=='converged']
    short = sum(e['observed_frames']<consecutive for e in events)
    return dict(frame_column='serial' if retained[first].host_key is not None else 'frame',
                first_observed_frame=first,last_observed_frame=last,cut_count=len(events),
                converged_cuts=len(recovered),unresolved_cuts=len(events)-len(recovered),
                short_windows=short,unresolved_with_enough_frames=len(events)-len(recovered)-short,
                median_frames_to_balance=statistics.median(recovered) if recovered else None,
                max_frames_to_balance=max(recovered,default=None),events=events)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('csv',type=Path,nargs='+',help='RT64 Sample .passes.csv or host gpu.live.csv files')
    cli.add_argument('--start-frame',type=int,default=0,help='First original frame number or host serial to include')
    cli.add_argument('--threshold',type=float,default=.05,help='Strict upper bound on relative ready-time gap')
    cli.add_argument('--consecutive',type=int,default=3,help='Number of consecutive qualifying frames')
    source = cli.add_mutually_exclusive_group()
    source.add_argument('--cut-period',type=int,help='Use known replay cuts at this interval instead of pose_cut')
    source.add_argument('--host-resets',action='store_true',help='Measure host history reset events separately')
    cli.add_argument('--first-cut',type=int,help='First replay cut before trimming, defaults to cut period')
    args = cli.parse_args(argv)
    options = dict(start_frame=args.start_frame,threshold=args.threshold,consecutive=args.consecutive,
                   cut_period=args.cut_period,first_cut=args.first_cut)
    use_pose_cut = args.cut_period is None
    event_source = 'reset' if args.host_resets else 'pose_cut' if use_pose_cut else 'replay_schedule'
    result = dict(relative_gap='abs(master_ready_ms-worker_ready_ms)/max(master_ready_ms,worker_ready_ms)',
                  cut_source=event_source,
                  comparison='strictly_less_than',settings=options,inputs=[])
    try:
        for path in args.csv:
            metrics = analyze(read_frames(path,use_pose_cut,host_resets=args.host_resets),**options)
            result['inputs'].append(dict(path=str(path),**metrics))
    except (OSError,ValueError,csv.Error) as error:
        cli.error(str(error))
    print(json.dumps(result,indent=2,allow_nan=False))


if __name__ == '__main__':
    main()
