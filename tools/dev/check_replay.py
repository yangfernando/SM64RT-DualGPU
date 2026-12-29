"""Compare identical RT64 Sample capture jobs across builds, including old clients."""
import argparse
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from tools.dev import run
from tools.validation.adapters import verify_sample


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def capture_plan(raw):
    # Older captures predate the optional readbacks and some camera paths.
    # Only supply defaults for fields absent from that generation's plan.
    recorded = raw['arguments']
    if not isinstance(recorded,dict):
        raise ValueError('Expected capture arguments')
    defaults = dict(audit_rows=False,audit_positions=False,capture_splits=None,bounces=None,material_pt=False,
                    swing=False,sweep=False)
    args = SimpleNamespace(**(defaults | recorded))
    if (raw.get('kind')!='plan' or args.dry_run or not 1<=args.capture_every<=args.frames or
            not args.modes or any(mode not in run.MODES for mode in args.modes) or
            len(set(args.modes))!=len(args.modes)):
        raise ValueError('Expected a dual Sample capture')
    if type(args.audit_positions) is not bool or type(args.audit_rows) is not bool:
        raise ValueError('Invalid audit flags')
    if args.audit_positions and not args.audit_rows:
        raise ValueError('Positions require a row audit')
    if args.audit_rows and (args.split_pass!='gi' or args.capture_every!=1 or args.frames>12
                            or args.gi<1 or args.denoise
                            or any(run.MODES[m]['MODE']!='adaptive' for m in args.modes)):
        raise ValueError('Invalid row audit plan')
    if args.bounces is not None and (type(args.bounces) is not int or not 1<=args.bounces<=8
                                     or args.split_pass!='gi' or args.gi<1 or args.denoise):
        raise ValueError('Invalid path GI settings')
    if type(args.material_pt) is not bool or args.material_pt and args.bounces is None:
        raise ValueError('Material path transport requires path GI')
    if args.capture_splits is not None:
        rows = args.capture_splits
        margin = (args.height+19)//20
        if (not isinstance(rows,list) or len(rows)!=args.frames+args.warmup or len(rows)>128
                or args.capture_every!=1 or args.split_pass!='gi' or args.gi<1 or args.denoise
                or not set(args.modes).issubset({'adaptive-full','adaptive-wide','stream'})
                or any(type(y) is not int or not margin<=y<=args.height-margin for y in rows)):
            raise ValueError('Invalid row replay plan')
    jobs = run.plan(args)
    omitted = {k.upper() for k in ('swing','sweep') if k not in recorded}
    expected = [[prefix,name,{k:v for k,v in opts.items() if k not in omitted}] for prefix,name,opts in jobs]
    if expected!=raw['jobs']:
        raise ValueError('Unexpected capture jobs')
    return args,jobs


def inspect_capture(folder):
    raw = load(folder/'plan.json')
    args,jobs = capture_plan(raw)
    frames = list(range(args.warmup+args.capture_every-1,args.warmup+args.frames,args.capture_every))
    first = load(folder/'repeat-ppm.json')
    revision = first['revision']
    client = first.get('client_revision',revision)
    hashes = first['binaries']
    if (set(hashes)!={'sample.exe','rt64lib.dll'} or
            not all(re.fullmatch('[a-f0-9]{64}',s) for s in (revision,client,*hashes.values()))):
        raise ValueError(f'Invalid build identity in {folder}')
    expected = dict(run.metadata(args,revision),kind='measured',binaries=hashes)
    partitions = {}
    files = {}
    for prefix,name,options in jobs:
        splits = run.validate_job(args,folder,prefix,options)
        if list(splits)!=frames:
            raise ValueError(f'Missing capture in {prefix}')
        if options['MODE']!='single':
            partitions[prefix] = list(splits.values())
        for ext in ('ppm','rgba16f'):
            if name!='display':
                path = folder/f'{name}-{ext}.json'
                meta = load(path)
                verify_sample(path,meta)
                if (any(meta.get(k)!=v for k,v in expected.items()) or meta['comparison']!=name or
                        meta.get('capture_splits')!=args.capture_splits or
                        meta.get('bounces')!=args.bounces or
                        meta.get('material_pt',False) is not args.material_pt or
                        meta['format']!=ext or meta.get('client_revision',revision)!=client or
                        len(meta['frames'])!=len(frames)):
                    raise ValueError(f'Inconsistent capture metadata for {name}-{ext}')
                for frame,row in zip(frames,meta['frames']):
                    for field,base in [('reference','display-1'),('candidate',prefix)]:
                        if row[field]!=dict(file=f'{base}-{frame}.{ext}',frame=frame,
                                           input_id=f"{meta['replay']}-{frame}"):
                            raise ValueError(f'Mismatched {field} at {prefix}-{frame}')
                    if row.get('split_y',0)!=splits[frame]:
                        raise ValueError(f'Mismatched split at {prefix}-{frame}')
            for frame in frames:
                path = folder/f'{prefix}-{frame}.{ext}'
                files[path.name] = run.digest(path)
    return dict(revision=revision,client_revision=client,binaries=hashes,
                jobs=raw['jobs'],frames=frames,files=files,partitions=partitions,
                adapter_pci=raw.get('adapter_pci'))


def divergent_files(files):
    return [name for name,value in files.items() if value!=files['display-1-'+name.rsplit('-',1)[1]]]


def reversed_jobs(jobs):
    # Keep job order, labels and all rendering options. The worker-only
    # single-GPU control also uses MASTER to select its sole device.
    master,worker = jobs[0][2]['MASTER'],jobs[2][2]['MASTER']
    if master==worker:
        raise ValueError('Repeat requires distinct adapter roles')
    swap = {master:worker,worker:master}
    return [[prefix,name,{key:swap[value] if key in ('MASTER','WORKER') else value
                          for key,value in options.items()}] for prefix,name,options in jobs]


def compare(old, new, same_build=False, reverse_pair=False):
    if same_build or reverse_pair:
        if any(old[k]!=new[k] for k in ('revision','client_revision','binaries')):
            raise ValueError('Repeat requires identical renderer and client builds')
        pci = old.get('adapter_pci')
        if pci and reverse_pair:
            pci = dict(master=pci['worker'],worker=pci['master'])
        if not pci or pci!=new.get('adapter_pci'):
            raise ValueError('Repeat requires matching render PCI evidence')
    elif old['revision']==new['revision'] or old['binaries']['rt64lib.dll']==new['binaries']['rt64lib.dll']:
        raise ValueError('Expected two distinct renderer builds')
    expected = reversed_jobs(old['jobs']) if reverse_pair else old['jobs']
    if expected!=new['jobs'] or old['frames']!=new['frames'] or old['files'].keys()!=new['files'].keys():
        raise ValueError('Replay jobs or capture windows differ')
    if not (same_build or reverse_pair) and new['client_revision']!=new['revision'] and (
            new['client_revision']!=old['revision'] or
            new['binaries']['sample.exe']!=old['binaries']['sample.exe']):
        raise ValueError('Mixed client does not match the reference executable')
    files = new['files']
    changed = [name for name,value in files.items() if old['files'][name]!=value]
    # Compare each mode with the display GPU again. The same defect in both
    # versions could otherwise pass a cross-version comparison.
    divergent = divergent_files(files)
    original = divergent_files(old['files'])
    return dict(files_checked=len(files),changed=changed,divergent=divergent,
                reference_divergent=original,partitions_equal=old.get('partitions')==new.get('partitions'),
                passed=bool(files) and not changed and not divergent and not original)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference',type=Path)
    parser.add_argument('candidate',type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--same-build',action='store_true',help='Check two separate runs of identical binaries')
    group.add_argument('--reverse-pair',action='store_true',help='Same binaries and workload with the two GPUs swapped')
    args = parser.parse_args()
    if args.reference.samefile(args.candidate):
        parser.error('Choose separate run directories')
    old,new = map(inspect_capture,(args.reference,args.candidate))
    result = compare(old,new,args.same_build,args.reverse_pair)
    print(json.dumps(dict(**result,reference=old,candidate=new),indent=2))
    return 0 if result['passed'] else 1


if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,TypeError,KeyError,AttributeError) as error:
        print(f'Invalid capture: {error}',file=sys.stderr)
        sys.exit(2)
