"""Classify device evidence from each run's own saved metadata."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]
FIELDS = ('run','kind','status','master_luid','worker_luid','master_pci','worker_pci',
          'dual_jobs','single_jobs','bidirectional','ordered_luid_pairs','evidence','detail')


class Conflict(ValueError):
    pass


def luid(value):
    if (not isinstance(value,str) or not re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{8}',value)
            or not int(value.replace('-',''),16)):
        raise ValueError(f'Invalid adapter LUID {value!r}')
    return value.upper()


def pci(value):
    if not isinstance(value,str):
        raise ValueError(f'Invalid render PCI address {value!r}')
    pattern = r'(?:([0-9a-f]{4}|[0-9a-f]{8}):)?([0-9a-f]{2}:[0-9a-f]{2}\.[0-7])'
    match = re.fullmatch(pattern,value.lower())
    if not match or int(match[2][3:5],16)>0x1f:
        raise ValueError(f'Invalid render PCI address {value!r}')
    domain, address = match.groups()
    return f'{int(domain,16):04x}:{address}' if domain and int(domain,16) else address


def render_pci(value):
    """The host accepts only the BB:DD.F spelling emitted by the two Windows inventories."""
    if not isinstance(value,str) or len(value)!=7:
        raise ValueError('Expected render PCI address BB:DD.F')
    return pci(value).upper()


def check_requested_worker(plan):
    opts,experiment = plan['options'],plan['experiment']
    probe = plan.get('worker_probe')
    if 'worker_pci' not in opts:
        if isinstance(probe,dict) and ('master_pci' in probe or 'worker_pci' in probe):
            raise Conflict('Explicit worker probe without its PCI selection')
        return
    requested = render_pci(opts['worker_pci'])
    reverse = opts.get('reverse_pair',False)
    if (type(reverse) is not bool or opts.get('single') is not False or
            opts.get('require_dual') is not True or opts.get('probe_worker') is not True or
            plan.get('fallback') is not False or not isinstance(probe,dict) or probe.get('ok') is not True):
        raise Conflict('An explicit worker requires strict dual GPU preflight')
    if reverse and (not opts.get('test') or opts.get('natural') or not opts.get('capture')):
        raise Conflict('Reversing the selected worker requires a scripted capture')
    buses = plan.get('adapter_pci')
    if not isinstance(buses,dict):
        raise Conflict('Missing physical identities for explicit worker')
    for role in ('master','worker'):
        if (luid(experiment.get(role.upper()))!=luid(probe.get(role)) or
                render_pci(buses.get(role))!=render_pci(probe.get(role+'_pci'))):
            raise Conflict(f'Explicit worker preflight disagrees with {role} identity')
    if (luid(probe['master'])==luid(probe['worker']) or
            render_pci(buses['master'])==render_pci(buses['worker']) or
            render_pci(buses['master' if reverse else 'worker'])!=requested):
        raise Conflict('Explicit worker does not match the selected physical GPU pair')


def local_file(folder, name):
    path = folder/name
    if path.is_symlink() or path.resolve().parent!=folder.resolve():
        raise ValueError(f'Metadata path escapes the run directory: {name}')
    return path if path.is_file() else None


def load_json(folder, name):
    path = local_file(folder,name)
    if path is None:
        return {}
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value,dict):
        raise ValueError(f'{name} must contain a JSON object')
    return value


def manifest_devices(manifest):
    if manifest.get('scene')!='RT64 Sample' or 'adapters' not in manifest:
        return None
    master = luid(manifest['display'])
    adapters = manifest['adapters']
    if not isinstance(adapters,dict) or not isinstance(manifest.get('modes'),dict):
        raise ValueError('Invalid Sample manifest adapters or modes')
    ids = {luid(key) for key in adapters}
    if master not in ids or len(ids) not in (1,2):
        raise ValueError('Sample manifest cannot establish a device pair')
    worker = next(iter(ids-{master}),None)
    dual = bool(manifest['modes'])
    if dual and worker is None:
        raise ValueError('Sample manifest has dual modes without another adapter')
    return master,worker,dual


def record_devices(plan, manifest, result):
    recorded = manifest_devices(manifest)
    if 'experiment' in plan:
        if 'jobs' in plan:
            raise Conflict('Plan describes both host and Sample jobs')
        experiment = plan['experiment']
        opts = plan.get('options',{})
        if not isinstance(experiment,dict) or not isinstance(opts,dict):
            raise ValueError('Invalid host experiment or options')
        result['kind'] = 'host'
        mode = experiment['MODE']
        if not isinstance(mode,str) or not mode:
            raise ValueError('Missing host adapter mode')
        master = luid(experiment['MASTER'])
        worker = luid(experiment['WORKER']) if experiment.get('WORKER') else None
        dual = mode!='single'
        result.update(master_luid=master,worker_luid=worker)
        if (dual!=bool(worker) or ('single' in opts and opts['single'] is not (not dual))):
            raise Conflict('Host mode and recorded adapter roles disagree')
        if 'options' in plan:
            check_requested_worker(plan)
        result.update(dual_jobs=int(dual),single_jobs=int(not dual))
    elif 'arguments' in plan or 'jobs' in plan:
        result['kind'] = 'sample'
        args, jobs = plan['arguments'],plan['jobs']
        if not isinstance(args,dict) or not isinstance(jobs,list) or not jobs:
            raise ValueError('Invalid Sample arguments or jobs')
        master = luid(args['master'])
        worker = luid(args['worker']) if args.get('worker') else None
        result.update(master_luid=master,worker_luid=worker)
        for job in jobs:
            if not isinstance(job,list) or len(job)!=3 or not isinstance(job[2],dict):
                raise ValueError('Invalid Sample job')
            cfg = job[2]
            identity = luid(cfg['MASTER'])
            if cfg['MODE']=='single':
                result['single_jobs'] += 1
                if identity not in (master,worker) or cfg.get('WORKER'):
                    raise Conflict('Sample single-device job disagrees with arguments')
            else:
                result['dual_jobs'] += 1
                if identity!=master or luid(cfg['WORKER'])!=worker:
                    raise Conflict('Sample dual-device job disagrees with arguments')
        dual = bool(result['dual_jobs'])
        if recorded is not None and recorded!=(master,worker,dual):
            raise Conflict('Sample manifest and job identities disagree')
    elif not plan and recorded is not None:
        result['kind'] = 'sample_manifest'
        master,worker,dual = recorded
        result.update(master_luid=master,worker_luid=worker)
        result['dual_jobs'] = sum(len(v) for v in manifest['modes'].values()) if dual else 0
        result['single_jobs'] = sum(len(v) for v in manifest['adapters'].values())
    else:
        return None
    return dual


def csv_addresses(folder, name, wanted):
    path = local_file(folder,name)
    if path is None:
        return
    with path.open(encoding='utf-8-sig',newline='') as stream:
        records = csv.DictReader(stream,strict=True)
        header = records.fieldnames or ()
        column = next((k for k in ('render_pci','pci') if k in header),None)
        if 'luid' not in header or len(set(header))!=len(header):
            raise ValueError(f'Invalid device inventory header in {name}')
        seen = set()
        for record in records:
            if None in record or any(v is None for v in record.values()):
                raise ValueError(f'Incomplete device inventory in {name}')
            identity = luid(record['luid'])
            if identity in seen:
                raise ValueError(f'Duplicate adapter LUID {identity} in {name}')
            seen.add(identity)
            if column and identity in wanted and record[column]:
                yield identity,pci(record[column]),name


def addresses(folder, plan, manifest, result):
    wanted = {result[key] for key in ('master_luid','worker_luid') if result[key]}
    observed = {}
    sources = set()

    def add(identity, value, source):
        if identity in observed and observed[identity]!=value:
            raise Conflict(f'Conflicting PCI evidence for {identity} in {source}')
        observed[identity] = value
        sources.add(source)

    for data,filename in ((plan,'plan.json'),(manifest,'manifest.json')):
        if 'adapter_pci' not in data:
            continue
        evidence = data['adapter_pci']
        if not isinstance(evidence,dict):
            raise ValueError(f'Invalid adapter_pci in {filename}')
        for role in ('master','worker'):
            if evidence.get(role) is None:
                continue
            identity = result[f'{role}_luid']
            if not identity:
                raise Conflict(f'{filename} records PCI evidence for an unselected {role}')
            add(identity,pci(evidence[role]),filename)
    for name in ('adapters.csv','selection.csv'):
        for identity,value,source in csv_addresses(folder,name,wanted):
            add(identity,value,source)
    result['evidence'] = ','.join(sorted(sources))
    for role in ('master','worker'):
        result[f'{role}_pci'] = observed.get(result[f'{role}_luid'],'')


def pair_status(master, worker, master_pci, worker_pci):
    if master==worker or (master_pci and master_pci==worker_pci):
        return 'same_physical_gpu'
    if not master_pci or not worker_pci:
        return 'missing_pci_evidence'
    return 'distinct_pci'


def register_observations(observations, result):
    pairs = {}
    addresses = {}
    sources = set()
    for master,worker,master_pci,worker_pci,source in observations:
        pairs[master,worker] = None
        for identity,address in ((master,master_pci),(worker,worker_pci)):
            if not address:
                continue
            previous = addresses.setdefault(identity,address)
            if previous!=address:
                raise Conflict(f'Conflicting PCI evidence for {identity} in {source}')
        sources.add(source)
    if not pairs:
        raise ValueError('No device pairs in run evidence')
    master,worker = next(iter(pairs))
    result.update(master_luid=master,worker_luid=worker,
                  master_pci=addresses.get(master,''),worker_pci=addresses.get(worker,''))
    directions = []
    for master,worker in pairs:
        physical = addresses.get(master,''),addresses.get(worker,'')
        directions.append(dict(master_luid=master,worker_luid=worker,
                               master_pci=physical[0],worker_pci=physical[1],
                               status=pair_status(master,worker,*physical)))
    result['evidence'] = ','.join(sorted(sources))
    result['bidirectional'] = any(a!=b and (b,a) in pairs for a,b in pairs)
    result['ordered_luid_pairs'] = json.dumps(directions,separators=(',',':'))
    statuses = {d['status'] for d in directions}
    result['status'] = statuses.pop() if len(statuses)==1 else 'mixed_pci_evidence'
    if result['status']=='missing_pci_evidence':
        result['detail'] = 'No complete PCI evidence saved in this run'


def renderer_observations(report):
    jobs = report.get('runs')
    recognized = 'program_sha256' in report or (isinstance(jobs,list) and any(
        isinstance(job,dict) and {'master','worker'}&job.keys() for job in jobs))
    if not recognized:
        return None
    if not isinstance(jobs,list) or not jobs:
        raise ValueError('Invalid independent renderer jobs in report.json')
    rows = []
    for job in jobs:
        if not isinstance(job,dict):
            raise ValueError('Invalid independent renderer job in report.json')
        master,worker = job['master'],job['worker']
        if not isinstance(master,dict) or not isinstance(worker,dict):
            raise ValueError('Invalid independent renderer device in report.json')
        rows.append((luid(master['luid']),luid(worker['luid']),pci(master['pci']),pci(worker['pci']),'report.json'))
    return rows


def transfer_observations(folder):
    if local_file(folder,'verify.csv') is None:
        return None
    names = sorted(p.name for p in folder.iterdir()
                   if re.fullmatch(r'verify\.csv|debug\.csv|perf[0-9]+\.csv',p.name))
    observations = set()
    jobs = 0
    for name in names:
        path = local_file(folder,name)
        if path is None or path.stat().st_size==0:
            continue
        with path.open(encoding='utf-8-sig',newline='') as stream:
            records = csv.DictReader(stream,strict=True)
            header = records.fieldnames or ()
            roles = {'master_luid','worker_luid'}
            physical = {'master_pci','worker_pci'}
            if (len(set(header))!=len(header) or not roles.issubset(header) or
                    (physical.intersection(header) and not physical.issubset(header))):
                raise ValueError(f'Invalid transfer evidence header in {name}')
            count = 0
            identities = set()
            coordinates = ('case','mode','load','frame','slot')
            for record in records:
                if None in record or any(value is None for value in record.values()):
                    raise ValueError(f'Incomplete transfer evidence in {name}')
                master,worker = luid(record['master_luid']),luid(record['worker_luid'])
                if set(coordinates).issubset(header):
                    identity = (master,worker,*(record[key] for key in coordinates))
                    if identity in identities:
                        raise ValueError(f'Duplicate transfer measurement in {name}')
                    identities.add(identity)
                observations.add((master,worker,
                                  pci(record['master_pci']) if record.get('master_pci') else '',
                                  pci(record['worker_pci']) if record.get('worker_pci') else '',name))
                count += 1
            jobs += int(count>0)
    return jobs,sorted(observations)


def classify(folder):
    result = dict.fromkeys(FIELDS,'')
    result.update(run=folder.name,kind='other',dual_jobs=0,single_jobs=0,bidirectional=False)
    try:
        plan = load_json(folder,'plan.json')
        manifest = load_json(folder,'manifest.json')
        dual = record_devices(plan,manifest,result)
        if dual is None:
            renderer = renderer_observations(load_json(folder,'report.json'))
            if renderer is not None:
                result.update(kind='independent_renderer',dual_jobs=len(renderer))
                register_observations(renderer,result)
                return result
            transfer = transfer_observations(folder) if not plan else None
            if transfer is not None:
                jobs,rows = transfer
                result.update(kind='transfer',dual_jobs=jobs)
                register_observations(rows,result)
                return result
            result.update(status='unverified_kind',detail='No recognized run device selection')
            return result
        addresses(folder,plan,manifest,result)
        master,worker = result['master_pci'],result['worker_pci']
        if not dual:
            result['status'] = 'single_gpu_only'
        else:
            result['status'] = pair_status(result['master_luid'],result['worker_luid'],master,worker)
            if result['status']=='missing_pci_evidence':
                result['detail'] = 'No complete PCI evidence saved in this run'
    except Conflict as error:
        result.update(status='conflict',detail=str(error))
    except (OSError,ValueError,TypeError,KeyError,csv.Error) as error:
        result.update(status='invalid_metadata',detail=str(error))
    return result


def index_runs(runs):
    rows = [classify(path) for path in sorted(runs.iterdir())
            if path.is_dir() and not path.is_symlink() and path.resolve().parent==runs.resolve()]
    pairs = Counter()
    dual_pairs = Counter()
    paired_directories = 0
    for row in rows:
        directions = json.loads(row['ordered_luid_pairs']) if row['ordered_luid_pairs'] else [row]
        found = {(d['master_luid'],d['worker_luid']) for d in directions if d['master_luid'] and d['worker_luid']}
        paired_directories += int(bool(found))
        for pair in found:
            pairs[pair] += 1
            dual_pairs[pair] += int(row['dual_jobs']>0)
    detail = [dict(master_luid=master,worker_luid=worker,runs=count,dual_runs=dual_pairs[(master,worker)])
              for (master,worker),count in sorted(pairs.items())]
    return rows,dict(total_runs=len(rows),by_status=dict(Counter(r['status'] for r in rows)),
                     by_kind=dict(Counter(r['kind'] for r in rows)),historical_luid_pairs=detail,
                     runs_with_nonempty_luid_pair=paired_directories,
                     distinct_ordered_luid_pairs=len(pairs),
                     bidirectional_runs=sum(row['bidirectional'] for row in rows),
                     scope='run-local metadata only; classifications describe device evidence, not execution')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,help='New directory name under build')
    options = parser.parse_args(argv)
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*',options.output):
        parser.error('Output must be a new directory name directly under build')
    rows,summary = index_runs(ROOT/'runs')
    build = ROOT/'build'
    build.mkdir(exist_ok=True)
    output = build/options.output
    output.mkdir()
    with (output/'runs.csv').open('x',encoding='utf-8',newline='') as target:
        writer = csv.DictWriter(target,fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    with (output/'summary.json').open('x',encoding='utf-8') as target:
        json.dump(summary,target,indent=2)
        target.write('\n')
    print(output)


if __name__ == '__main__':
    main()
