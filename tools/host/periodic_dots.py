"""Detect repeated isolated dark pixels in native RT64 P6 captures."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path


def scan(path):
    with path.open('rb') as src:
        if src.readline() != b'P6\n':
            raise ValueError('Expected native P6 capture')
        w, h = map(int, src.readline().split())
        if min(w, h) < 3 or src.readline() != b'255\n':
            raise ValueError('Invalid dimensions or pixel format')
        pixels = src.read()
    if len(pixels) != 3*w*h:
        raise ValueError('Unexpected PPM payload size')
    # Avoid conflating large dark regions, silhouettes and isolated outliers.
    # Green is checked in display code values, not linear radiance.
    g = pixels[1::3]
    counts = Counter()
    for y in range(1, h-1):
        for i in range(y*w+1, (y+1)*w-1):
            t = g[i]+45
            if t < g[i-1] and t < g[i+1] and t < g[i-w] and t < g[i+w]:
                counts[((i % w) % 64, y % 64)] += 1
    return dict(width=w, height=h, isolated=sum(counts.values()),
                peak=max(counts.values(), default=0),
                phases=[dict(x=x, y=y, count=n) for (x,y), n in counts.most_common(8)])


def scan_sequence(folder):
    plan = json.loads((folder/'plan.json').read_text(encoding='utf-8-sig'))
    opts = plan['options']
    if type(opts.get('capture')) is not int or opts['capture']!=1:
        raise ValueError('Sequence requires --capture 1')
    start, end = opts.get('capture_start'),opts.get('ticks')
    if type(start) is not int or type(end) is not int or not 1<=start<end:
        raise ValueError('Sequence requires consecutive ticks from capture_start through ticks')
    width = opts.get('width')
    if type(width) is not int or width*9//16<3:
        raise ValueError('Invalid native capture width')
    height = width*9//16
    experiment = plan.get('experiment')
    dimensions = dict(WIDTH=width,HEIGHT=height,CAPTURE_START=start,CAPTURE_EVERY=1)
    if not isinstance(experiment,dict) or any(
            type(experiment.get(k)) is not int or experiment[k]!=v for k,v in dimensions.items()):
        raise ValueError('Capture plan and experiment settings disagree')

    frames = []
    previous_tick = 0
    level = area = None
    with (folder/'frames.csv').open(encoding='utf-8-sig',newline='') as source:
        reader = csv.DictReader(source,strict=True)
        fields = reader.fieldnames or ()
        required = {'tick','level','area','key','reset','width','height'}
        if not required.issubset(fields) or len(set(fields))!=len(fields):
            raise ValueError('Missing or duplicated frames.csv columns')
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError(f'Incomplete frame record at line {reader.line_num}')
            tick = int(row['tick'])
            if tick<=previous_tick or tick>end:
                raise ValueError(f'Unexpected frame order or out-of-range tick {tick}')
            previous_tick = tick
            if tick<start:
                continue
            if tick!=start+len(frames):
                raise ValueError(f'Missing capture tick {start+len(frames)} before tick {tick}')
            current_level = int(row['level'])
            current_area = int(row['area'])
            key = int(row['key'])
            if (int(row['width']),int(row['height'])) != (width,height):
                raise ValueError(f'Tick {tick} frame resolution does not match the plan')
            if current_level<=0 or current_area<=0 or key!=tick*8:
                raise ValueError(f'Tick {tick} is not an active lockstep capture')
            if row['reset']!='0':
                raise ValueError(f'Tick {tick} resets history')
            if not frames:
                level,area = current_level,current_area
            elif (current_level,current_area)!=(level,area):
                raise ValueError(f'Tick {tick} changes level or area')
            frames.append(dict(tick=tick,key=key,image=f'gpu-{tick}.ppm'))
    if len(frames)!=end-start+1:
        raise ValueError(f'Missing capture tick {start+len(frames)}')

    for frame in frames:
        try:
            result = scan(folder/frame['image'])
        except (OSError,ValueError) as error:
            raise ValueError(f"Tick {frame['tick']} invalid capture {frame['image']}: {error}") from error
        if (result['width'],result['height'])!=(width,height):
            raise ValueError(f"Tick {frame['tick']} capture resolution does not match the plan")
        frame.update(result)
    peak = max(frames,key=lambda frame:frame['peak'])
    return dict(run=folder.name,level=level,area=area,width=width,height=height,
                first_tick=start,last_tick=end,frame_count=len(frames),frames=frames,
                peak=peak['peak'],peak_tick=peak['tick'],peak_image=peak['image'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('images', type=Path, nargs='*')
    parser.add_argument('--sequence',type=Path,help='Analyze all consecutive captures in a run directory')
    parser.add_argument('--max-peak', type=int, help='Maximum count in any one 64x64 phase')
    args = parser.parse_args(argv)
    if args.max_peak is not None and args.max_peak < 0:
        parser.error('Peak must be nonnegative')
    if bool(args.images)==bool(args.sequence):
        parser.error('Provide image paths or --sequence')
    if args.sequence is not None:
        try:
            result = scan_sequence(args.sequence)
        except (OSError,ValueError,TypeError,KeyError,csv.Error) as error:
            parser.error(str(error))
        print(json.dumps(result))
        return int(args.max_peak is not None and result['peak']>args.max_peak)
    failed = False
    for image in args.images:
        result = scan(image)
        print(json.dumps(dict(run=image.parent.name, image=image.name, **result)))
        if args.max_peak is not None and result['peak'] > args.max_peak:
            failed = True
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
