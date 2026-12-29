"""Summarize measured frame stages from paired host and GPU traces."""
from array import array
import heapq
from itertools import zip_longest
import math
import statistics


STAGE_FIELDS = (
    'prior_gap_ms', 'submit_ms', 'present_ms', 'drain_ms', 'render_ms',
    'master_primary_ms', 'master_tlas_ms', 'worker_tlas_ms', 'di_ms',
    'refraction_ms', 'reflection_ms', 'post_ms',
)
CPU_STAGES = ('setup', 'update', 'record', 'execute', 'tlas', 'instances', 'heap', 'sbt', 'rtpso')
CPU_FIELDS = tuple(f'{role}_cpu_{stage}_ms' for role in ('master', 'worker') for stage in CPU_STAGES)
FULL_FIELDS = STAGE_FIELDS + CPU_FIELDS
OUTPUT_FIELDS = ('master_cpu_output_ms', 'worker_cpu_output_ms')
OUTPUT_TRACE = FULL_FIELDS + OUTPUT_FIELDS
# Allow 0.01 ms of rounding in the CSV, including binary float roundoff.
ROUNDING_MS = .01 + 1e-12
OPTIONAL_TIMINGS = (
    'gi_ms', 'worker_gi_ms', 'worker_primary_ms', 'copy_out_ms', 'copy_in_ms',
    'master_ready_ms', 'worker_ready_ms', 'merge_ms', 'blas_ms', 'worker_blas_ms',
    'worker_gi_end_ms', 'export_begin_ms', 'early_export_ms', 'early_import_ms', 'pack_ms',
)


def _milliseconds(row, name, key):
    try:
        value = float(row[name])
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError(f'Missing or invalid {name} at frame key {key}') from error
    if not math.isfinite(value) or value < 0:
        raise ValueError(f'Invalid {name} at frame key {key}')
    return value


def _summary(samples):
    ordered = sorted(samples)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else statistics.mean(ordered[mid-1:mid+1])
    return dict(mean=statistics.mean(samples), p50=median,
                p95=ordered[math.ceil(.95 * len(ordered)) - 1], max=ordered[-1])


def _check_cpu(measured, single, key):
    submission = 0.
    for role in ('master', 'worker'):
        stage = {name: measured[f'{role}_cpu_{name}_ms'] for name in CPU_STAGES}
        stage['output'] = measured.get(f'{role}_cpu_output_ms', 0.)
        if single and role == 'worker':
            if any(stage.values()):
                raise ValueError(f'Worker CPU timings present in single GPU trace at frame key {key}')
            continue
        if stage['rtpso'] - stage['setup'] > ROUNDING_MS:
            raise ValueError(f'{role} CPU RTPSO exceeds setup at frame key {key}')
        updates = sum(stage[name] for name in ('tlas', 'instances', 'heap', 'sbt', 'output'))
        if updates - stage['update'] > ROUNDING_MS:
            raise ValueError(f'{role} CPU update substages exceed update at frame key {key}')
        submission += stage['update'] + stage['record'] + stage['execute']
        # The first device's setup precedes the common submission interval.
        if role == 'master' and not single:
            submission += stage['setup']
    if not math.isclose(submission, measured['submit_ms'], rel_tol=0, abs_tol=ROUNDING_MS):
        raise ValueError(f'CPU stages disagree with submit_ms at frame key {key}')


def analyze_pipeline(active, passes, single):
    """Report CPU timing and GPU measurements independently for active frames.

    prior_gap_ms covers the interval since the preceding active frame finished.
    submit_ms, present_ms and drain_ms partition the host's render_ms interval.
    The other stages can overlap across queues and devices.
    """
    samples = {}
    entries = []
    steady = {}
    slowest = []
    previous = None
    fields = None
    for index, (host, gpu) in enumerate(zip_longest(active, passes)):
        if host is None or gpu is None:
            raise ValueError('Different numbers of active host and GPU frames')
        if any(name in gpu for name in OUTPUT_FIELDS):
            row_fields = OUTPUT_TRACE
        elif any(name in gpu for name in CPU_FIELDS):
            row_fields = FULL_FIELDS
        elif any(name in gpu for name in STAGE_FIELDS):
            row_fields = STAGE_FIELDS
        else:
            row_fields = ()
        if fields is None:
            fields = row_fields
            samples = {name: array('d') for name in fields}
        elif row_fields != fields:
            raise ValueError(f"Pipeline columns change at frame key {host['key']}")
        if not fields:
            continue

        key = int(host['key'])
        measured = {name: _milliseconds(gpu, name, key) for name in fields}
        total = measured['render_ms']
        parts = measured['submit_ms'] + measured['present_ms'] + measured['drain_ms']
        if total <= 0 or not math.isclose(parts, total, rel_tol=0, abs_tol=ROUNDING_MS):
            raise ValueError(f'Inconsistent render_ms at frame key {key}')
        if single and measured['worker_tlas_ms'] != 0:
            raise ValueError(f'Worker TLAS present in single GPU trace at frame key {key}')
        if fields in (FULL_FIELDS, OUTPUT_TRACE):
            _check_cpu(measured, single, key)
        for name, value in measured.items():
            samples[name].append(value)

        frame, level, area = (int(host[name]) for name in ('frame', 'level', 'area'))
        entry = previous != (frame - 1, level, area)
        previous = (frame, level, area)
        # Index into the existing stage arrays. Keep global statistics
        # inclusive of the first frame of every visit.
        if level not in steady:
            steady[level] = array('I')
        if not entry:
            steady[level].append(index)
        interval = _milliseconds(host, 'interval_ms', key)
        # Prefer the earlier row when frame intervals tie.
        rank = (interval, -index)
        if entry or len(slowest) < 5 or rank > slowest[0][:2]:
            record = dict(frame=frame, tick=int(host['tick']), key=key, level=level,
                          area=area, interval_ms=interval, **measured)
            for name in OPTIONAL_TIMINGS:
                if name in gpu:
                    record[name] = _milliseconds(gpu, name, key)
            if entry:
                entries.append(record)
            if len(slowest) < 5:
                heapq.heappush(slowest, (*rank, record))
            elif rank > slowest[0][:2]:
                heapq.heapreplace(slowest, (*rank, record))
    if not samples:
        return None
    return dict(frames=len(samples['render_ms']),
                stages={name: _summary(values) for name, values in samples.items()},
                after_entry_by_level={
                    str(level):dict(frames=len(indices),stages={
                        name:_summary([values[i] for i in indices]) for name,values in samples.items()
                    } if indices else {})
                    for level,indices in steady.items()},
                slowest=[record for _, _, record in sorted(slowest, reverse=True)],
                entries=entries)
