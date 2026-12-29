"""Check both Primary outputs, worker GI transport and merged rows in a Sample capture."""
import argparse
import csv
import json
from pathlib import Path

from tools.dev.check_replay import capture_plan
from tools.validation.adapters import resolve
from tools.validation.common import manifest_file, positive_int


def inspect_frame(manifest, base, width, height, split, tail, local, positions=False):
    rows = height-split

    def read(suffix, size):
        path = manifest_file(manifest,base+suffix)
        if path.stat().st_size != size:
            raise ValueError(f'{path.name}: expected {size} bytes')
        data = path.read_bytes()
        if len(data)!=size:
            raise ValueError(f'{path.name}: truncated or extended')
        return data

    def first(a,b,stride,start):
        if a==b:
            return None
        for offset in range(0,len(a),65536):
            x,y = a[offset:offset+65536], b[offset:offset+65536]
            if x!=y:
                index = offset+next(i for i,(l,r) in enumerate(zip(x,y)) if l!=r)
                line,column = divmod(index//stride,width)
                return dict(x=column,y=start+line,byte=index%stride)
        raise ValueError('Mismatched buffer lengths')

    checks = {}
    primary_rows = rows if local else height
    fields = [('id','r32s',4),('depth','r32f',4),('normal','rgba16f',8)]
    if positions:
        fields.append(('position','rgba32f',16))
    for field,ext,stride in fields:
        size = width*primary_rows*stride
        checks[field] = first(read(f'-master-{field}.{ext}',size),read(f'-worker-{field}.{ext}',size),
                              stride,height-primary_rows)
    pitch = width*8
    if not tail and manifest_file(manifest,base+'-prefix.rgba16f').exists():
        raise ValueError(f'{base}: unexpected prefix')
    prefix = read('-prefix.rgba16f',(rows-tail)*pitch) if tail else b''
    last = read('-last.rgba16f',(tail or rows)*pitch)
    imported = read('-import.rgba16f',rows*pitch)
    checks['transport'] = first(prefix+last,imported,8,split)
    checks['merge'] = first(imported,read('.rgba16f',height*pitch)[split*pitch:],8,split)
    return dict(capture=base,split_y=split,tail_rows=tail,primary_pixels=width*primary_rows,
                worker_pixels=width*rows,first_mismatch=checks,bitwise_equal=not any(checks.values()))


def report(folder):
    manifest = folder/'plan.json'
    data = json.loads(manifest_file(manifest,'plan.json').read_text(encoding='utf-8-sig'))
    a,jobs = capture_plan(data)
    snapshot = manifest_file(manifest,'adapters.csv').read_text(encoding='utf-8-sig')
    pci = resolve(snapshot,a.master,a.worker)
    if pci!=data.get('adapter_pci'):
        raise ValueError('Adapter PCI evidence differs from plan')
    if not a.audit_rows:
        raise ValueError('Expected an adaptive --audit-rows GI plan')
    w,h,n,start = (positive_int(v,k,minimum) for v,k,minimum in
                   [(a.width,'width',1),(a.height,'height',1),(a.frames,'frames',1),(a.warmup,'warmup',0)])
    if n>12 or n+start>1000000 or w>7680 or h>4320 or (
            a.capture_splits is not None and len(a.capture_splits)!=n+start):
        raise ValueError('Invalid audit range')
    frames = []
    for prefix,_,options in jobs:
        if options['MODE']=='single':
            continue
        with manifest_file(manifest,prefix+'.passes.csv').open(encoding='utf-8-sig',newline='') as f:
            count = 0
            for i,row in enumerate(csv.DictReader(f)):
                split,rows,tail = (int(row[k]) for k in ('split_y','worker_rows','tail_rows'))
                expected = max((rows+6)//7,rows-3*((h+3)//4)) if options.get('STREAM') and rows>=4 else 0
                if (int(row['frame'])!=i or i>=n+start or not 0<split<h or rows!=h-split
                        or tail!=expected or (a.capture_splits and split!=a.capture_splits[i])):
                    raise ValueError(f'{prefix}: frame {i} partition mismatch')
                if i>=start:
                    frames.append(inspect_frame(manifest,f'{prefix}-{i}',w,h,split,tail,
                                                options.get('LOCAL_PRIMARY'),options.get('AUDIT_POSITIONS')))
                count += 1
            if count!=n+start:
                raise ValueError(f'{prefix}: incomplete pass log')
    return dict(run=folder.name,adapter_pci=pci,bounces=a.bounces,
                positions=a.audit_positions,frames=frames,
                worker_pixels=sum(f['worker_pixels'] for f in frames),
                bitwise_equal=all(f['bitwise_equal'] for f in frames))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder',type=Path)
    try:
        result = report(cli.parse_args().folder)
    except (AttributeError,KeyError,OSError,TypeError,ValueError) as error:
        cli.error(str(error))
    print(json.dumps(result,indent=2))
    return 0 if result['bitwise_equal'] else 3


if __name__=='__main__':
    raise SystemExit(main())
