"""Compare existing fixed-work host runs without modifying the inputs."""
import argparse
import json
from pathlib import Path

if __package__:
    from . import benchmark
else:
    import benchmark


def load_fixed_run(folder, single):
    plan = json.loads((folder/'plan.json').read_text())
    opts = plan['options']
    if (opts.get('fixed_work') is not True or opts.get('realtime') or opts.get('capture') or
            opts.get('snapshot_gap') is not None or plan.get('fallback')):
        raise ValueError(f'Expected an uninterrupted fixed-work run: {folder}')
    signature, run, _, report = benchmark.load_run(folder,single,write_report=False,include_report=True)
    if not signature.fixed:
        raise ValueError(f'Expected a fixed-work benchmark: {folder}')
    return signature,run,report,plan


def summarize_run(folder, run, report, plan, reference):
    config = run['partition']
    mode = config['MODE']
    partition = mode
    if mode=='stripe':
        partition = f"stripe{config['STRIPE']}"
    elif mode=='bottom':
        partition = f"bottom{config['SPLIT']}"
    opts = plan['options']
    if opts.get('copy_segments') is not None or opts.get('full_primary'):
        primary = 'full' if opts.get('full_primary') else 'local'
        partition += f"-{primary}-{opts.get('copy_segments') or 1}"
    elif opts.get('no_stream'):
        partition += '-no-stream'
    if opts.get('fast_rebalance'):
        partition += '-fast-rebalance'
    if opts.get('direct_copy'):
        partition += '-direct'
    if opts.get('packed_gi'):
        partition += '-r11g11b10'
    if opts.get('round_gi'):
        partition += '-rne'
    height = plan['experiment']['HEIGHT']
    lo, hi = report['split_range']
    master_rows = [height,height] if mode=='sample' else [lo,hi]
    return dict(name=folder.name,path=str(folder),strategy=partition,partition=config,
                active=run['active'],levels=run['levels'],mean_draw_ms=run['draw_ms'],
                entries=report.get('entries'),after_entry=report.get('after_entry'),
                pipeline=report.get('pipeline'),
                excluded_upload_frames=run['excluded'],
                gi_rows=dict(master=master_rows,worker=[height-hi,height-lo]),
                ready_gap=report.get('balance',{}).get('ready_gap'),
                rate_events=report.get('balance',{}).get('rate_events'),
                transport=report.get('transport'),
                mean_gpu_ms=run['gpu_ms'],adapter_pci=plan.get('adapter_pci'),
                **benchmark.ratio(reference,run))


def transport_pairs(rows):
    """Compare only runs with measured transport and a single changed control."""
    pairs = []
    for before in rows:
        a = before['partition']
        if not before.get('transport') or a['MODE'] not in ('bottom','adaptive','stripe'):
            continue
        for after in rows:
            b = after['partition']
            if not after.get('transport') or any(a.get(k)!=b.get(k) for k in ('MODE','SPLIT','STRIPE','probe_worker','FAST_REBALANCE')):
                continue
            changed = [(key,a.get(key) or default,b.get(key) or default)
                       for key,default in [('LOCAL_PRIMARY',0),('SEGMENTS',1),('STREAM',0),('DIRECT_COPY',0),
                                           ('PACKED',0),('ROUND_GI',0)]
                       if (a.get(key) or default)!=(b.get(key) or default)]
            if len(changed)!=1 or changed[0][1]>=changed[0][2]:
                continue
            key,start,end = changed[0]
            old,new = before['active'],after['active']
            pairs.append(dict(control=key,start=start,end=end,before=before['name'],after=after['name'],
                              fps_ratio=new['fps']/old['fps'],p99_delta_ms=new['p99_ms']-old['p99_ms'],
                              worker_primary_delta_ms=after['transport']['mean_worker_primary_ms']-
                                                      before['transport']['mean_worker_primary_ms']))
    return pairs


def summarize(reference, candidates):
    if not candidates:
        raise ValueError('Provide at least one dual GPU run')
    used = {reference.resolve()}
    baseline, ref, report, plan = load_fixed_run(reference,True)
    rows = [summarize_run(reference,ref,report,plan,ref)]
    scene = plan['options'].get('scene')
    primary_pci = (plan.get('adapter_pci') or {}).get('master')
    worker = None
    worker_pci = None
    for folder in candidates:
        path = folder.resolve()
        if path in used:
            raise ValueError(f'Repeated run: {folder}')
        used.add(path)
        signature, run, report, plan = load_fixed_run(folder,False)
        if signature!=baseline or plan['options'].get('scene')!=scene:
            raise ValueError(f'Settings, binaries, scene or game update mismatch: {folder}')

        # Older plans only saved their LUIDs. Keep that identity check and
        # compare recorded physical addresses whenever both are available.
        current_worker = run['partition']['WORKER'].casefold()
        pci = plan.get('adapter_pci') or {}
        current_main_pci = pci.get('master')
        current_worker_pci = pci.get('worker')
        if ((worker is not None and current_worker!=worker) or
            (primary_pci and current_main_pci and primary_pci.casefold()!=current_main_pci.casefold()) or
            (worker_pci and current_worker_pci and worker_pci.casefold()!=current_worker_pci.casefold())):
            raise ValueError(f'Physical adapter or worker LUID mismatch: {folder}')
        worker = current_worker
        primary_pci = primary_pci or current_main_pci
        worker_pci = worker_pci or current_worker_pci
        rows.append(summarize_run(folder,run,report,plan,ref))

    return dict(mode='fixed_work',reference=str(reference),scene=scene,updates=len(baseline.track),
                revision=baseline.revision,binaries=baseline.binaries,settings=baseline.settings,
                bounces=baseline.depth,runs=rows,transport_pairs=transport_pairs(rows))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference',type=Path,required=True,help='Single GPU fixed-work run directory')
    parser.add_argument('dual',type=Path,nargs='+',help='Dual GPU fixed-work run directories')
    options = parser.parse_args(argv)
    try:
        print(json.dumps(summarize(options.reference,options.dual),indent=2,allow_nan=False))
    except (OSError,ValueError,KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
