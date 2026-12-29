"""Compare full-frame host captures at the same tick, independent of render serial."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import struct
import math

def load(folder):
    info = json.loads((folder/'plan.json').read_text())
    report = json.loads((folder/'report.json').read_text())
    settings = info['experiment']
    tick = settings['CAPTURE_EVERY']
    if not tick or info['config']['rt64_target_fps'] != 30:
        raise ValueError('Expected capture at 30 Hz')
    with (folder/'frames.csv').open() as src:
        demo = [r for r in csv.DictReader(src) if 60 < int(r['in_level']) <= 300]
    if [int(r['in_level']) for r in demo] != list(range(61, 301)):
        raise ValueError('Require one render per game update for image validation')
    index, = [i for i, row in enumerate(demo) if int(row['in_level']) == tick]
    row = demo[index]
    with (folder/'gpu.passes.csv').open() as src:
        gpu = list(csv.DictReader(src))[index]
    if int(gpu['frame']) != index or row['sub'] != '0' or row['demo'] != '1':
        raise ValueError('Unexpected subframe')
    if info['mode'] != 'single' and int(gpu['worker_rows']) <= 0:
        raise ValueError('Missing worker at capture')
    pair = [info['revision'], info['binaries'], info['config'],
            [settings[key] for key in ('DI','GI','REFLECTIONS','MASTER','SPLIT_PASS','PRESENT')],
            settings.get('MATERIAL_PT',0),
            [row[k] for k in ('level','area','tick','in_level','width','height','lights','static','dynamic')]]
    images = {}
    for fmt in ['ppm','rgba16f']:
        data = (folder/f'gpu-{index}.{fmt}').read_bytes()
        if hashlib.sha256(data).hexdigest() != report[fmt]:
            raise ValueError('Capture hash mismatch')
        w,h = int(row['width']), int(row['height'])
        if fmt == 'rgba16f':
            if len(data) != 8*w*h or not all(math.isfinite(x) for (x,) in struct.iter_unpack('<e', data)):
                raise ValueError('Invalid GI buffer')
        else:
            header = f'P6\n{w} {h}\n255\n'.encode()
            if not data.startswith(header) or len(data) != len(header)+3*w*h:
                raise ValueError('Invalid PPM')
        images[fmt] = data
    return pair, images, info['mode'], int(gpu['worker_rows'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path)
    parser.add_argument('candidates', type=Path, nargs='+')
    args = parser.parse_args()
    pair, ref, mode, _ = load(args.reference)
    if mode != 'single':
        raise ValueError('Use single as reference')
    passed = True
    for folder in args.candidates:
        other, img, mode, rows = load(folder)
        if other != pair:
            raise ValueError(f'Unmatched input or settings: {folder}')
        counts = {k: 0 if data == img[k] else sum(a!=b for a,b in zip(data,img[k]))
                  for k,data in ref.items()}
        print(folder.name, mode, 'worker_rows', rows, 'different_bytes', counts)
        passed &= not any(counts.values())
    raise SystemExit(0 if passed else 1)
