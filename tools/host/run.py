"""Run the built-in game demo with isolated saves and a stock or experimental DLL."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
if __package__:
    from .build import OUT, ROOT, REVISION
else:
    from build import OUT, ROOT, REVISION


def summarize(rows, width, height, target):
    sample = [r for r in rows if 60 < int(r['in_level']) <= 300]
    if not sample or int(sample[0]['in_level']) > 63 or int(sample[-1]['in_level']) < 298:
        raise ValueError('Incomplete demo window')
    if {(r['level'], r['area']) for r in sample} != {('30', '1')}:
        raise ValueError('Expected the first US demo in level 30 area 1')
    if any(int(b['frame']) != int(a['frame']) + 1 or
           (int(b['in_level']), int(b['sub'])) <= (int(a['in_level']), int(a['sub']))
           for a, b in zip(sample, sample[1:])):
        raise ValueError('Non-monotonic demo frames')
    if any((int(r['width']), int(r['height']), int(r['target'])) != (width, height, target)
           or r['demo'] != '1' for r in sample):
        raise ValueError('Unexpected window or frame settings')
    result = dict(level=int(sample[0]['level']), area=int(sample[0]['area']), renders=len(sample),
                  ticks=len({r['tick'] for r in sample}))
    for key in ('interval_ms', 'draw_ms', 'static', 'dynamic', 'lights'):
        values = sorted(float(r[key]) for r in sample)
        if not all(math.isfinite(x) and (x > 0 if key.endswith('_ms') else x >= 0) for x in values):
            raise ValueError(key)
        result[key] = dict(mean=statistics.mean(values), p50=statistics.median(values),
                           p95=values[math.ceil(.95*len(values))-1], p99=values[math.ceil(.99*len(values))-1],
                           minimum=min(values), maximum=max(values))
    result['fps'] = 1000 / result['interval_ms']['mean']
    return result


def stage_bridge(capture, live=False, route=False, *, suite=None, material_pt=False):
    if material_pt:
        if not live or suite is not None:
            raise ValueError('Material PT requires the live host')
        if not __package__:
            import sys
            sys.path.insert(0,str(ROOT))
        from tools.dev.prepare import material_build
        tree, _ = material_build()
        print(f'Material PT renderer: {tree.name}',flush=True)
    else:
        tree = ROOT/(ROOT/'build/dev-path.txt').read_text().strip()
    dll = tree/'bin/Release/rt64lib.dll'
    if dll.name != 'rt64lib.dll' or not dll.resolve().is_relative_to(ROOT/'build'):
        raise ValueError('Unexpected renderer build')
    dest = ROOT/('build/host-live' if live else 'build/host-lab')
    if material_pt:
        dest = ROOT/'build/host-live-material'
    if suite is not None:
        if not live or not route or not re.fullmatch('[a-z0-9][a-z0-9-]+',suite):
            raise ValueError('Invalid test suite')
        dest = ROOT/'build'/('soak-'+suite)
    dest.mkdir(exist_ok=suite is None)
    for lib in OUT.glob('*.dll'):
        shutil.copyfile(dll if lib.name.lower() == 'rt64lib.dll' else lib, dest/lib.name)
    shutil.copytree(OUT/'res', dest/'res', dirs_exist_ok=True)
    name = 'host_capture.exe' if capture else 'host_bridge.exe'
    if live:
        name = 'host_route.exe' if route else 'host_live.exe'
    return Path(shutil.copyfile(OUT/name, dest/name))


def stock_identity(out):
    """Check stock files in place. Never replace a mismatched installation."""
    original = out/'sm64.us.f3dex2e.exe'
    files = [out/'host_probe.exe',out/'rt64lib.dll',out/'res/base.zip']
    if original.is_file():
        files.append(original)
    hashes = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    packaged = out.parents[1]/'lib/rt64/rt64lib.dll'
    if hashes['rt64lib.dll']!=hashlib.sha256(packaged.read_bytes()).hexdigest():
        raise ValueError('Stock DLL differs from the packaged host renderer')
    return hashes


def launch(name, width, target, mode='stock', master=None, worker=None, capture=False, gi=2):
    if not re.fullmatch('[a-z0-9][a-z0-9-]+', name):
        raise ValueError(name)
    height = width * 9 // 16
    folder = ROOT/'runs'/name
    folder.mkdir()
    if mode != 'stock':
        if not master or (mode != 'single' and (not worker or worker.lower() == master.lower())):
            raise ValueError('Specify master and distinct worker LUIDs')
        if capture and target != 30:
            raise ValueError('Use --target 30 for paired image checks')
    exe = OUT/'host_probe.exe' if mode == 'stock' else stage_bridge(capture)
    stock = stock_identity(OUT) if mode=='stock' else None
    args = [exe, '--savepath', folder.as_posix(), '--configfile', 'host.txt', '--windowed']
    cfg = dict(fullscreen='false', window_w=width, window_h=height, vsync='false', master_volume=0,
               rt64_upscaler=0, rt64_res_scale=100, rt64_target_fps=target, rt64_gi='true',
               rt64_sphere_lights='true', rt64_denoiser='true', rt64_max_lights=6)
    if mode != 'stock':
        cfg['rt64_denoiser'] = 'false'
    (folder/'host.txt').write_text(''.join(f'{k} {v}\n' for k,v in cfg.items()), encoding='ascii')
    info = dict(revision=REVISION, config=cfg, binaries={p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                for p in (exe, exe.with_name('rt64lib.dll'), exe.parent/'res/base.zip')})
    env = {k:v for k,v in os.environ.items() if not k.startswith(('SM64RT_', 'HOST_'))}
    env.update(SDL_AUDIODRIVER='dummy', HOST_TRACE=str(folder/'frames.csv'))
    info['mode'] = mode
    if stock is not None:
        info['stock_before'] = stock
        if any(stock[k]!=v for k,v in info['binaries'].items()):
            raise ValueError('Stock files changed during preparation')
    if mode != 'stock':
        # Record the first 120 submitted demo draws separately from host intervals.
        extras = dict(HOST=1, RUN=str(folder/'gpu'), SPLIT_PASS='gi', MODE=mode,
                      MASTER=master, WIDTH=width, HEIGHT=height, DI=1, GI=gi, REFLECTIONS=2,
                      FRAMES=120, CAPTURE_EVERY=120 if capture else 0, PRESENT='tearing')
        if mode != 'single':
            extras.update(WORKER=worker, SPLIT=25, SEGMENTS=4, LOCAL_PRIMARY=1)
        if mode == 'adaptive':
            extras.update(WIDE=1, POSE=1, STREAM=1)
        info['experiment'] = extras
        env.update({'SM64RT_'+k:str(v) for k,v in extras.items()})
    (folder/'plan.json').write_text(json.dumps(info, indent=2))
    with (folder/'out.log').open('wb') as stdout, (folder/'err.log').open('wb') as stderr:
        run = subprocess.run(args, cwd=exe.parent, env=env, stdout=stdout, stderr=stderr, timeout=100)
    (folder/'exit.txt').write_text(str(run.returncode))
    run.check_returncode()
    if f'Render buffer: {width}X{height}' not in (folder/'out.log').read_text(errors='replace'):
        raise ValueError('Unconfirmed internal resolution')
    with (folder/'frames.csv').open() as src:
        result = summarize(list(csv.DictReader(src)), width, height, target)
    if stock is not None:
        after = stock_identity(OUT)
        if after!=stock:
            raise ValueError('Stock files changed during replay')
        result['stock_after'] = after
    if mode != 'stock':
        with (folder/'gpu.passes.csv').open() as src:
            passes = list(csv.DictReader(src))
        if len(passes) != 120 or any(float(p['gi_ms']) <= 0 for p in passes):
            raise ValueError('Missing GI timing')
        keys = ['gi_ms']
        if mode != 'single':
            keys.extend(['worker_gi_ms','copy_out_ms','copy_in_ms','merge_ms','worker_rows'])
            if any(float(p[k]) <= 0 for k in keys for p in passes):
                raise ValueError('Missing worker or merge data')
        result['first_120'] = {k: statistics.mean(float(p[k]) for p in passes) for k in keys}
        if capture:
            if result['ticks'] != 240 or result['renders'] != 240:
                raise ValueError('Capture skipped a game update')
            for suffix in ('ppm','rgba16f'):
                path, = folder.glob('gpu-*.'+suffix)
                result[suffix] = hashlib.sha256(path.read_bytes()).hexdigest()
    (folder/'report.json').write_text(json.dumps(result, indent=2))
    print(name, result, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('name')
    parser.add_argument('--width', type=int, choices=[1280,1920,3840], default=1920)
    parser.add_argument('--target', type=int, choices=[30,60,120,240], default=120)
    parser.add_argument('--mode', choices=['stock','single','bottom','adaptive'], default='stock')
    parser.add_argument('--master')
    parser.add_argument('--worker')
    parser.add_argument('--capture', action='store_true')
    parser.add_argument('--gi', type=int, choices=range(1,33), default=2)
    options = parser.parse_args()
    launch(**vars(options))
