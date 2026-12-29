"""Verify single, forward and reverse host captures across a scripted level change."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

if __package__:
    from . import binding_trace, check_live
    from .camera import view_signature
else:
    import binding_trace
    import check_live
    from camera import view_signature

FORMATS = ('.ppm','.rgba16f','-filtered.rgba16f')
LEVELS = {None:6,'lobby':6,'bob':9,'jrb':12}


def check_plans(plans,entry_history=False):
    single,forward,reverse = plans
    for i,plan in enumerate(plans):
        opts = plan['options']
        if (opts['single']!=(i==0) or opts.get('reverse_pair',False)!=(i==2)
                or not opts.get('test') or opts.get('natural') or opts.get('level_camera')
                or opts.get('snapshot_gap') is not None
                or not opts['capture'] or not opts.get('bounces') or not opts.get('audit_filter')
                or opts.get('partition')!='adaptive' or plan.get('fallback')
                or (i and not all(opts.get(k) for k in ('probe_worker','audit_devices','audit_resources')))):
            raise ValueError('Expected single, forward and reversed adaptive path captures with filter and device audits')
        if any(plan[k]!=single[k] for k in ('revision','config','binaries')):
            raise ValueError('Build or game configuration mismatch')
        if not plan.get('adapter_pci'):
            raise ValueError('Missing render PCI evidence')
        if not entry_history and any(opts.get(k)!=single['options'].get(k) for k in ('ticks','capture','capture_start')):
            raise ValueError('Mismatched capture schedule')
        if entry_history and i and (not opts.get('audit_import') or not opts.get('audit_history') or opts['capture']!=1):
            raise ValueError('Entry comparison needs both import and history audits')
        if any(opts.get(k)!=single['options'].get(k) for k in (
                'scene','no_warmup','target','window_width','cycle_window',
                'borderless','cycle_borderless','glossy','gi','bounces','width')):
            raise ValueError('Mismatched route, camera or capture settings')
        if opts.get('material_pt',False)!=single['options'].get('material_pt',False):
            raise ValueError('Mismatched material path transport settings')
        if any(plan['experiment'].get(k)!=single['experiment'].get(k) for k in (
                'DI','GI','DENOISE','WIDTH','HEIGHT','REFLECTIONS','SPLIT_PASS','PRESENT','BOUNCES','GLOSSY','MATERIAL_PT')):
            raise ValueError('Mismatched lighting settings')
    for section,master,worker in [('adapter_pci','master','worker'),('experiment','MASTER','WORKER')]:
        a,b,c = (plan[section] for plan in plans)
        if (a[master]!=b[master] or b[master]==b[worker] or
                (b[master],b[worker])!=(c[worker],c[master])):
            raise ValueError(f'{section}: expected reversed physical GPU roles')
    for section,excluded in [('experiment',{'MASTER','WORKER','RUN'}),('options',{'test','reverse_pair'})]:
        def settings(plan):
            values = {k:v for k,v in plan[section].items() if k not in excluded}
            if section=='options':
                values.setdefault('material_pt',False)
            return values
        if settings(forward)!=settings(reverse):
            raise ValueError(f'Forward and reverse {section} differ')


def capture_window(rows, opts, *, entry_history=False, courtyard_cut=False):
    active = {int(r['tick']):r for r in rows if int(r['key'])}
    planned = check_live.capture_ticks(opts['ticks'],opts['capture'],opts.get('capture_start'))
    ticks = [t for t in planned if t in active]
    target = 26 if courtyard_cut else LEVELS[opts.get('scene')]
    entry = next((t for t,r in active.items() if int(r['level'])==target),None)
    before = active if entry_history else ticks
    if courtyard_cut and (opts.get('scene') or not entry_history or entry is None or
                          not any(t<entry and int(active[t]['level'])==6 for t in before)):
        raise ValueError('Courtyard cut requires the default route through the lobby')
    if (entry not in ticks or active[entry]['reset']!='1' or
            not any(t<entry and int(active[t]['level'])==16 for t in before) or
            not any(t>entry and int(active[t]['level'])==target and active[t]['reset']=='0' for t in ticks)):
        raise ValueError('Capture must cover grounds, first active target frame and a subsequent frame')
    return entry,ticks,[t for t in planned if t not in active]


def hashes(folder,tick,width,height,history=False):
    result = {}
    extra = ('-batch.rgba16f','-prev.rgba16f','-flow.rg16f') if history else ()
    for suffix in FORMATS+extra:
        path = folder/f'gpu-{tick}{suffix}'
        size = width*height*8
        if suffix=='.ppm':
            size = width*height*3+len(f'P6\n{width} {height}\n255\n')
        elif suffix.endswith('.rg16f'):
            size = width*height*4
        if path.stat().st_size!=size:
            raise ValueError(f'Incorrect capture length: {path}')
        digest = hashlib.sha256()
        with path.open('rb') as src:
            for block in iter(lambda:src.read(1<<20),b''):
                digest.update(block)
        result[suffix]=digest.hexdigest()
    return result


def check_entry_history(entry,opts,tracks,reports,*,courtyard_cut=False):
    ticks = list(range(entry,opts['ticks']+1))
    resets = [entry,entry+1] if courtyard_cut else [entry]
    if opts.get('capture_start')!=entry or len(ticks)<=len(resets) or len(tracks[0])<opts['ticks']:
        raise ValueError('Expected consecutive captures starting at entry within the single GPU route')
    for report in reports[1:]:
        h = report['history_audit']
        if (h['skipped_temporal_ticks']!=resets or [p['tick'] for p in h['pairs']]!=ticks[len(resets):]
                or not h['merge_pixels_checked'] or h['merge_pixels_checked']!=report['import_audit']['pixels']):
            raise ValueError('Incomplete import or history coverage after entry')
    return ticks


def courtyard_evidence(entry,ticks,tracks,reports):
    """Distinguish a real camera reversal from an accidental second reset."""
    for rows,report in zip(tracks,reports):
        if report.get('entry_cut_ticks')!=[entry+1]:
            raise ValueError('Expected exactly one post-entry cut on the courtyard route')
        group = [r for r in rows if int(r['tick']) in ticks]
        if len(group)!=len(ticks) or any(
                int(r['tick'])!=t or int(r['key'])!=8*t or int(r['level'])!=26 or
                int(r['in_level'])!=t-entry+1 or r['area']!=group[0]['area'] or
                int(r['reset'])!=int(t<=entry+1) for t,r in zip(ticks,group)):
            raise ValueError('Incomplete courtyard sequence or unexpected history reset')
    poses = []
    for report in reports[1:]:
        cameras = [f for f in report.get('camera_audit',{}).get('frames',[]) if f['tick'] in ticks]
        if [f['tick'] for f in cameras]!=ticks:
            raise ValueError('Expected a camera pair at every courtyard tick')
        poses.append([view_signature(f) for f in cameras])
    if poses[0]!=poses[1]:
        raise ValueError('Camera or scene differs across reversed GPU roles')
    dot = sum(a*b for a,b in zip(poses[0][0]['forward'],poses[0][1]['forward']))
    if not dot < -1e-5:
        raise ValueError('Expected a camera reversal immediately after courtyard entry')
    return dict(cut_tick=entry+1,recovery_tick=entry+2,forward_dot=dot,paired_ticks=len(ticks))


def compare(single,forward,reverse,entry_history=False,require_single=False,*,courtyard_cut=False):
    if courtyard_cut:
        entry_history = require_single = True
    folders = [single,forward,reverse]
    data = [check_live.inspect(f,write_report=False,include_report=True) for f in folders]
    plans,tracks,passes,reports = zip(*data)
    check_plans(plans,entry_history)
    opts = plans[0]['options']
    entry,ticks,inactive = capture_window(tracks[0],opts,entry_history=entry_history,courtyard_cut=courtyard_cut)
    single_ticks = set(ticks)
    if entry_history:
        ticks = check_entry_history(entry,plans[1]['options'],tracks,reports,courtyard_cut=courtyard_cut)
        inactive = []
    missing_single = sorted(set(ticks)-single_ticks)
    if require_single and missing_single:
        raise ValueError(f'Missing single GPU captures at ticks {missing_single}')
    fields = ('tick','in_level','key','sub','level','area','static','dynamic','lights','reset')
    signature = lambda rows: [tuple(r[k] for k in fields) for r in rows]
    if any(signature(rows)!=signature(tracks[0][:len(rows)] if entry_history else tracks[0]) for rows in tracks[1:]):
        raise ValueError('Scene tracks differ')
    cut = courtyard_evidence(entry,ticks,tracks,reports) if courtyard_cut else None
    bindings = None
    if any('binding_audit' in r for r in reports[1:]):
        bindings = binding_trace.compare(*(r.get('binding_audit') for r in reports[1:]))
    width = opts['width']
    height = width*9//16
    tables = [{int(p['key'])//8:p for p in trace} for trace in passes]
    frames = []
    errors = []
    for tick in ticks:
        base = f'gpu-{tick}'
        # A sparse single-GPU control only covers some of the dense dual captures.
        reset = tick==entry or (courtyard_cut and tick==entry+1)
        dense = entry_history and not reset
        captures = {f:hashes(f,tick,width,height,history=True) if dense else hashes(f,tick,width,height)
                    for f in (forward,reverse)}
        if tick in single_ticks:
            captures[single] = hashes(single,tick,width,height)
        row = dict(tick=tick,level=int(tracks[0][tick-1]['level']),
                   sha256={f.name:h for f,h in captures.items()})
        for i,side in enumerate(('forward','reverse'),1):
            gpu = tables[i][tick]
            split = int(gpu['split_y'])
            opposite = folders[3-i]
            reference = single if tick in single_ticks else opposite
            actual = captures[folders[i]]
            mismatch = [k for k in FORMATS if captures[reference][k]!=actual[k]]
            if dense:
                mismatch.extend(k for k in actual if k not in FORMATS and actual[k]!=captures[opposite][k])
            command = [check_live.ROOT/'build/compare.exe',reference/base,folders[i]/base,
                       str(width),str(height),str(split),str(opts['gi'])]
            if courtyard_cut and dense:
                # The first temporal comparison starts at the new pose.
                prior = f'gpu-{tick-1}'
                command.extend(['0',single/prior,folders[i]/prior,tables[i][tick-1]['split_y']])
            result = json.loads(subprocess.check_output(command))
            row[side] = dict(split_y=split,reference=reference.name,mismatch=mismatch,**result)
            if mismatch or result['rgb_max'] or result['gi_rmse'] or result['history_max']:
                errors.append(f'{side} tick {tick}: output mismatch {mismatch}')
            if reset and (result['reused'] or gpu['temporal']!='0'):
                errors.append(f'{side} tick {tick}: retained history across level change')
            if courtyard_cut and not reset and (gpu['temporal']!='1' or not result['master_reused']
                                                 or not result['worker_reused']):
                errors.append(f'{side} tick {tick}: incomplete two-sided recovery after cut')
            if courtyard_cut and dense and any(result[k]!=0 for k in (
                    'temporal_rmse','seam_temporal_rmse','gi_temporal_rmse','gi_seam_temporal_rmse')):
                errors.append(f'{side} tick {tick}: nonzero temporal residual after cut')
        frames.append(row)
    for side in ('forward','reverse'):
        if not any(r['tick']>entry and r[side]['master_reused'] and r[side]['worker_reused'] for r in frames):
            errors.append(f'{side}: no two-sided reuse after entry')
    return dict(passed=not errors,errors=errors,runs=[f.name for f in folders],
                adapter_pci=[p['adapter_pci'] for p in plans],
                active_frames=[r['filtered'] for r in reports],
                history=[r['history_audit'] for r in reports[1:]] if entry_history else None,
                entry=entry,courtyard_cut=cut,bindings=bindings,inactive_ticks=inactive,
                missing_single_ticks=missing_single,frames=frames)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--courtyard-cut',action='store_true',
                        help='Require matched single and dual captures of courtyard entry, reversal and recovery')
    parser.add_argument('--entry-history',action='store_true',
                        help='Check consecutive dual captures from entry. Use single GPU at overlapping ticks.')
    parser.add_argument('--require-single',action='store_true',
                        help='Reject any tick without a matching single GPU capture')
    for name in ('single','forward','reverse'):
        parser.add_argument(name,type=Path)
    args = parser.parse_args()
    try:
        report = compare(args.single,args.forward,args.reverse,args.entry_history,args.require_single,
                         courtyard_cut=args.courtyard_cut)
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as error:
        parser.error(str(error))
    print(json.dumps(report,indent=2,allow_nan=False))
    return 0 if report['passed'] else 1


if __name__=='__main__':
    sys.exit(main())
