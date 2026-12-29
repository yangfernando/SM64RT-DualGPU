"""Read local host logs, including a failed draw without a complete GPU trace."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re


FAILURES = (
    ('texture', re.compile(r'could not load texture:|NULL texture:|stb_image was unable to load',re.I)),
    ('draw', re.compile(r'\bDraw failed\b',re.I)),
    ('device', re.compile(r'\bDXGI_ERROR_(?:DEVICE_(?:REMOVED|RESET|HUNG)|DRIVER_INTERNAL_ERROR)\b'
                          r'|\bdevice (?:removed|lost|hung|reset)\b|\bdevice status (?!00000000\b)[\da-f]{8}\b',re.I)),
    ('dred', re.compile(r'\bDRED (?:list\b|fault address\b)',re.I)),
    ('timeout', re.compile(r'\b(?:timed out|timeout|wait failed)\b',re.I)),
    ('exception', re.compile(r'\b(?:unhandled exception|access violation|fatal error|out of memory|'
                             r'E_OUTOFMEMORY|assertion failed|std::bad_alloc)\b',re.I)),
    ('api', re.compile(r'\b(?:D3D12|DXGI)\s*(?::\s*)?(?:error|corruption)\b',re.I)),
)
UNKNOWN = re.compile(r'unknown texture format: \x60[^\x60]+\x60, skipping',re.I)
REVIEW = re.compile(r'\b(?:failed|error|warning|exception|skipping)\b',re.I)


def scan(folder):
    """Count matching lines per class. Retain locations, not machine-specific log text."""
    exit_path = folder/'exit.txt'
    raw = exit_path.read_text(encoding='utf-8-sig',errors='replace').strip() if exit_path.is_file() else ''
    code = int(raw) if re.fullmatch(r'-?[0-9]{1,10}',raw) else None
    counts = Counter()
    skipped = Counter()
    first = {}
    review = []
    missing = [] if code is not None else ['exit.txt']
    for name in ('out.log','err.log'):
        path = folder/name
        if not path.is_file():
            missing.append(name)
            continue
        with path.open(encoding='utf-8',errors='replace') as source:
            for n,line in enumerate(source,1):
                line = line.strip()
                if UNKNOWN.fullmatch(line):
                    skipped[line] += 1
                    continue
                found = False
                for kind,pattern in FAILURES:
                    if pattern.search(line):
                        counts[kind] += 1
                        first.setdefault(kind,dict(file=name,line=n))
                        found = True
                if not found and REVIEW.search(line):
                    review.append(dict(file=name,line=n))
    return dict(exit_code=code,missing=missing,failures=dict(counts),first=first,
                texture_skips=sum(skipped.values()),unique_texture_skips=len(skipped),
                review_lines=len(review),first_review=review[:5],
                ok=code==0 and not missing and not counts and not review)


def enabled(opts,experiment):
    flag = opts.get('audit_health',False)
    value = experiment.get('AUDIT_HEALTH')
    if type(flag) is not bool or (flag and (type(value) is not int or value!=1)) or (
            not flag and 'AUDIT_HEALTH' in experiment):
        raise ValueError('Inconsistent health settings')
    if flag and (not opts.get('test') or opts.get('natural') or opts.get('capture') or
                 not opts.get('realtime') or opts.get('fixed_work') or opts.get('target')):
        raise ValueError('Health recording requires an uncapped scripted real-time test')
    return flag


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folders',type=Path,nargs='+')
    files = parser.parse_args().folders
    reports = [dict(run=f.name,**scan(f)) for f in files]
    print(json.dumps(reports,indent=2))
    raise SystemExit(0 if all(r['ok'] for r in reports) else 1)
