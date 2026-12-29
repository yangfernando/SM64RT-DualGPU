import contextlib
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.host import device_index


A = '00000000-000161A5'
B = '00000000-0001977E'


def save(folder, name, value):
    (folder/name).write_text(json.dumps(value),encoding='utf-8')


def inventory(folder, master='01:00.0', worker='03:00.0'):
    (folder/'adapters.csv').write_text(f'luid,render_pci\n{A},{master}\n{B},{worker}\n',encoding='utf-8')


def host(master=A, worker=B):
    return dict(options=dict(single=worker is None),
                experiment=dict(MODE='single' if worker is None else 'adaptive',MASTER=master,WORKER=worker))


def sample(master=A, worker=B, dual=True):
    jobs = [['display-1','display',dict(MODE='single',MASTER=master)],
            ['other-1','other',dict(MODE='single',MASTER=worker)]]
    if dual:
        jobs.append(['bottom-1','bottom',dict(MODE='bottom',MASTER=master,WORKER=worker)])
    return dict(arguments=dict(master=master,worker=worker),jobs=jobs)


class DeviceIndex(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runs = self.root/'runs'
        self.runs.mkdir()

    def folder(self, name):
        path = self.runs/name
        path.mkdir()
        return path

    def test_only_contemporaneous_run_local_evidence_is_used(self):
        inventory(self.runs)
        historical = self.folder('historical')
        save(historical,'plan.json',host())
        current = self.folder('current')
        save(current,'plan.json',dict(host(),adapter_pci=dict(master='01:00.0',worker='03:00.0')))
        rows, summary = device_index.index_runs(self.runs)
        result = {row['run']:row for row in rows}
        self.assertEqual(result['historical']['status'],'missing_pci_evidence')
        self.assertEqual(result['historical']['master_pci'],'')
        self.assertEqual(result['current']['status'],'distinct_pci')
        self.assertEqual(summary['historical_luid_pairs'],[dict(master_luid=A,worker_luid=B,runs=2,dual_runs=2)])

    def test_same_physical_single_and_reverse_sample_are_distinct_categories(self):
        same = self.folder('same')
        save(same,'plan.json',host())
        inventory(same,worker='00000000:01:00.0')
        self.assertEqual(device_index.classify(same)['status'],'same_physical_gpu')
        case = self.folder('single-only')
        save(case,'plan.json',sample(dual=False))
        result = device_index.classify(case)
        self.assertEqual((result['status'],result['dual_jobs'],result['single_jobs']),('single_gpu_only',0,2))
        reverse = self.folder('reverse')
        save(reverse,'plan.json',dict(sample(B,A),adapter_pci=dict(master='03:00.0',worker='01:00.0')))
        inventory(reverse)
        result = device_index.classify(reverse)
        self.assertEqual((result['status'],result['master_luid'],result['worker_luid']),('distinct_pci',B,A))
        self.assertEqual((result['master_pci'],result['worker_pci']),('03:00.0','01:00.0'))

    def test_conflicting_pci_and_corrupt_metadata_are_separate(self):
        folder = self.folder('conflict')
        save(folder,'plan.json',dict(host(),adapter_pci=dict(master='01:00.0',worker='03:00.0')))
        inventory(folder,master='09:00.0')
        self.assertEqual(device_index.classify(folder)['status'],'conflict')
        other = self.folder('corrupt')
        save(other,'plan.json',dict(host(),adapter_pci=dict(master='invalid',worker='03:00.0')))
        self.assertEqual(device_index.classify(other)['status'],'invalid_metadata')
        (other/'plan.json').write_text('{',encoding='utf-8')
        self.assertEqual(device_index.classify(other)['status'],'invalid_metadata')

    def test_plan_checks_sample_job_roles_and_known_manifest(self):
        folder = self.folder('jobs')
        plan = sample()
        plan['jobs'][2][2]['WORKER'] = A
        save(folder,'plan.json',plan)
        self.assertEqual(device_index.classify(folder)['status'],'conflict')
        save(folder,'plan.json',sample())
        save(folder,'manifest.json',dict(scene='RT64 Sample',display=B,adapters={A:['a.csv'],B:['b.csv']},
                                         modes=dict(bottom=['bottom.csv'])))
        self.assertEqual(device_index.classify(folder)['status'],'conflict')

    def test_legacy_sample_manifest_and_unrecognized_directory(self):
        old = self.folder('old')
        save(old,'manifest.json',dict(scene='RT64 Sample',display=A,adapters={A:['a.csv'],B:['b.csv']},modes={}))
        row = device_index.classify(old)
        self.assertEqual((row['kind'],row['status'],row['worker_luid']),('sample_manifest','single_gpu_only',B))
        unknown = self.folder('unknown')
        save(unknown,'plan.json',dict(binaries={}))
        self.assertEqual(device_index.classify(unknown)['status'],'unverified_kind')
        # A local DXGI enumeration without PCI data cannot certify a run.
        selected = self.folder('selected')
        save(selected,'plan.json',host())
        (selected/'selection.csv').write_text(f'index,luid,primary_display\n0,{A},1\n1,{B},0\n',encoding='utf-8')
        self.assertEqual(device_index.classify(selected)['status'],'missing_pci_evidence')

    def test_cli_writes_new_directory_and_never_replaces_output(self):
        save(self.folder('single'),'plan.json',host(worker=None))
        with (patch.object(device_index,'ROOT',self.root),
              contextlib.redirect_stdout(io.StringIO())):
            device_index.main(['--output','night-pci-test'])
            with self.assertRaises(FileExistsError):
                device_index.main(['--output','night-pci-test'])
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                device_index.main(['--output','../runs'])
        output = self.root/'build/night-pci-test'
        with (output/'runs.csv').open(newline='',encoding='utf-8') as file:
            self.assertEqual(next(csv.DictReader(file))['status'],'single_gpu_only')
        self.assertEqual(json.loads((output/'summary.json').read_text())['total_runs'],1)

    def test_renderer_deduplicates_both_ordered_directions_at_directory_level(self):
        forward = dict(master=dict(luid=A,pci='01:00.0'),worker=dict(luid=B,pci='03:00.0'))
        reverse = dict(master=forward['worker'],worker=forward['master'])
        save(self.folder('renderer-both'),'report.json',dict(runs=[forward,reverse,forward,reverse]))
        save(self.folder('renderer-forward'),'report.json',dict(runs=[forward,forward]))
        rows, summary = device_index.index_runs(self.runs)
        row = rows[0]
        self.assertEqual((row['kind'],row['status'],row['dual_jobs']),('independent_renderer','distinct_pci',4))
        self.assertTrue(row['bidirectional'])
        directions = json.loads(row['ordered_luid_pairs'])
        self.assertEqual([(r['master_luid'],r['worker_luid']) for r in directions],[(A,B),(B,A)])
        self.assertEqual(summary['runs_with_nonempty_luid_pair'],2)
        self.assertEqual(summary['bidirectional_runs'],1)
        self.assertEqual(summary['historical_luid_pairs'],[
            dict(master_luid=A,worker_luid=B,runs=2,dual_runs=2),
            dict(master_luid=B,worker_luid=A,runs=1,dual_runs=1)])

    def test_renderer_rejects_conflicting_reverse_pci_and_invalid_device(self):
        forward = dict(master=dict(luid=A,pci='01:1F.0'),worker=dict(luid=B,pci='03:00.0'))
        reverse = dict(master=forward['worker'],worker=dict(luid=A,pci='01:01.0'))
        folder = self.folder('renderer')
        save(folder,'report.json',dict(runs=[forward,reverse]))
        self.assertEqual(device_index.classify(folder)['status'],'conflict')
        forward['master']['pci'] = '01:20.0'
        save(folder,'report.json',dict(runs=[forward]))
        self.assertEqual(device_index.classify(folder)['status'],'invalid_metadata')

    def test_transfer_without_pci_and_optional_local_pci_from_another_job(self):
        folder = self.folder('transport')
        (folder/'verify.csv').write_text(f'master_luid,worker_luid\n{A},{B}\n',encoding='utf-8')
        (folder/'debug.csv').touch()
        row = device_index.classify(folder)
        self.assertEqual((row['kind'],row['status'],row['dual_jobs']),
                         ('transfer','missing_pci_evidence',1))
        (folder/'perf2.csv').write_text(
            f'master_luid,worker_luid,master_pci,worker_pci\n{B},{A},03:00.0,01:00.0\n',encoding='utf-8')
        row = device_index.classify(folder)
        self.assertEqual((row['status'],row['dual_jobs']),('distinct_pci',2))
        self.assertTrue(row['bidirectional'])
        self.assertEqual(row['evidence'],'perf2.csv,verify.csv')
        (folder/'perf3.csv').write_text(
            f'master_luid,worker_luid,master_pci,worker_pci\n{B},{A},03:00.0,01:01.0\n',encoding='utf-8')
        self.assertEqual(device_index.classify(folder)['status'],'conflict')

    def test_rejects_duplicate_inventory_luid_or_csv_column(self):
        folder = self.folder('host')
        save(folder,'plan.json',host())
        (folder/'adapters.csv').write_text(
            f'luid,render_pci\n{A},01:00.0\n{A.lower()},01:00.0\n',encoding='utf-8')
        row = device_index.classify(folder)
        self.assertEqual(row['status'],'invalid_metadata')
        self.assertIn('Duplicate adapter LUID',row['detail'])
        (folder/'adapters.csv').write_text(
            f'luid,render_pci,render_pci\n{A},01:00.0,01:00.0\n',encoding='utf-8')
        self.assertEqual(device_index.classify(folder)['status'],'invalid_metadata')
        transfer = self.folder('transport')
        (transfer/'verify.csv').write_text(
            f'master_luid,worker_luid,worker_luid\n{A},{B},{B}\n',encoding='utf-8')
        self.assertEqual(device_index.classify(transfer)['status'],'invalid_metadata')


if __name__ == '__main__':
    unittest.main()
