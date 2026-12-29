"""Plan RT64 Sample replays on any host. Execute only on an interactive Windows desktop."""
import argparse
from contextlib import contextmanager
import csv
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.dev.prepare import verify, digest, material_build
from tools.validation.adapters import resolve
from tools.phase0.baseline import read_run
from tools.validation.performance import read_passes, TIMESTAMP_BASIS

MODES = {
    'pose': dict(MODE='adaptive', SEGMENTS=4, LOCAL_PRIMARY=1, WIDE=1, POSE=1),
    'stream': dict(MODE='adaptive', SEGMENTS=4, LOCAL_PRIMARY=1, WIDE=1, STREAM=1),
    'pose-stream': dict(MODE='adaptive', SEGMENTS=4, LOCAL_PRIMARY=1, WIDE=1, POSE=1, STREAM=1),
    'adaptive': dict(MODE='adaptive', SEGMENTS=4, LOCAL_PRIMARY=1),
    'adaptive-wide': dict(MODE='adaptive', SEGMENTS=4, LOCAL_PRIMARY=1, WIDE=1),
    'adaptive-full': dict(MODE='adaptive'),
    'bottom25fast': dict(MODE='bottom', SPLIT=25, SEGMENTS=4, LOCAL_PRIMARY=1),
    **{f'bottom{p}': dict(MODE='bottom', SPLIT=p) for p in (15, 20, 25, 30, 35, 40, 50)},
    **{f'fixed{p}': dict(MODE='fixed', SPLIT=p) for p in (25, 35, 40, 45, 50, 55, 60, 65, 75)},
    'dynamic': dict(MODE='dynamic'),
    'sample': dict(MODE='sample'),
    **{f'stripe{s}': dict(MODE='stripe', STRIPE=s) for s in (64, 128)},
    'packed50': dict(MODE='fixed', SPLIT=50, PACKED=1),
    **{f'segments{s}': dict(MODE='fixed', SPLIT=50, SEGMENTS=s) for s in (2, 3, 4)},
}


def parse(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('run_id')
    version = cli.add_mutually_exclusive_group()
    version.add_argument('--reference-run', help='Use the verified Sample and DLL of a prior local timing run')
    version.add_argument('--client-run', help='Capture with an earlier Sample and the current DLL in isolation')
    cli.add_argument('--master', type=str.upper, required=True, help='display adapter LUID')
    cli.add_argument('--worker', type=str.upper, required=True)
    cli.add_argument('--modes', choices=list(MODES), nargs='+', default=[])
    cli.add_argument('--capture-splits',help='Replay one split row or comma-separated rows including warmup')
    cli.add_argument('--audit-rows',action='store_true',help='Capture worker GI before export and after import, plus both primary buffers')
    cli.add_argument('--audit-positions',action='store_true',
                     help='Also compare world-space hit positions with --audit-rows (16 bytes/pixel per GPU)')
    cli.add_argument('--bounces',type=int,choices=range(1,9),
                     help='Use path GI with this bounce limit. Omit for legacy GI.')
    cli.add_argument('--material-pt',action='store_true',
                     help='Use experimental material-aware path transport')
    cli.add_argument('--split-pass', choices=('di','gi'), default='di',
                     help='Pass to split and capture as raw RGBA16F')
    cli.add_argument('--present', choices=('default','tearing','off'), default='default',
                     help='Original Present(0,0), allow tearing, or suppress Present for diagnosis')
    for name, default in [('width', 1920), ('height', 1080), ('di', 4), ('gi', 2),
                          ('reflections', 2), ('warmup', 300), ('frames', 1000),
                          ('capture-every', 0), ('timeout', 1800)]:
        cli.add_argument('--' + name, type=int, default=default)
    cli.add_argument('--dred', action='store_true', help='Enable D3D12 device removal diagnostics (capture only)')
    for name in ('motion', 'sweep', 'swing', 'denoise', 'dry-run'):
        cli.add_argument('--' + name, action='store_true')
    a = cli.parse_args(argv)
    if a.audit_positions and not a.audit_rows:
        cli.error('--audit-positions requires --audit-rows')
    if a.material_pt and a.bounces is None:
        cli.error('--material-pt requires --bounces')
    if a.bounces is not None and (a.split_pass!='gi' or a.reference_run or a.client_run):
        cli.error('Path GI requires --split-pass gi and the current renderer and client')
    if a.audit_rows and (a.split_pass!='gi' or a.capture_every!=1 or a.frames>12
                         or a.client_run or a.reference_run or not a.modes
                         or any(MODES[m]['MODE']!='adaptive' for m in a.modes)):
        cli.error('Row audit requires a current adaptive GI capture every frame, up to 12 measured frames')
    if a.client_run is not None and not a.capture_every:
        cli.error('--client-run is restricted to capture runs')
    for selected in (a.reference_run, a.client_run):
        if selected is not None and not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}', selected):
            cli.error('Choose a local reference run ID')
    if a.motion + a.sweep + a.swing > 1:
        cli.error('Choose only one camera path')
    if a.split_pass != 'gi' and any(MODES[m]['MODE']=='adaptive' or MODES[m].get('LOCAL_PRIMARY')
                                    for m in a.modes):
        cli.error('Adaptive and cropped Primary modes require --split-pass gi')
    if a.dred and not a.capture_every:
        cli.error('Use --dred only with --capture-every, never for performance')
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}', a.run_id):
        cli.error('Choose an ASCII run ID with letters, digits, hyphens or underscores')
    if a.master == a.worker or not all(re.fullmatch('[0-9A-F]{8}-[0-9A-F]{8}', x)
                                       for x in (a.master, a.worker)):
        cli.error('Specify two distinct LUIDs from inventory.cmd')
    if not (64 <= a.width <= 7680 and 64 <= a.height <= 4320 and 1 <= a.di <= 32
            and 0 <= a.gi <= 32 and 0 <= a.reflections <= 32 and a.timeout > 0):
        cli.error('Invalid dimensions, samples or timeout')
    if not (a.warmup >= 0 and a.frames >= 1 and a.frames + a.warmup <= 1000000
            and 0 <= a.capture_every <= a.frames):
        cli.error('Invalid frame or capture count')
    if (len(set(a.modes)) != len(a.modes) or ('sample' in a.modes and a.di < 2)
            or any(MODES[m].get('STRIPE', 0) >= a.height for m in a.modes)):
        cli.error('Repeated mode, insufficient samples or stripe height too large')
    if a.split_pass == 'gi' and (not a.gi or a.denoise or {'sample','packed50'}.intersection(a.modes)):
        cli.error('GI splitting requires positive GI, no history and spatial RGBA16F modes')
    if a.capture_splits is not None:
        total = a.warmup+a.frames
        if (a.split_pass!='gi' or a.capture_every!=1 or total>128 or not a.modes
                or not set(a.modes).issubset({'adaptive-full','adaptive-wide','stream'})
                or a.client_run or a.reference_run):
            cli.error('Row replay needs a current GI capture every frame, up to 128 frames including warmup, '
                      'with adaptive-full, adaptive-wide or stream')
        tokens = a.capture_splits.split(',')
        if len(tokens) not in (1,total) or any(not re.fullmatch('[0-9]{1,4}',t) for t in tokens):
            cli.error('Expected one split row or one per frame including warmup')
        margin = (a.height+19)//20
        if any(not margin<=int(t)<=a.height-margin for t in tokens):
            cli.error('Split row must be within 5-95 percent of the render height')
        a.capture_splits = list(map(int,tokens)) * (total if len(tokens)==1 else 1)
    return a


def plan(a):
    settings = {key.upper(): int(getattr(a, key)) for key in
                ('width', 'height', 'di', 'gi', 'reflections', 'motion', 'sweep', 'swing', 'denoise')}
    settings.update(WARMUP=a.warmup, FRAMES=a.warmup+a.frames, CAPTURE_EVERY=a.capture_every,
                    SPLIT_PASS=a.split_pass, PRESENT=a.present, DRED=int(a.dred))
    if getattr(a,'bounces',None) is not None:
        settings['BOUNCES'] = a.bounces
    if getattr(a,'material_pt',False):
        settings['MATERIAL_PT'] = 1
    result = []
    for index in range(1 if a.capture_every else 3):
        singles = [('display', a.master), ('other', a.worker)]
        if a.capture_every:
            singles.insert(1, ('repeat', a.master))
        elif index % 2:
            singles.reverse()
        for name, luid in singles:
            result.append((f'{name}-{index+1}', name, dict(settings, MODE='single', MASTER=luid)))
        for mode in a.modes:
            options = dict(settings, MASTER=a.master, WORKER=a.worker, **MODES[mode])
            if a.audit_rows:
                options['AUDIT_ROWS']=1
                if getattr(a,'audit_positions',False):
                    options['AUDIT_POSITIONS']=1
            if a.capture_splits:
                options.update(SEGMENTS=4,CAPTURE_SPLITS=','.join(map(str,a.capture_splits)))
            result.append((f'{mode}-{index+1}', mode,options))
    return result


def metadata(a, revision):
    result = dict(revision=revision, scene='RT64 Sample', width=a.width, height=a.height,
                split_pass=a.split_pass, present=a.present,
                replay='sample-v1-' + ('swing200' if a.swing else 'sweep250' if a.sweep else 'sine240' if a.motion else 'static'),
                settings=(f'{a.width}x{a.height}-di{a.di}-gi{a.gi}-r{a.reflections}-denoise{int(a.denoise)}-native'
                          f'-split-{a.split_pass}-present-{a.present}'))
    if getattr(a,'bounces',None) is not None:
        result['bounces'] = a.bounces
        result['settings'] += f'-path-b{a.bounces}'
    if getattr(a,'material_pt',False):
        result['material_pt'] = True
        result['settings'] += '-material-pt'
    return result


def save(path, data):
    with path.open('x', encoding='utf-8') as f:
        json.dump(data, f, indent=2, allow_nan=False)
        f.write('\n')


def validate_job(a, folder, prefix, options):
    if options.get('MATERIAL_PT'):
        markers = (folder/(prefix+'.log')).read_text(errors='replace')
        roles = set(re.findall(r'(?m)^SM64RT_MATERIAL_PT_V1 (master|worker) emitters=\d+$',markers))
        if roles != ({'master'} if options['MODE']=='single' else {'master','worker'}):
            raise ValueError(f'{prefix}: expected material path transport on every active adapter')
    read_run(folder / (prefix+'.csv'), a.warmup, a.frames)
    passes = folder / (prefix+'.passes.csv')
    stats = read_passes(passes, a.warmup, a.frames, a.height, TIMESTAMP_BASIS)
    if options['MODE'] in ('dynamic','adaptive') and stats['same_frame_ready_pairs'] != a.frames:
        raise ValueError(f'{prefix}: dynamic split requires valid calibrated timestamps on both paths')
    with passes.open(newline='') as f:
        splits = {}
        previous = (a.height * 25 + 50) // 100
        previous_gap = 0.
        last_horizon = None
        velocity = 0.
        for i, row in enumerate(csv.DictReader(f)):
            rows = int(row['worker_rows'])
            split = int(row['split_y'])
            mode = options['MODE']
            if mode in ('fixed', 'bottom'):
                expected = (a.height * options['SPLIT'] + 50) // 100
            elif mode == 'stripe':
                s = options['STRIPE']
                expected = a.height // (2*s) * s + min(a.height % (2*s), s)
            elif mode == 'dynamic':
                expected = split if 0 < split < a.height else -1
            elif mode == 'adaptive':
                wide = options.get('WIDE', 0)
                margin = (a.height * (5 if wide else 15) + 99) // 100
                percent = 16 if wide and previous_gap > .20 else 2
                limit = max(1, a.height * percent // 100) if i else 0
                expected = a.height - split
                shift = int(row.get('pose_rows',0))
                if options.get('POSE'):
                    horizon = float(row['horizon'])
                    predicted = horizon if last_horizon is None else last_horizon + velocity
                    innovation = horizon - predicted
                    cut = abs(innovation) > .035
                    delta = 0. if last_horizon is None else horizon-last_horizon
                    displacement = delta if cut else velocity + .75 * innovation
                    expected_shift = max(-.28,min(.28,.83*displacement))*a.height
                    if not (-.5 <= horizon <= .5 and abs(predicted-float(row['predicted_horizon'])) < 1e-8
                            and abs(expected_shift-shift) <= .5000001 and int(row['pose_cut']) == cut):
                        raise ValueError(f'{prefix}: inconsistent camera prediction at frame {i}')
                    last_horizon, velocity = horizon, 0. if cut else delta
                elif shift:
                    raise ValueError(f'{prefix}: unexpected pose offset at frame {i}')
                projected = min(a.height-margin,max(margin,previous+shift))
                if a.capture_splits:
                    if split!=a.capture_splits[i] or rows!=a.height-split:
                        raise ValueError(f'{prefix}: capture split mismatch at frame {i}')
                elif not margin <= rows <= a.height - margin or abs(rows - projected) > limit:
                    raise ValueError(f'{prefix}: invalid GI controller step at frame {i}')
                tail = max((rows+6)//7, rows-3*((a.height+3)//4)) if options.get('STREAM') and rows>=4 else 0
                if int(row.get('tail_rows',0)) != tail:
                    raise ValueError(f'{prefix}: incorrect streamed region at frame {i}')
                if tail and i >= a.warmup:
                    clocks = [float(row[k] or 0.) for k in ('worker_gi_end_ms','export_begin_ms',
                              'copy_out_ms','copy_in_ms','worker_ready_ms')]
                    if not all(math.isfinite(v) and v > 0 for v in clocks):
                        raise ValueError(f'{prefix}: incomplete streaming timestamps at frame {i}')
                previous = rows
                m, w = (float(row[key] or 0.) for key in ('master_ready_ms','worker_ready_ms'))
                previous_gap = abs(m-w)/max(m,w) if m and w else 0.
            else:
                expected = a.height if mode == 'sample' else 0
            boundary = a.height - rows if mode in ('bottom','adaptive') else (rows if mode in ('fixed','dynamic') else 0)
            if rows != expected or split != boundary:
                raise ValueError(f'{prefix}: unexpected split at frame {i}')
            if rows and a.split_pass == 'gi':
                if not (float(row['worker_gi_ms']) > 0 and float(row['worker_di_ms']) == 0
                        and float(row['gi_ms']) > 0 and float(row['di_ms']) > 0):
                    raise ValueError(f'{prefix}: missing or unexpected GI work at frame {i}')
            if a.capture_every and i >= a.warmup and (i+1-a.warmup) % a.capture_every == 0:
                splits[i] = split
                for ext in ('ppm', 'rgba16f'):
                    path = folder / f'{prefix}-{i}.{ext}'
                    size = a.width*a.height*8 if ext == 'rgba16f' else (
                        a.width*a.height*3 + len(f'P6\n{a.width} {a.height}\n255\n'))
                    if path.stat().st_size != size:
                        raise ValueError(f'Incomplete capture {path}')
    return splits


def manifests(a, folder, meta, jobs, splits):
    if not a.capture_every:
        files = {key: [] for key in ['display', 'other', *a.modes]}
        for prefix, name, _ in jobs:
            files[name].append(prefix+'.csv')
        adapters = {a.master: files.pop('display'), a.worker: files.pop('other')}
        save(folder/'manifest.json', dict(meta, display=a.master, adapters=adapters, modes=files,
                                         timestamp_basis=TIMESTAMP_BASIS, warmup=a.warmup, frames=a.frames))
        return
    reference = jobs[0][0]
    for prefix, name, _ in jobs[1:]:
        for fmt in ('ppm', 'rgba16f'):
            frames = []
            for frame, split in splits[prefix].items():
                pair = {}
                for key, base in [('reference', reference), ('candidate', prefix)]:
                    pair[key] = dict(file=f'{base}-{frame}.{fmt}', frame=frame,
                                     input_id=f'{meta["replay"]}-{frame}')
                if split:
                    pair['split_y'] = split
                frames.append(pair)
            info = dict(meta, format=fmt, frames=frames, comparison=name)
            if fmt == 'rgba16f':
                info['peak'] = 1.0
            save(folder/f'{name}-{fmt}.json', info)


def binary_ids(directory):
    return {name: digest(directory/name) for name in ('sample.exe','rt64lib.dll')}


def prior_build(run_id):
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}',run_id):
        raise ValueError('Invalid reference run ID')
    manifest = ROOT/'runs'/run_id/'manifest.json'
    data = json.loads(manifest.read_text(encoding='utf-8'))
    revision = data['revision']
    if (data['kind']!='measured' or data['scene']!='RT64 Sample' or
            not isinstance(revision,str) or not re.fullmatch('[0-9a-f]{64}',revision)):
        raise ValueError('Expected a measured RT64 Sample reference')
    tree, info = verify(ROOT/'build'/('rt64-'+revision[:16]))
    directory = tree/'bin/Release'
    if info['revision']!=revision or binary_ids(directory)!=data['binaries']:
        raise ValueError('Reference binaries or revision differ from the original measurement')
    return tree, info


@contextmanager
def replay_build(a):
    if a.reference_run:
        tree, info = prior_build(a.reference_run)
    elif getattr(a,'material_pt',False):
        tree, info = material_build()
    else:
        tree, info = verify()
    directory = tree/'bin/Release'
    if not a.client_run:
        yield directory, info['revision'], info['revision']
        return
    old, source = prior_build(a.client_run)
    if source['revision']==info['revision']:
        raise ValueError('Choose an earlier client build')
    # Windows resolves rt64lib.dll next to the executable. Never replace
    # either build's files, and never put mixed binaries in a release tree.
    with tempfile.TemporaryDirectory(dir=ROOT/'build',prefix='sample-abi-') as name:
        isolated = Path(name)
        shutil.copyfile(old/'bin/Release/sample.exe',isolated/'sample.exe')
        for dll in directory.glob('*.dll'):
            shutil.copyfile(dll,isolated/dll.name)
        shutil.copytree(directory/'res',isolated/'res')
        yield isolated, info['revision'], source['revision']


def main(argv=None):
    a = parse(argv)
    jobs = plan(a)
    if a.dry_run:
        print(json.dumps(dict(kind='plan', jobs=jobs), indent=2))
        return
    if os.name != 'nt':
        raise ValueError('Windows DXR required. Use --dry-run to inspect the plan.')
    with replay_build(a) as (cwd, revision, client_revision):
        execute(a, jobs, cwd, revision, client_revision)


def query_inventory():
    return subprocess.check_output([ROOT/'build/dxr_inventory.exe'],encoding='utf-8',timeout=30)


def execute(a, jobs, cwd, revision, client_revision):
    if getattr(a,'material_pt',False) and b'SM64RT_MATERIAL_PT_V1' not in (cwd/'rt64lib.dll').read_bytes():
        raise ValueError('Rebuild the experimental rt64lib.dll before using --material-pt')
    inventory = query_inventory()
    pci = resolve(inventory,a.master,a.worker)
    exe = cwd / 'sample.exe'
    meta = dict(metadata(a, revision), kind='measured', binaries=binary_ids(cwd),adapter_pci=pci)
    if a.capture_splits:
        meta['capture_splits'] = a.capture_splits
    if revision!=client_revision:
        meta['client_revision'] = client_revision
    folder = ROOT / 'runs' / a.run_id
    folder.mkdir(parents=True, exist_ok=False)
    (folder/'adapters.csv').write_text(inventory,encoding='utf-8',newline='\n')
    save(folder/'plan.json', dict(kind='plan', arguments=vars(a), jobs=jobs, adapter_pci=pci))
    clean = {k: v for k, v in os.environ.items() if not k.upper().startswith('SM64RT_')}
    splits = {}
    for prefix, _, options in jobs:
        print('Running', prefix, flush=True)
        env = dict(clean, SM64RT_RUN=os.path.relpath(folder/prefix, cwd))
        env.update({'SM64RT_'+k: str(v) for k,v in options.items()})
        with (folder/(prefix+'.log')).open('xb') as log:
            subprocess.run([str(exe)], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                           stdout=log, stderr=subprocess.STDOUT, timeout=a.timeout, check=True)
        splits[prefix] = validate_job(a, folder, prefix, options)
    manifests(a, folder, meta, jobs, splits)
    print(folder)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        sys.exit(f'Replay aborted. Review the run logs. {e}')
