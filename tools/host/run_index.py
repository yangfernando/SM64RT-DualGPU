"""Create a local inventory of run IDs without copying saves, binaries or game data."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re

if __package__:
    from . import diagnostics
else:
    import diagnostics

ROOT = Path(__file__).resolve().parents[2]


def summary(folder):
    config = folder/'plan.json'
    data = {}
    fingerprint = ''
    invalid = False
    if config.is_file():
        contents = config.read_bytes()
        fingerprint = hashlib.sha256(contents).hexdigest()
        try:
            data = json.loads(contents.decode('utf-8-sig'))
            if not isinstance(data,dict):
                data = {}
                invalid = True
        except (UnicodeError,ValueError):
            invalid = True
    args = data.get('options',data.get('arguments',{}))
    if not isinstance(args,dict):
        invalid = True
        args = {}
    kind = ('host' if 'options' in data else 'sample' if 'jobs' in data else
            'other' if data else 'unclassified')
    mode = ('capture' if args.get('capture') or args.get('capture_every') else
            'fixed_work' if args.get('fixed_work') else 'realtime' if args.get('realtime') else '')
    logs = diagnostics.scan(folder)
    status = folder/'status.txt'
    stopped = (folder/'STOP').exists() or (
        status.is_file() and status.read_text(encoding='utf-8-sig',errors='replace').strip()=='stopped')
    code = logs['exit_code']
    # Exit and evidence availability do not constitute a quality verdict.
    if stopped:
        state = 'stop_recorded'
    elif code not in (0,None):
        state = 'nonzero_exit'
    elif invalid or logs['failures'] or logs['review_lines']:
        state = 'review'
    elif code is None:
        state = 'unknown_exit' if (folder/'exit.txt').exists() else 'no_exit_file'
    else:
        state = 'exit_zero'
    return dict(run=folder.name,kind=kind,state=state,exit_code=code,mode=mode,
                width=args.get('width'),gi=args.get('gi'),bounces=args.get('bounces'),
                ticks=args.get('ticks'),plan_sha256=fingerprint,
                report=int((folder/'report.json').is_file()),quality=int((folder/'quality.json').is_file()),
                health=int((folder/'gpu.health.csv').is_file()),
                trace=int((folder/'gpu.live.csv').is_file()),texture_skips=logs['texture_skips'],
                review_lines=logs['review_lines'],failure_types=','.join(sorted(logs['failures'])),
                missing=','.join(logs['missing']))


def inventory(root,name):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*',name):
        raise ValueError('Expected a new local directory name')
    runs = root/'runs'
    output = root/'build'/name
    if output.exists():
        raise FileExistsError(output)
    rows = []
    for path in sorted(runs.iterdir()):
        if path.is_dir() and path.resolve().parent==runs.resolve() and not path.is_symlink():
            rows.append(summary(path))
    if not rows:
        raise ValueError('No local runs')
    output.mkdir()
    with (output/'runs.csv').open('x',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    totals = dict(total=len(rows),kinds=dict(Counter(r['kind'] for r in rows)),
                  states=dict(Counter(r['state'] for r in rows)),
                  plans=sum(bool(r['plan_sha256']) for r in rows),
                  reports=sum(r['report'] for r in rows),quality=sum(r['quality'] for r in rows),
                  review=[r['run'] for r in rows if r['state'] in ('nonzero_exit','review','unknown_exit')])
    (output/'summary.json').write_text(json.dumps(totals,indent=2),encoding='utf-8')
    return totals


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True)
    print(json.dumps(inventory(ROOT,parser.parse_args().output),indent=2))
