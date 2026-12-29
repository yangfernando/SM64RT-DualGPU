"""Diagnose bit and FP16 ULP differences in Sample bottom-partition captures."""
import argparse
import json
import math
from pathlib import Path
import re
import struct

from .adapters import verify_sample
from .common import load_manifest, manifest_file, positive_int
from .images import SEAM_ROWS, capture


CHANNELS = 'rgba'
WORD = struct.Struct('<H')
HALF = struct.Struct('<e')
BYTES_PER_PIXEL = 8
CHUNK_BYTES = 1 << 20
BLOCK_BYTES = 1 << 12
NONFINITE_HIGH_BYTES = re.compile(br'[\x7c-\x7f\xfc-\xff]')


def rank(bits):
    magnitude = bits & 0x7fff
    return -magnitude if bits & 0x8000 else magnitude


def number(bits):
    return HALF.unpack(WORD.pack(bits))[0]


def shown(value):
    return value if math.isfinite(value) else str(value)


def finite(bits):
    return bits & 0x7c00 != 0x7c00


def compare_half(reference, candidate, width, height, split, sample_limit=8):
    size = BYTES_PER_PIXEL*width*height
    for path in (reference,candidate):
        if path.stat().st_size!=size:
            raise ValueError(f'{path.name}: expected {size} tightly packed RGBA16F bytes')

    channels = {c:dict(bit_changes=0,numeric_changes=0,signed_zero_changes=0,
                       reference_nonfinite=0,candidate_nonfinite=0,nonfinite_changes=0,
                       max_abs_error=0.,max_ulp=0) for c in CHANNELS}
    regions = {k:dict(pixels=0,components=0) for k in ('master','worker','seam','first_row','last_row')}
    samples = []
    changed = changed_pixels = 0
    first_y = last_y = last_pixel = None
    seam_start,seam_end = max(0,split-SEAM_ROWS),min(height,split+SEAM_ROWS)
    with reference.open('rb') as ref_file, candidate.open('rb') as test_file:
        for offset in range(0,size,CHUNK_BYTES):
            requested = min(size-offset,CHUNK_BYTES)
            a,b = ref_file.read(requested),test_file.read(requested)
            if len(a)!=requested or len(b)!=requested:
                raise ValueError('RGBA16F file shortened during comparison')
            step = requested if a==b else BLOCK_BYTES
            for block in range(0,requested,step):
                aa,bb = a[block:block+step],b[block:block+step]
                start = (offset+block)//2
                if aa==bb:
                    # Check common nonfinite encodings in C without decoding
                    # every finite component of a matching block.
                    for match in NONFINITE_HIGH_BYTES.finditer(aa[1::2]):
                        channel = channels[CHANNELS[(start+match.start())%4]]
                        channel['reference_nonfinite'] += 1
                        channel['candidate_nonfinite'] += 1
                    continue
                for i,((lhs,),(rhs,)) in enumerate(zip(WORD.iter_unpack(aa),WORD.iter_unpack(bb)),start):
                    pixel,channel_id = divmod(i,4)
                    name = CHANNELS[channel_id]
                    channel = channels[name]
                    a_finite,b_finite = finite(lhs),finite(rhs)
                    channel['reference_nonfinite'] += not a_finite
                    channel['candidate_nonfinite'] += not b_finite
                    if lhs==rhs:
                        continue
                    y,x = divmod(pixel,width)
                    new_pixel = pixel!=last_pixel
                    changed += 1
                    changed_pixels += new_pixel
                    last_pixel = pixel
                    first_y = y if first_y is None else first_y
                    last_y = y
                    groups = ['master' if y<split else 'worker']
                    if seam_start<=y<seam_end:
                        groups.append('seam')
                    if y==0:
                        groups.append('first_row')
                    if y==height-1:
                        groups.append('last_row')
                    for group in groups:
                        regions[group]['pixels'] += new_pixel
                        regions[group]['components'] += 1
                    channel['bit_changes'] += 1
                    av,bv = number(lhs),number(rhs)
                    absolute = ulp = None
                    if a_finite and b_finite:
                        absolute,ulp = abs(av-bv),abs(rank(lhs)-rank(rhs))
                        if av==bv:
                            channel['signed_zero_changes'] += 1
                        else:
                            channel['numeric_changes'] += 1
                        channel['max_abs_error'] = max(channel['max_abs_error'],absolute)
                        channel['max_ulp'] = max(channel['max_ulp'],ulp)
                    else:
                        channel['nonfinite_changes'] += 1
                    if len(samples)<sample_limit:
                        samples.append(dict(x=x,y=y,channel=name,reference_bits=f'0x{lhs:04x}',
                                            candidate_bits=f'0x{rhs:04x}',reference=shown(av),candidate=shown(bv),
                                            abs_error=absolute,ulp=ulp))
        if ref_file.read(1) or test_file.read(1):
            raise ValueError('RGBA16F file grew during comparison')
    return dict(bitwise_equal=not changed,changed_components=changed,changed_pixels=changed_pixels,
                first_changed_y=first_y,last_changed_y=last_y,channels=channels,regions=regions,
                seam_rows=dict(start=seam_start,end_exclusive=seam_end),samples=samples)


def job_table(manifest):
    plan_path = manifest_file(manifest,'plan.json')
    plan = json.loads(plan_path.read_text(encoding='utf-8-sig'))
    records = plan.get('jobs')
    if not isinstance(records,list) or not records:
        raise ValueError('Sample launch plan has no jobs')
    jobs = {}
    for job in records:
        if (not isinstance(job,list) or len(job)!=3 or not isinstance(job[0],str) or
                job[0] in jobs or not isinstance(job[1],str) or not isinstance(job[2],dict)):
            raise ValueError('Invalid or repeated Sample launch job')
        jobs[job[0]] = job[1],job[2]
    return jobs


def check_job(path, frame, jobs, cfg, modes):
    prefix,separator,number = path.stem.rpartition('-')
    if path.suffix!='.rgba16f' or not separator or number!=str(frame) or prefix not in jobs:
        raise ValueError(f'Frame {frame} capture {path.name} does not match a Sample launch job')
    name, job = jobs[prefix]
    if (job.get('MODE') not in modes or job.get('WIDTH')!=cfg['width'] or job.get('HEIGHT')!=cfg['height']):
        raise ValueError(f'Frame {frame} capture {path.name} has an unexpected mode or dimensions')
    return name


def report(manifest):
    cfg = load_manifest(manifest)
    if cfg.get('scene')!='RT64 Sample' or cfg.get('format')!='rgba16f':
        raise ValueError('Expected an RT64 Sample RGBA16F image manifest')
    verify_sample(manifest,cfg)
    width,height = (positive_int(cfg.get(key),key) for key in ('width','height'))
    jobs = job_table(manifest)
    entries = cfg.get('frames')
    if not isinstance(entries,list) or not entries:
        raise ValueError('No paired captures in the manifest')
    pairs = []
    seen = set()
    for entry in entries:
        frame,input_id,reference = capture(manifest,cfg,entry['reference'])
        other,test_id,candidate = capture(manifest,cfg,entry['candidate'])
        if (frame,input_id)!=(other,test_id) or (pairs and frame<=pairs[-1][0]):
            raise ValueError(f'Frame {frame} has unmatched or unordered capture metadata')
        if reference==candidate or reference in seen or candidate in seen:
            raise ValueError(f'Frame {frame} reuses a capture file')
        seen.update((reference,candidate))
        split = positive_int(entry.get('split_y'),'split_y')
        if split>=height:
            raise ValueError(f'Frame {frame} has a split outside the image')
        check_job(reference,frame,jobs,cfg,('single',))
        mode = check_job(candidate,frame,jobs,cfg,('adaptive','bottom'))
        if mode!=cfg.get('comparison'):
            raise ValueError(f'Frame {frame} comparison differs from launch job {mode}')
        pairs.append((frame,input_id,split,reference,candidate))
    frames = [dict(frame=frame,input_id=input_id,split_y=split,reference=reference.name,candidate=candidate.name,
                   **compare_half(reference,candidate,width,height,split))
              for frame,input_id,split,reference,candidate in pairs]
    return dict(run=manifest.parent.name,comparison=cfg['comparison'],width=width,height=height,
                bitwise_equal=all(frame['bitwise_equal'] for frame in frames),frames=frames)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest',type=Path)
    args = parser.parse_args(argv)
    try:
        result = report(args.manifest)
    except (OSError,ValueError,TypeError,KeyError) as error:
        parser.error(str(error))
    print(json.dumps(result,indent=2,allow_nan=False))


if __name__ == '__main__':
    main()
