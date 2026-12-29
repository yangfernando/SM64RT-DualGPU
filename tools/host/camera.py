"""Verify the cameras used by the two RT64 views and compare a pitch control."""
import argparse
import csv
import json
import math
from pathlib import Path
import subprocess

HEADER = 'key,worker,x,y,z,dx,dy,dz,fov,instances,background,foreground'.split(',')


def view_signature(frame):
    return {k:frame[k] for k in ('eye','forward','fov_deg','instances','background','foreground','sky_bound')}


def capped_entries(rows,frames,cut_ticks=()):
    """A repeated entry view must be identical, including after a skipped subframe."""
    entries = []
    active = [r for r in rows if int(r['key'])]
    if len(active)!=len(frames):
        raise ValueError('Unpaired capped entry frames')
    for r,f in zip(active,frames):
        if int(r['in_level'])!=1 and int(r['tick']) not in cut_ticks:
            continue
        tick = int(r['tick'])
        if not entries or tick!=entries[-1]['tick']:
            pose = view_signature(f)
            entries.append(dict(tick=tick,level=int(r['level']),area=int(r['area']),
                                post_entry_cut=tick in cut_ticks,
                                subframes=[],history_resets=0,temporal_frames=0))
        if view_signature(f)!=pose:
            raise ValueError(f'Changed view during entry tick {tick}')
        entry = entries[-1]
        entry['subframes'].append(int(r['sub']))
        entry['history_resets'] += int(f['reset'])
        entry['temporal_frames'] += int(f['temporal'])
    return entries


def uncapped_cuts(rows,frames,cut_ticks):
    """Track the next presented frame without inferring an update from its key."""
    events = []
    active = [r for r in rows if int(r['key'])]
    for i,(r,f) in enumerate(zip(active,frames)):
        if not i or int(active[i-1]['in_level'])!=1 or int(r['in_level'])<=1:
            continue
        def contiguous(j):
            a,b = active[j-1],active[j]
            return (int(b['frame'])==int(a['frame'])+1 and
                    all(a[k]==b[k] for k in ('level','area','demo')))
        if not contiguous(i):
            continue
        dot = sum(a*b for a,b in zip(frames[i-1]['forward'],f['forward']))
        # A reversal is sufficient evidence. Roll can also trigger a cut
        # even when the two forward vectors point the same way.
        if f['tick'] not in cut_ticks:
            if dot < -1e-5:
                raise ValueError(f"Unmarked post-entry reversal at tick {f['tick']}")
            continue
        following = None
        if i+1<len(active) and contiguous(i+1):
            following = {k:frames[i+1][k] for k in ('tick','key','reset','temporal')}
        events.append(dict(tick=f['tick'],key=f['key'],forward_dot=dot,following=following))
    if {e['tick'] for e in events}!=set(cut_ticks):
        raise ValueError('Missing post-entry camera pair')
    return events


def audit_camera(folder,passes,opts,primary=None,*,rows=None,tail=(),cut_ticks=(),entry_trace=False):
    capped = bool(opts.get('target') and not opts.get('capture'))
    live = opts.get('realtime',False) or capped or (entry_trace and not opts.get('capture'))
    if live:
        # Live tests can submit multiple subframes for a single update.
        anchors = [r for r in rows or () if int(r['key'])]
    else:
        with (folder/'gpu.devices.csv').open(newline='') as src:
            anchors = [r for r in csv.DictReader(src) if r['key']!='7']
    if not passes or len(passes)!=len(anchors):
        raise ValueError('Camera anchor count mismatch')
    if tail:
        # WM_CLOSE may leave GPU draws without a host row. Validate their
        # paired poses too, but exclude them from gameplay event statistics.
        last = int(passes[-1]['key'])
        for p in tail:
            key = int(p['key'])
            if not capped or key<=last or key%8>=opts['target']//30:
                raise ValueError('Invalid closing camera key')
            anchors.append(dict(key=p['key'],tick=key//8,sub=key%8))
            last = key
    coverage = {r['tick']:r for r in primary['frames']} if primary else {}
    first = opts.get('capture_start')
    control = opts.get('level_camera',False)
    frames = []
    with (folder/'gpu.camera.csv').open(newline='') as src:
        data = csv.reader(src,strict=True)
        header = next(data,None)
        if header not in (HEADER,HEADER+['sky_index']):
            raise ValueError('Invalid camera trace header')
        for i,(p,anchor) in enumerate(zip([*passes,*tail],anchors)):
            key = p['key']
            tick,sub = ((int(anchor['tick']),int(anchor['sub'])) if live else divmod(int(key),8))
            a,b = next(data,[]),next(data,[])
            if ((sub and not live) or (capped and (tick,sub)!=divmod(int(key),8)) or
                    len(a)!=len(header) or len(b)!=len(header) or
                    a[:2]!=[key,'1'] or b[:2]!=[key,'0'] or a[2:12]!=b[2:12] or anchor['key']!=key):
                raise ValueError(f'Tick {tick} unpaired or mismatched cameras')
            x,y,z,dx,dy,dz,fov = map(float,a[2:9])
            instances,bg,fg = map(int,a[9:12])
            if (not all(math.isfinite(v) for v in (x,y,z,dx,dy,dz,fov))
                    or not 0<fov<math.pi or abs(math.hypot(dx,dy,dz)-1)>1e-5
                    or (not live and instances!=int(anchor['instances'])) or instances<=0 or min(bg,fg)<0):
                raise ValueError(f'Tick {tick} invalid camera or instance counts')
            if control and tick>=first and (abs(dy)>1e-5 or (tick==first and p['reset']!='1')):
                raise ValueError(f'Tick {tick} expected a horizontal view beginning at a reset')
            # RT64 getViewDirection returns the transformed +Z axis. The
            # right-handed perspective projects primary rays toward -Z.
            pitch = math.degrees(math.asin(max(-1.,min(1.,-dy))))
            row = dict(tick=tick,eye=[x,y,z],forward=[-dx,-dy,-dz],pitch_deg=pitch,
                       fov_deg=math.degrees(fov),instances=instances,background=bg,foreground=fg)
            if live and i<len(passes):
                row.update(key=int(key),sub=sub,level=int(anchor['level']),area=int(anchor['area']),
                           serial=int(p['serial']),split_y=int(p['split_y']),reset=p['reset']=='1',
                           temporal=p['temporal']=='1',keep_split=p['keep_split']=='1',pose_cut=p['pose_cut']=='1',
                           master_ready_ms=float(p['master_ready_ms']),worker_ready_ms=float(p['worker_ready_ms']))
            if 'sky_index' in header:
                # Descriptor slots are local to each device. Only compare presence.
                master,worker = int(b[12]),int(a[12])
                if min(master,worker)<-1 or (master<0)!=(worker<0):
                    raise ValueError(f'Tick {tick} inconsistent sky binding')
                row.update(sky_bound=master>=0,master_sky_index=master,worker_sky_index=worker)
            if tick in coverage and 'coverage' in coverage[tick]:
                row.update({name:coverage[tick][name] for name in ('hits','pixels','upper_hits','lower_hits','coverage')})
            if i<len(passes):
                frames.append(row)
        if next(data,None) is not None:
            raise ValueError('Extra camera records')
    if control and not any(r['tick']==first for r in frames):
        raise ValueError('No camera control start frame')
    result = dict(control=control,paired_frames=len(frames),closing_pairs=len(tail),frames=frames)
    if capped or (live and entry_trace):
        result['entries'] = capped_entries(rows,frames,cut_ticks)
        if not capped:
            result['post_entry_cuts'] = uncapped_cuts(rows,frames,cut_ticks)
    return result


def annotate_balance(frames,balance):
    """Keep cut and confirmation on the same GPU serials as the convergence test."""
    by_serial = {r['serial']:r for r in frames}
    for kind in ('reset','pose_cut'):
        for event in balance[kind]['events']:
            points = {}
            for name in ('cut','confirmation'):
                serial = event[name+'_frame']
                if serial is None:
                    continue
                r = by_serial.get(serial)
                if not r or r['key']!=event['host_keys'][name] or (name=='cut' and not r[kind]):
                    raise ValueError(f'Camera and balance traces disagree at serial {serial}')
                points[name] = {k:r[k] for k in ('tick','sub','pitch_deg','split_y','temporal','keep_split')}
            event['camera'] = points


def compare_rows(normal,control,start):
    if not normal or len(normal)!=len(control):
        raise ValueError('Camera track lengths differ')
    pairs = []
    for a,b in zip(normal,control):
        tick = a['tick']
        if (any(a[k]!=b[k] for k in ('tick','instances','background','foreground','fov_deg'))
                or math.dist(a['eye'],b['eye'])>.02):
            raise ValueError(f'Tick {tick} position, projection or scene counts differ')
        if tick<start:
            if a!=b:
                raise ValueError(f'Tick {tick} differed before the control')
            continue
        def heading(row):
            x,_,z = row['forward']
            length = math.hypot(x,z)
            if length<1e-5:
                raise ValueError(f'Tick {tick} undefined horizontal heading')
            return x/length,z/length
        if math.dist(heading(a),heading(b))>1e-4 or abs(b['pitch_deg'])>.001:
            raise ValueError(f'Tick {tick} heading changed or control not level')
        if 'coverage' in a or 'coverage' in b:
            if 'coverage' not in a or 'coverage' not in b or a['pixels']!=b['pixels']:
                raise ValueError('Unmatched primary coverage')
            pairs.append(dict(tick=tick,pitch_deg=a['pitch_deg'],instances=a['instances'],
                              pixels=a['pixels'],hits=a['hits'],level_hits=b['hits'],
                              coverage=a['coverage'],level_coverage=b['coverage']))
    if not pairs or pairs[0]['tick']!=start:
        raise ValueError('Missing paired entry capture')
    return pairs


def cut_sequence(rows,passes,report,tick):
    """Compare only complete poses. The recovery frame may already interpolate."""
    host = [r for r in rows if int(r['key'])]
    cameras = report['camera_audit']['frames']
    if (len(host)!=len(passes) or len(host)!=len(cameras) or
            tick not in report.get('entry_cut_ticks',[]) or
            [(e['tick'],e['post_entry_cut']) for e in report.get('entry_views',[])
             if e['tick'] in (tick-1,tick)]!=[(tick-1,False),(tick,True)]):
        raise ValueError('Missing post-entry cut or paired frames')
    group = [(r,p,c) for r,p,c in zip(host,passes,cameras)
             if tick-1<=int(r['tick'])<=tick+1 and not int(r['sub'])]
    if len(group)!=3:
        raise ValueError('Expected consecutive entry, cut and recovery updates')
    poses = []
    for i,(r,p,c) in enumerate(group):
        if (int(r['tick'])!=tick-1+i or c['tick']!=int(r['tick']) or p['key']!=r['key']
                or int(r['in_level'])!=1+i or any(r[k]!=group[0][0][k] for k in ('level','area'))
                or p['reset']!=str(int(i<2)) or p['temporal']!=str(int(i==2))
                or p['resolve']!=p['temporal'] or (i<2 and float(r['alpha'])!=1)):
            raise ValueError('Invalid entry, cut or recovery state')
        if i<2:
            poses.append(dict(scene={k:r[k] for k in ('level','area','static','dynamic','lights')},
                              camera=view_signature(c)))
    return poses


def compare_entry(realtime,reference,*,cut=False):
    """Compare the first rendered update of the requested scene to lockstep."""
    if __package__:
        from .check_live import inspect
    else:
        from check_live import inspect
    plan,rows,passes,live = inspect(realtime,write_report=False,include_report=True)
    ref,other,ref_passes,locked = inspect(reference,write_report=False,include_report=True)
    a,b = plan['options'],ref['options']
    capped = a.get('target') in (30,60,120,240) and not a.get('capture')
    uncapped = a.get('target')==0 and plan.get('entry_view_trace') and not a.get('capture')
    if (not (a.get('realtime') or capped or uncapped) or not b.get('capture') or (not cut and not a.get('scene')) or
            not a.get('audit_camera') or not b.get('audit_camera') or b.get('level_camera') or
            any(a.get(k)!=b.get(k) for k in ('scene','width','gi','bounces','glossy','partition')) or
            a.get('material_pt',False)!=b.get('material_pt',False) or
            any(plan[k]!=ref[k] for k in ('revision','binaries','adapter_pci'))):
        raise ValueError('Expected paired live and lockstep camera runs')
    if cut:
        events = live['camera_audit'].get('post_entry_cuts',[])
        if (not uncapped or len(events)!=1 or b.get('capture')!=1 or b.get('snapshot_gap') is not None
                or b.get('capture_start')!=events[0]['tick']-1):
            raise ValueError('Expected one uncapped cut and a continuous lockstep reference from entry')
        tick = events[0]['tick']
        observed = cut_sequence(rows,passes,live,tick)
        if observed!=cut_sequence(other,ref_passes,locked,tick):
            raise ValueError('Entry or cut camera and scene counts differ')
        return dict(live=realtime.name,reference=reference.name,cut_tick=tick,recovery_tick=tick+1,
                    forward_dot=events[0]['forward_dot'],poses=observed)
    tick = live['held_scene']['first']
    reference_tick = locked['held_scene']['first']
    if (not capped and reference_tick!=tick) or tick not in live.get('current_entry_ticks',[]):
        raise ValueError('Missing current entry snapshot')
    def entry(report,host,start):
        group = [r for r in host if int(r['tick'])==start]
        frames = [f for f in report['camera_audit']['frames'] if f['tick']==start]
        if (not group or len(frames)!=len(group) or group[0]['reset']!='1' or
                any(int(r['in_level'])!=1 or float(r['alpha'])!=1 for r in group)):
            raise ValueError('Entry must be a complete reset frame')
        return [({k:r[k] for k in ('level','area','static','dynamic','lights')},view_signature(frame))
                for r,frame in zip(group,frames)]
    observed = entry(live,rows,tick)
    expected, = entry(locked,other,reference_tick)
    if any(v!=expected for v in observed):
        raise ValueError(f'Tick {tick} entry camera or scene counts differ')
    mode = 'capped' if capped else 'realtime' if a.get('realtime') else 'uncapped'
    return {mode:realtime.name,'reference':reference.name,
            'tick':tick,'reference_tick':reference_tick,'scene':a['scene'],
            'entry_frames':len(observed),'camera':expected[1]}


def compare(normal,control):
    if __package__:
        from .check_live import inspect
    else:
        from check_live import inspect
    a,track,_,report = inspect(normal,write_report=False,include_report=True)
    b,other,_,second = inspect(control,write_report=False,include_report=True)
    def common(plan):
        options = {k:v for k,v in plan['options'].items() if k not in ('test','level_camera')}
        options.setdefault('material_pt',False)
        experiment = {k:v for k,v in plan['experiment'].items() if k not in ('RUN','LEVEL_CAMERA')}
        return options,experiment,plan['config'],plan['binaries'],plan['revision'],plan['adapter_pci']
    if a['options'].get('level_camera') or not b['options'].get('level_camera') or common(a)!=common(b):
        raise ValueError('Expected paired normal and horizontal control runs')
    def signature(rows):
        keys = ('key','tick','level','area','in_level','static','dynamic','lights','reset')
        return [tuple(r[k] for k in keys) for r in rows]
    if signature(track)!=signature(other):
        raise ValueError('Different game snapshots')
    pairs = compare_rows(report['camera_audit']['frames'],second['camera_audit']['frames'],
                         a['options']['capture_start'])
    return dict(normal=normal.name,control=control.name,adapter_pci=a['adapter_pci'],
                binaries=a['binaries'],paired_frames=report['camera_audit']['paired_frames'],pairs=pairs)


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument('--entry',action='store_true',help='Compare live scene entry against lockstep')
    modes.add_argument('--cut',action='store_true',help='Compare uncapped entry and post-entry cut against lockstep')
    cli.add_argument('normal',type=Path)
    cli.add_argument('control',type=Path)
    args = cli.parse_args()
    try:
        result = (compare_entry(args.normal,args.control,cut=args.cut) if args.entry or args.cut
                  else compare(args.normal,args.control))
        print(json.dumps(result,indent=2,allow_nan=False))
    except (OSError,ValueError,TypeError,KeyError,csv.Error,subprocess.SubprocessError) as error:
        cli.error(str(error))
