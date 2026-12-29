"""Small single-GPU replays and a cross-adapter integrity test. No performance gate."""
import argparse
import csv
from datetime import datetime
import io
import os
from pathlib import Path
import subprocess
import sys
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from tools.dev import run
from tools.validation.adapters import inventory, resolve, address
from tools.validation.performance import performance
from tools.validation.prediction import read_transport, verification_status


def choose(text, master=None, worker=None, *, snapshot=None):
    cards = [c for c in csv.DictReader(io.StringIO(text)) if c['device8_fl12_1_dxr']=='1']
    if snapshot is not None:
        devices = inventory(snapshot)
        if master is None and worker is None:
            displays = [c['luid'].upper() for c in cards if c['primary_display']=='1']
            if len(displays)!=1 or displays[0] not in devices:
                raise ValueError('Expected one primary display adapter')
            master = displays[0]
            main = devices[master]
            workers = []
            for c in cards:
                candidate = devices.get(c['luid'].upper())
                if (candidate and candidate['name']==main['name'] and candidate['render_pci']
                        and address(candidate['render_pci']) != address(main['render_pci'])):
                    workers.append(c['luid'])
            if len(workers)!=1:
                raise ValueError('No unique worker on a second physical GPU. Specify --master and --worker.')
            worker = workers[0]
        m,w = choose(text,master,worker)
        pci = resolve(snapshot,m['luid'],w['luid'])
        for card,role in ((m,'master'),(w,'worker')):
            if 'render_pci' in card and address(card['render_pci'])!=pci[role]:
                raise ValueError('DXGI and inventory render PCI addresses disagree')
        return m,w
    if master is not None or worker is not None:
        if not master or not worker or master.upper() == worker.upper():
            raise ValueError('Specify both --master and --worker with distinct LUIDs.')
        cards = [c for c in cards if c['luid'].upper() in (master.upper(), worker.upper())]
        if len(cards) != 2 or cards[0]['luid'] == cards[1]['luid']:
            raise ValueError('Requested DXR adapters not found. Check transfer_bench.exe --list.')
        cards.sort(key=lambda c: c['luid'].upper() != master.upper())
        if cards[0]['primary_display'] != '1':
            raise ValueError('Smoke test requires the primary display adapter as master.')
        return cards
    display = [c for c in cards if c['primary_display']=='1']
    if len(cards) != 2 or len(display) != 1 or cards[0]['luid'] == cards[1]['luid']:
        raise ValueError('Need two DXR adapters with an unambiguous primary display. Run smoke.py with --master and --worker LUIDs.')
    return display[0], next(c for c in cards if c != display[0])


def main():
    if os.name != 'nt':
        raise ValueError('Needs an interactive Windows desktop')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--master', default=os.getenv('SM64RT_SMOKE_MASTER'), help='Primary display adapter LUID')
    parser.add_argument('--worker', default=os.getenv('SM64RT_SMOKE_WORKER'), help='Second physical adapter LUID')
    args = parser.parse_args()
    tool = ROOT / 'build/transfer_bench.exe'
    table = subprocess.check_output([tool, '--list'], text=True, timeout=60)
    print(table)
    m, w = choose(table, args.master, args.worker, snapshot=run.query_inventory())
    name = datetime.now().strftime('smoke-%Y%m%d-%H%M%S')
    run.main([name, '--master',m['luid'],'--worker',w['luid'],'--width','1280','--height','720',
              '--warmup','4','--frames','12','--timeout','180'])
    folder = ROOT / 'runs' / name
    (folder/'selection.csv').write_text(table,encoding='utf-8')
    pci = resolve((folder/'adapters.csv').read_text(encoding='utf-8'),m['luid'],w['luid'])
    run.save(folder/'smoke-summary.json',performance([folder/'manifest.json']))
    target = folder / 'verify.csv'
    with target.open('xb') as out, (folder/'verify.log').open('xb') as log:
        subprocess.run([tool,'--master',m['index'],'--worker',w['index'],'--mode','verify',
                        '--case','720p','--frames','12','--delay-ms','25'],stdout=out,stderr=log,
                       timeout=180,check=True)
    data = read_transport([target],1280,720,m['luid'],w['luid'],'gpu',expected_pci=pci)
    if verification_status(data.get(360,{}).get('verify_runs',{}),12) != 'passed':
        raise ValueError('Incomplete 720p transfer verification')
    print('Smoke checks passed. No speedup claim.',folder)


if __name__ == '__main__':
    try:
        main()
    except (OSError,ValueError,KeyError,subprocess.SubprocessError) as e:
        sys.exit(f'Smoke check failed. {e}')
