"""Run an isolated scripted game with a simulated worker startup-probe failure."""
import argparse
import json
from unittest.mock import patch

if __package__:
    from . import check_live, live
else:
    import check_live
    import live


FAILURE = 'Simulated transfer preflight failure from check_fallback.py'
FIRST_CAPTURE = 233


def verify_plan(plan, name, width, ticks, master, worker):
    opts = plan['options']
    if (plan['fallback'] is not True or opts['test'] != name or opts['single'] is not True
            or opts['probe_worker'] is not True or opts['require_dual'] or opts['natural']):
        raise ValueError('Expected an isolated single-GPU launch after a worker preflight failure')
    expected = dict(width=width, ticks=ticks, target=30, gi=4, bounces=4,
                    capture=1, capture_start=FIRST_CAPTURE)
    if any(opts.get(k) != v for k,v in expected.items()):
        raise ValueError('Unexpected fallback capture settings')
    if (master == worker or plan['experiment'].get('MASTER') != master
            or plan['experiment'].get('MODE') != 'single' or 'WORKER' in plan['experiment']
            or plan['adapter_pci'].get('worker') is not None
            or plan['worker_probe'] != dict(ok=False, master=master, worker=worker, reason=FAILURE)):
        raise ValueError('Recorded devices or failure differ from the injected worker probe')
    if 'host_route.exe' not in plan['binaries']:
        raise ValueError('Scripted test host missing from the run manifest')


def run(name, width, ticks):
    select = live.adapters
    def select_for_test(single, allow_fallback, probe_width):
        if single or allow_fallback or probe_width != width:
            raise RuntimeError('Expected the scripted dual-GPU preflight path')
        # Use the normal free-play fallback policy only inside this invocation.
        selected = select(single, allow_fallback=True, probe_width=probe_width)
        if selected[1] is not None or not selected[2] or selected[2].get('reason') != FAILURE:
            raise RuntimeError('Test requires two eligible devices and the injected probe failure')
        return selected

    argv = ['--test', name, '--width', str(width), '--ticks', str(ticks), '--probe-worker',
            '--gi', '4', '--bounces', '4', '--capture', '1', '--capture-start', str(FIRST_CAPTURE)]
    print('Injecting one simulated startup preflight failure in this test process.', flush=True)
    with patch.object(live, 'probe_transfer', side_effect=[RuntimeError(FAILURE)]) as probe, \
            patch.object(live, 'adapters', side_effect=select_for_test):
        live.main(argv)
    probe.assert_called_once()
    _, master, worker, tested_width = probe.call_args.args
    if tested_width != width:
        raise ValueError('Worker probe received a different resolution')
    folder = live.ROOT/'runs'/name
    plan = json.loads((folder/'plan.json').read_text())
    verify_plan(plan, name, width, ticks, master, worker)
    _, rows, passes, report = check_live.inspect(folder, allow_test_fallback=True, include_report=True)
    if not passes or not rows or int(rows[-1]['tick']) != ticks:
        raise ValueError('Fallback game did not finish its scripted render sequence')
    captures = list(range(FIRST_CAPTURE,ticks+1))
    active = {int(p['key']) for p in passes}
    height = width*9//16
    header = f'P6\n{width} {height}\n255\n'.encode('ascii')
    for tick in captures:
        image = folder/f'gpu-{tick}.ppm'
        lighting = folder/f'gpu-{tick}.rgba16f'
        if (8*tick not in active or lighting.stat().st_size != width*height*8
                or image.stat().st_size != len(header)+width*height*3):
            raise ValueError(f'Incomplete fallback capture at tick {tick}')
        with image.open('rb') as stream:
            if stream.read(len(header)) != header:
                raise ValueError(f'Unexpected fallback screenshot dimensions at tick {tick}')
    result = dict(simulated=True, reason=FAILURE, master=master, attempted_worker=worker,
                  active_worker=None, ticks=ticks, active_frames=len(passes), capture_ticks=captures,
                  temporal_frames=report['temporal'])
    (folder/'fallback-check.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result), flush=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--test', required=True, help='New isolated test directory under runs')
    parser.add_argument('--width', type=int, choices=[1280,1920,3840], default=1280)
    parser.add_argument('--ticks', type=int, default=235)
    args = parser.parse_args(argv)
    if not FIRST_CAPTURE <= args.ticks <= FIRST_CAPTURE+23:
        parser.error('Choose an end tick from 233 through 256 for 1 to 24 consecutive captures')
    run(args.test,args.width,args.ticks)


if __name__ == '__main__':
    main()
