"""Run the independent GPU renderer twice, reversing physical devices for the second run."""
import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT/'build'
SIZES = ((641,361),(1280,720),(1920,1080))
COUNT = 48
SAMPLE_MODES = {'sample2':2,'sample3':3,'sample8':8}
FIXED = ('bottom25','bottom50','bottom75')
MODES = ('adaptive','stripe64','stripe128','bottom12','bottom87',*FIXED,*SAMPLE_MODES)


def select_devices(active, inventory, indices):
    chosen = []
    for index in indices:
        rows = [r for r in active if int(r['index']) == index and r['device8_fl12_1_dxr']=='1']
        if len(rows)!=1:
            raise ValueError(f'No unique compatible adapter {index}')
        matches = [r for r in inventory if r['luid']==rows[0]['luid'] and r['render_pci']]
        if len(matches)!=1:
            raise ValueError(f'Cannot verify physical identity of adapter {index}')
        if 'render_pci' in rows[0] and rows[0]['render_pci']!=matches[0]['render_pci']:
            raise ValueError(f'Transfer and DXR inventories disagree for adapter {index}')
        chosen.append(dict(index=index,luid=rows[0]['luid'],name=matches[0]['name'],
                           pci=matches[0]['render_pci'].casefold()))
    a,b = chosen
    if a['pci']==b['pci'] or a['luid']==b['luid']:
        raise ValueError('Two distinct physical devices required')
    return chosen


def expected_rows(mode, height):
    if mode not in MODES:
        raise ValueError(f'Unsupported partition {mode}')
    if mode in SAMPLE_MODES:
        return height
    if mode.startswith('stripe'):
        stripe=int(mode[6:])
        full,tail=divmod(height,2*stripe)
        return full*stripe + min(stripe,tail)
    if mode.startswith('bottom'):
        return (height*int(mode[6:])+50)//100
    return None


def validate(rows, messages, devices, mode='adaptive', direct_copy=False):
    master,worker=devices
    queue = 'DIRECT' if direct_copy else 'COPY'
    if [m for m in messages if m.startswith('transfer=')]!=[f'transfer={queue} {w}x{h}' for w,h in SIZES]:
        raise ValueError('Missing or unexpected transfer queue identity')
    if (f"master={master['luid']} worker={worker['luid']}" not in messages or
            f'{COUNT*len(SIZES)} dual-GPU frames matched full-frame reference' not in messages):
        raise ValueError('Unexpected adapter identity or incomplete GPU comparison')
    if len(rows)!=COUNT*len(SIZES):
        raise ValueError('Incomplete frame log')
    ranges = {}
    budget = SAMPLE_MODES.get(mode,0)
    sample_counts = (budget//2,budget-budget//2) if budget else (4,4)
    limits = (1/1024,1/2048) if budget else (0.,0.)
    peaks = [0.,0.]
    worker_pixels = 0
    for i,(w,h) in enumerate(SIZES):
        parts = set()
        for frame,r in enumerate(rows[i*COUNT:(i+1)*COUNT],1):
            if tuple(int(r[k]) for k in ('width','height','frame','cut')) != (w,h,frame,int(frame==25)):
                raise ValueError(f'Unexpected dimensions, frame sequence or camera cut at {w}x{h}/{frame}')
            part = int(r['worker_rows'])
            if not 0 < part <= h or (not budget and part==h):
                raise ValueError('Empty GPU partition')
            if int(r.get('worker_pixels',-1))!=w*part:
                raise ValueError(f'Worker pixel count differs at {w}x{h}/{frame}')
            worker_pixels+=w*part
            counts = tuple(int(r.get(k,-1)) for k in ('master_samples','worker_samples'))
            if counts != sample_counts:
                raise ValueError('Invalid per-device sample budget')
            for idx,key in enumerate(('max_abs_error','rgb_rmse')):
                value=float(r.get(key,'nan'))
                if not 0 <= value <= limits[idx]:
                    raise ValueError(f'{key} outside tolerance at {w}x{h}/{frame}')
                peaks[idx]=max(peaks[idx],value)
            if float(r['rgb_rmse'])>float(r['max_abs_error'])+1e-10:
                raise ValueError('RMSE exceeds absolute peak error')
            parts.add(part)
            for k in ('master_ms','worker_ms','export_ms','import_ms'):
                t = float(r[k])
                if not math.isfinite(t) or t<=0:
                    raise ValueError(f'Missing {k} at {w}x{h}/{frame}')
        expected=expected_rows(mode,h)
        if expected is not None and parts!={expected}:
            raise ValueError(f'Unexpected worker rows for {mode} at {h}: {parts}')
        if expected is None and len(parts)<2:
            raise ValueError('Static partition')
        ranges[f'{w}x{h}'] = [min(parts),max(parts)]
    return dict(master=master,worker=worker,frames=len(rows),worker_rows=ranges,mode=mode,queue=queue,
                samples=sample_counts,max_abs_error=peaks[0],max_frame_rmse=peaks[1],
                worker_pixels=worker_pixels,checked_pixels=COUNT*sum(w*h for w,h in SIZES))


def query(*args):
    data = subprocess.check_output(args,encoding='utf-8',timeout=30)
    return list(csv.DictReader(io.StringIO(data)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run')
    parser.add_argument('indices',type=int,nargs=2,metavar='INDEX')
    parser.add_argument('--mode',choices=(*MODES,'fixed','all'),default='adaptive')
    parser.add_argument('--direct-copy',action='store_true',help='Use the render queues for the handoff')
    args=parser.parse_args()
    if not re.fullmatch('[a-z0-9][a-z0-9-]+',args.run):
        parser.error('Invalid run name')
    root=ROOT/'runs'/args.run
    if root.exists():
        parser.error('Choose an unused run name')
    devices=select_devices(query(BUILD/'transfer_bench.exe','--list'),
                           query(BUILD/'dxr_inventory.exe'),args.indices)
    root.mkdir()
    program=BUILD/'renderer_check.exe'
    digest=hashlib.sha256(program.read_bytes()).hexdigest()
    results=[]
    modes=MODES if args.mode=='all' else FIXED if args.mode=='fixed' else [args.mode]
    jobs=[(mode,name,pair) for mode in modes
          for name,pair in [('forward',devices),('reverse',devices[::-1])]]
    for mode,name,pair in jobs:
        if hashlib.sha256(program.read_bytes()).hexdigest()!=digest:
            raise ValueError('Renderer binary changed')
        folder=root/name if len(modes)==1 else root/(mode+'-'+name)
        folder.mkdir()
        (folder/'plan.json').write_text(json.dumps(dict(program_sha256=digest,devices=pair,mode=mode,
                                                       direct_copy=args.direct_copy),indent=2))
        cmd = [program,*[str(d['index']) for d in pair],mode]
        if args.direct_copy:
            cmd.append('--direct-copy')
        with (folder/'frames.csv').open('wb') as out, (folder/'err.log').open('wb') as err:
            result=subprocess.run(cmd,stdout=out,stderr=err,timeout=90)
        (folder/'exit.txt').write_text(str(result.returncode))
        result.check_returncode()
        with (folder/'frames.csv').open() as fp:
            summary=validate(list(csv.DictReader(fp)),(folder/'err.log').read_text().splitlines(),pair,mode,args.direct_copy)
        results.append(summary)
        print(name,summary,flush=True)
    (root/'report.json').write_text(json.dumps(dict(program_sha256=digest,runs=results),indent=2))


if __name__=='__main__':
    main()
