"""Verify render PCI addresses from the inventory attached to a run."""
import csv
import io
import json
import re

from .common import manifest_file


def address(value):
    if not isinstance(value,str) or not re.fullmatch(r'[0-9a-fA-F]{2}:[01][0-9a-fA-F]\.[0-7]',value):
        raise ValueError(f'Invalid render PCI address: {value!r}')
    return value.upper()


def pair(master,worker):
    m,w = address(master),address(worker)
    if m == w:
        raise ValueError(f'Distinct physical GPUs required: both render on {m}')
    return dict(master=m,worker=w)


def inventory(text):
    rows = csv.DictReader(io.StringIO(text.lstrip('\ufeff')),strict=True)
    fields = rows.fieldnames or []
    if (len(set(fields)) != len(fields) or
            not {'luid','name','render_pci','device8_fl12_1','dxr_tier'}.issubset(fields)):
        raise ValueError('Missing or duplicate inventory columns. Rebuild dxr_inventory.exe.')
    result = {}
    for row in rows:
        if None in row or None in row.values():
            raise ValueError('Incomplete DXR inventory')
        luid = row['luid'].upper()
        if not re.fullmatch('[0-9A-F]{8}-[0-9A-F]{8}',luid) or luid in result:
            raise ValueError(f'Invalid or repeated inventory LUID: {luid}')
        result[luid] = row
    return result


def resolve(text,master,worker):
    devices = inventory(text)
    selected = []
    for luid in (master,worker):
        row = devices.get(luid.upper())
        if not row or row['device8_fl12_1']!='yes' or row['dxr_tier'] not in ('1.0','1.1','1.2'):
            raise ValueError(f'Missing or incompatible DXR adapter: {luid}')
        selected.append(row['render_pci'])
    return pair(*selected)


def verify_sample(manifest,cfg):
    """Compare a Sample performance or image manifest against its own launch evidence."""
    if 'adapter_pci' not in cfg and cfg.get('scene')!='RT64 Sample':
        return
    path = manifest_file(manifest,'plan.json')
    if not path.is_file() and 'adapter_pci' not in cfg:
        if cfg.get('bounces') is not None:
            raise ValueError('Missing Sample path GI launch plan')
        return
    plan = json.loads(path.read_text(encoding='utf-8-sig'))
    args = plan.get('arguments',{})
    depth = args.get('bounces')
    if depth is not None or cfg.get('bounces') is not None:
        jobs = plan.get('jobs')
        if (type(depth) is not int or not 1<=depth<=8 or type(cfg.get('bounces')) is not int
                or cfg['bounces']!=depth or cfg.get('split_pass')!='gi' or args.get('split_pass')!='gi'
                or not isinstance(cfg.get('settings'),str) or not cfg['settings'].endswith(f'-path-b{depth}')
                or not isinstance(jobs,list) or not jobs or any(
                    not isinstance(job,list) or len(job)!=3 or not isinstance(job[2],dict)
                    or type(job[2].get('BOUNCES')) is not int or job[2]['BOUNCES']!=depth
                    or job[2].get('SPLIT_PASS')!='gi' for job in jobs)):
            raise ValueError('Sample path GI depth differs between manifest and launch plan')
    if 'adapter_pci' not in cfg and 'adapter_pci' not in plan:
        return
    master,worker = args.get('master'),args.get('worker')
    if not isinstance(master,str) or not isinstance(worker,str):
        raise ValueError(f'{manifest}: missing adapter LUIDs')
    snapshot = manifest_file(manifest,'adapters.csv').read_text(encoding='utf-8-sig')
    recorded = resolve(snapshot,master,worker)
    if recorded != cfg.get('adapter_pci') or recorded != plan.get('adapter_pci'):
        raise ValueError(f'{manifest}: PCI mapping differs from the recorded device inventory')
    if 'adapters' in cfg and (cfg.get('display')!=master or set(cfg['adapters'])!={master,worker}):
        raise ValueError(f'{manifest}: benchmark adapter roles differ from the launch plan')
