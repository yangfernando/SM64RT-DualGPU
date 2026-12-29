"""Verify the entry history decision on each presented subframe."""
from itertools import zip_longest
import re
import struct


def settings(plan):
    opts = plan['options']
    flag = opts.get('audit_entry_history',False)
    trace = plan.get('entry_view_trace',False)
    exp = plan['experiment']
    uncapped = (opts.get('target')==0 and plan.get('entry_cut_trace') is True and
                plan.get('entry_snapshot')=='current' and not opts.get('capture'))
    if type(trace) is not bool or trace and not (opts.get('audit_camera') and not opts.get('fixed_work')
                                                 and (opts.get('target') or uncapped)):
        raise ValueError('Entry views require a camera test with entry snapshots')
    if (type(flag) is not bool or ('AUDIT_ENTRY_HISTORY' in exp)!=flag or
            flag and (type(exp['AUDIT_ENTRY_HISTORY']) is not int or exp['AUDIT_ENTRY_HISTORY']!=1
                      or not trace or not opts.get('test') or opts.get('natural') or opts.get('single')
                      or opts.get('partition')!='adaptive' or not opts.get('bounces') or opts.get('capture')
                      or opts.get('target') not in (60,120,240) or opts.get('width')!=1280
                      or not 1<=opts['ticks']<=1200 or exp.get('DENOISE')!=1)):
        raise ValueError('Invalid entry history settings')
    return trace,flag


def cuts(log,rows):
    allowed = set()
    previous = None
    for r in rows:
        if (previous and int(previous['in_level'])==1 and int(r['in_level'])>1 and
                not int(r['sub']) and int(r['key']) and int(previous['key']) and
                all(previous[k]==r[k] for k in ('level','area','demo'))):
            allowed.add((int(previous['tick']),int(r['tick'])))
        previous = r
    result = set()
    for line in log.splitlines():
        if not line.startswith('EntryCut'):
            continue
        match = re.fullmatch(r'EntryCut (\d+) (\d+)',line)
        if not match:
            raise ValueError('Malformed post-entry cut')
        before,after = map(int,match.groups())
        if (before,after) not in allowed or after in result:
            raise ValueError('Post-entry cut lacks an adjacent rendered entry')
        result.add(after)
    return result


def decisions(log,rows,passes,cut_ticks=(),*,uncapped=False):
    markers = []
    for line in log.splitlines():
        if line.startswith('EntryView'):
            match = re.fullmatch(r'EntryView (\d+) ([01]) ([01])',line)
            if not match:
                raise ValueError('Malformed entry view')
            markers.append(tuple(map(int,match.groups())))
    markers = iter(markers)
    entries = []
    for r,p in zip_longest((r for r in rows if int(r['key'])),passes):
        if r is None or p is None or r['key']!=p['key']:
            raise ValueError('Unpaired entry trace')
        if int(r['in_level'])!=1 and int(r['tick']) not in cut_ticks:
            continue
        key,tick,sub = (int(r[k]) for k in ('key','tick','sub'))
        marker = next(markers,None)
        expected = 8+int(r['frame'])%9999990 if uncapped else tick*8+sub
        if not marker or marker[0]!=key or key!=expected or (uncapped and sub):
            raise ValueError(f'Missing or out-of-order entry view at key {key}')
        _,original,effective = marker
        if not sub:
            entries.append(dict(tick=tick,level=int(r['level']),area=int(r['area']),
                                post_entry_cut=tick in cut_ticks,draws=[]))
        if (not entries or entries[-1]['tick']!=tick or
                (not sub and effective!=(0 if tick in cut_ticks else original))
                or (sub and not effective) or p['reset']!=str(int(not sub))
                or p['temporal']!=str(int(bool(sub))) or p['resolve']!=str(int(bool(sub)))):
            raise ValueError(f'Unexpected entry history at key {key}')
        entries[-1]['draws'].append(dict(key=key,sub=sub,split_y=int(p['split_y']),
                                        original=bool(original),effective=bool(effective)))
    if (not entries and not uncapped) or next(markers,None) is not None:
        raise ValueError('Missing entry or extra entry views')
    return entries


def verify_pixels(folder,entries,opts,history_pair):
    width,samples = opts['width'],opts['gi']
    height = width*9//16
    pairs = []
    expected = set()
    for entry in entries:
        draws = entry['draws']
        if [r['sub'] for r in draws]!=list(range(opts['target']//30)):
            raise ValueError(f"Incomplete entry capture at tick {entry['tick']}")
        for i,r in enumerate(draws):
            key = r['key']
            name = f'gpu-{key}'
            expected.add(name+'.rgba16f')
            if not i:
                # The first draw must have no weight from the preceding room.
                raw = (folder/(name+'.rgba16f')).read_bytes()
                if len(raw)!=width*height*8 or any(a not in (0,samples) for a, in struct.iter_unpack('<6xe',raw)):
                    raise ValueError(f'Invalid reset GI alpha at key {key}')
                continue
            expected.update(name+suffix for suffix in ('-prev.rgba16f','-batch.rgba16f','-flow.rg16f'))
            prev = draws[i-1]
            data = history_pair(folder,width,height,samples,(prev['key'],prev['split_y']),(key,r['split_y']))
            data['previous_key'] = data.pop('previous_tick')
            data['key'] = data.pop('tick')
            pairs.append(dict(tick=entry['tick'],level=entry['level'],sub=r['sub'],**data))
    actual = {p.name for p in folder.glob('gpu-*') if p.suffix in ('.rgba16f','.rg16f')}
    if actual!=expected or not pairs or not any(p['reused'] for p in pairs):
        raise ValueError('Missing, stale or unused entry history')
    return dict(pairs=pairs,pixels=sum(p['pixels'] for p in pairs),reused=sum(p['reused'] for p in pairs))
