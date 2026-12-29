"""Recheck the three 4K material PT pairs and compare locked images to a higher sample budget."""
import argparse
from array import array
import csv
import hashlib
import json
import math
from pathlib import Path
import subprocess

if __package__:
    from . import check_live
else:
    import check_live


ROOT = Path(__file__).resolve().parents[2]
PRESETS = ((4,4),(4,8),(8,8))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def signature(rows, fields):
    return [tuple(row[k] for k in fields) for row in rows]


def snapshot(folder, gi, depth, dual, realtime):
    plan, rows, passes, report = check_live.inspect(folder,write_report=False,include_report=True)
    e, opts = plan['experiment'], plan['options']
    require(report.get('material_pt') and not opts.get('medium_debug') and
            opts['single']==(not dual) and opts['realtime']==realtime and
            (e['WIDTH'],e['HEIGHT'],e['GI'],e['BOUNCES'],e['DENOISE'])==(3840,2160,gi,depth,1)
            and not opts.get('fixed_work') and not plan.get('fallback'),folder.name)
    require(not dual or (plan['worker_probe']['ok'] and e['WORKER']!=e['MASTER']),folder.name)
    for row in passes:
        require(float(row['gi_ms'])>0 and all((float(row[k])>0 if dual else float(row[k])==0)
                for k in ('worker_gi_ms','copy_out_ms','copy_in_ms','payload_bytes')),folder.name)
    if realtime:
        clock = report['clock']
        require(clock['updates']==700 and clock['missing_updates']==0 and abs(clock['hz']-30)<0.03
                and len(passes)==report['active']['frames'] and not opts['capture'],folder.name)
        with (folder/'logic.csv').open() as f:
            track = signature(csv.DictReader(f),('tick','level','area','in_level'))
        require(len(track)==700,folder.name)
    else:
        require(opts['capture'] and opts['audit_filter'] and opts['scene']=='jrb',folder.name)
        track = signature(rows,('tick','key','level','area','static','dynamic','lights','reset'))
    return (plan['binaries'],e['MASTER']),track,report


def compare_images(directory, reference, tick, samples):
    args = [ROOT/'build/compare.exe',reference/f'gpu-{tick}',directory/f'gpu-{tick}',
            '3840','2160','1080',str(samples)]
    m = json.loads(subprocess.check_output(args))
    # A higher path count changes history weights. Compare final RGB only.
    return dict(ssim=m['ssim'],rmse=m['rgb_rmse'],
                psnr_db=20*math.log10(255/m['rgb_rmse']) if m['rgb_rmse'] else None)


def digest(path):
    with path.open('rb') as f:
        h=hashlib.sha256()
        for block in iter(lambda:f.read(1024*1024),b''):
            h.update(block)
        return h.digest()


def event_counts(folder):
    """Count pixels with a nonzero event in a current-batch diagnostic capture."""
    plan,_,passes,report=check_live.inspect(folder,write_report=False,include_report=True)
    require(report.get('medium_debug') and plan['experiment']['GI']==4,'Expected GI 4 diagnostic')
    width=plan['experiment']['WIDTH']
    height=plan['experiment']['HEIGHT']
    opts=plan['options']
    scheduled=check_live.capture_ticks(opts['ticks'],opts['capture'],opts.get('capture_start'))
    counts={}
    for row in passes:
        tick=int(row['key'])//8
        if tick not in scheduled:
            continue
        totals=[0,0,0,0]
        with (folder/f'gpu-{tick}.rgba16f').open('rb') as f:
            for _ in range(height):
                bits=array('H')
                bits.fromfile(f,width*4)
                # Surface alpha must equal four. No temporally retained hits.
                active=[i for i in range(0,len(bits),4) if bits[i+3]]
                require(all(bits[i+3]==0x4400 for i in active),'Unexpected history in diagnostic')
                totals[3]+=len(active)
                for c in range(3):
                    values=[bits[i+c] for i in active]
                    require(set(values)<={0,0x3400,0x3800,0x3a00,0x3c00},'Invalid path fraction')
                    totals[c]+=len(values)-values.count(0)
            require(not f.read(1),'Trailing diagnostic data')
        counts[tick]=dict(zip(('absorption','layered_alpha','caustic','surfaces'),totals))
    require(counts,'No active captures')
    return counts


def summarize(tag, reference=None):
    result = {}
    version = None
    tracks = {}
    for gi,depth in PRESETS:
        key = f'{gi}{depth}'
        group = result[key] = {}
        for kind in ('rt','img') if reference else ('rt',):
            folders = [ROOT/'runs'/f'mpt-{key}-{kind}-{tag}-{side}' for side in ('s','d')]
            for idx,folder in enumerate(folders):
                identity,track,report = snapshot(folder,gi,depth,bool(idx),kind=='rt')
                if version is None:
                    version=identity
                require(version==identity and tracks.setdefault(kind,track)==track,folder.name)
                if kind=='rt':
                    group['dual' if idx else 'single'] = dict(run=folder.name,active=report['active'],
                        levels=report['levels'],hz=report['clock']['hz'],
                        replaced=report['clock']['replaced_snapshots'])
            if kind=='rt':
                group['fps_ratio']=group['dual']['active']['fps']/group['single']['active']['fps']
            else:
                metrics = json.loads((folders[1]/'quality.json').read_text())
                require(metrics and {m['level'] for m in metrics}=={16,12},key)
                group['images']={}
                for m in metrics:
                    tick=m['tick']
                    require(m['ssim']==1 and m['rgb_rmse']==m['gi_rmse']==m['history_rmse']==0,key)
                    for suffix in ('.ppm','.rgba16f','-filtered.rgba16f'):
                        path=f'gpu-{tick}{suffix}'
                        require(digest(folders[0]/path)==digest(folders[1]/path),path)
                    group['images'][tick]=compare_images(folders[1],reference,tick,gi)
    if reference:
        identity,track,_=snapshot(reference,32,8,True,False)
        require(version==identity and tracks['img']==track,'Reference build or replay differs')
    return dict(binaries=version[0],reference=reference.name if reference else None,presets=result)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag',nargs='?')
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--reference',type=Path,help='Dual GI 32 / 8 locked JRB run for the image comparison')
    mode.add_argument('--events',type=Path,help='Summarize an independent GI 4 --medium-debug capture')
    args=parser.parse_args()
    if not args.events and not args.tag:
        parser.error('Pass a run tag or use --events')
    result=event_counts(args.events) if args.events else summarize(args.tag,args.reference)
    print(json.dumps(result,indent=2,allow_nan=False))
