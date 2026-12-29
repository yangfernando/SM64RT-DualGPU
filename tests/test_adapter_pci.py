import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.dev import run, smoke
from tools.validation.adapters import address, resolve, verify_sample
from tools.validation.prediction import TRANSFER_COLUMNS, read_transport

M = '00000000-00000001'
W = '00000000-00000002'
ALIAS = '00000000-00000003'
OTHER = '00000000-00000004'
PCI = dict(master='01:00.0',worker='03:00.0')
SNAPSHOT = f"""luid,name,device8_fl12_1,dxr_tier,render_pci
{M},card,yes,1.2,01:00.0
{OTHER},integrated,yes,1.1,78:00.0
{ALIAS},card,yes,1.2,01:00.0
{W},card,yes,1.2,03:00.0
"""
TABLE = f"""index,luid,primary_display,device8_fl12_1_dxr,render_pci
0,{M},1,1,01:00.0
1,{OTHER},0,1,78:00.0
2,{ALIAS},0,1,01:00.0
3,{W},0,1,03:00.0
"""


class PhysicalDevices(unittest.TestCase):
    def test_path_depth_bound_to_manifest_and_all_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/'plan.json'
            manifest = root/'manifest.json'
            args = run.parse(['test-path','--master',M,'--worker',W,'--modes','stream',
                              '--split-pass','gi','--bounces','8','--capture-every','1'])
            plan = dict(arguments=vars(args),jobs=run.plan(args),adapter_pci=PCI)
            cfg = dict(run.metadata(args,'v'),adapter_pci=PCI)
            (root/'adapters.csv').write_text(SNAPSHOT)
            path.write_text(json.dumps(plan))
            verify_sample(manifest,cfg)
            for change in (dict(bounces=1),dict(settings='legacy'),dict(bounces=None)):
                with self.assertRaisesRegex(ValueError,'depth'):
                    verify_sample(manifest,dict(cfg,**change))
            plan['jobs'][-1][-1]['BOUNCES']=1
            path.write_text(json.dumps(plan))
            with self.assertRaisesRegex(ValueError,'depth'):
                verify_sample(manifest,cfg)

    def test_manifest_binds_device_roles_and_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root/'manifest.json'
            plan = dict(arguments=dict(master=M,worker=W),adapter_pci=PCI)
            (root/'plan.json').write_text(json.dumps(plan))
            (root/'adapters.csv').write_text(SNAPSHOT)
            cfg = dict(display=M,adapters={M:[],W:[]},adapter_pci=PCI)
            verify_sample(manifest,cfg)
            verify_sample(root/'fixed-ppm.json',dict(adapter_pci=PCI))
            with self.assertRaises(ValueError):
                verify_sample(root/'fixed-ppm.json',dict(scene='RT64 Sample'))
            with self.assertRaises(ValueError):
                verify_sample(manifest,dict(cfg,display=W))
            (root/'adapters.csv').write_text(SNAPSHOT.replace('03:00.0','04:00.0'))
            with self.assertRaises(ValueError):
                verify_sample(manifest,cfg)

    def test_inventory(self):
        self.assertEqual(resolve(SNAPSHOT,M,W),PCI)
        self.assertEqual(resolve(SNAPSHOT,W,M)['master'],PCI['worker'])
        self.assertEqual(address('ac:1f.7'),'AC:1F.7')
        for bad in ['01:20.0','01:00.8','01:00',' 01:00.0',None]:
            with self.assertRaises(ValueError):
                address(bad)
        for snapshot in (SNAPSHOT.replace('03:00.0',''),SNAPSHOT.replace(W,M),
                         SNAPSHOT.replace('1.2','none'),SNAPSHOT.replace('render_pci','display_pci')):
            with self.assertRaises(ValueError):
                resolve(snapshot,M,W)

    def test_select_unambiguous_physical_worker(self):
        m,w = smoke.choose(TABLE,snapshot=SNAPSHOT)
        self.assertEqual((m['luid'],w['luid']),(M,W))
        self.assertEqual(smoke.choose(TABLE,M,OTHER,snapshot=SNAPSHOT)[1]['luid'],OTHER)
        with self.assertRaises(ValueError):
            smoke.choose(TABLE,M,ALIAS,snapshot=SNAPSHOT)
        with self.assertRaises(ValueError):
            smoke.choose(TABLE,snapshot=SNAPSHOT.replace('integrated','card'))
        with self.assertRaises(ValueError):
            smoke.choose(TABLE.replace('03:00.0','05:00.0'),snapshot=SNAPSHOT)

    def test_reject_alias_before_running_or_writing(self):
        args = run.parse(['test-pci','--master',M,'--worker',ALIAS])
        with patch.object(run,'query_inventory',return_value=SNAPSHOT), patch.object(run,'binary_ids') as ids:
            with self.assertRaisesRegex(ValueError,'Distinct physical'):
                run.execute(args,run.plan(args),Path('.'),'one','one')
            ids.assert_not_called()

    def test_transfer_direction_and_legacy_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            def csv_file(name,pairs):
                path = Path(tmp)/name
                fields = sorted(TRANSFER_COLUMNS)
                if pairs:
                    fields.extend(['master_pci','worker_pci'])
                with path.open('w',newline='') as target:
                    writer = csv.DictWriter(target,fields)
                    writer.writeheader()
                    for i,pair in enumerate(pairs or [None]):
                        row = dict(master_luid=M,worker_luid=W,mode='verify',load='idle',width=8,
                                   height=4,rows=2,segments=1,format='rgba16f',frame=i+1,slot=i,
                                   payload_bytes=128,verified=1,delay_ms=0)
                        if pair:
                            row.update(master_pci=pair[0],worker_pci=pair[1])
                        writer.writerow(row)
                return path
            def load(*paths,pci=None):
                return read_transport(paths,8,4,M,W,'gpu',expected_pci=pci)
            legacy = csv_file('legacy',[])
            normal = ('01:00.0','03:00.0')
            ok = csv_file('ok',[normal])
            self.assertIn(2,load(legacy))
            self.assertIn(2,load(ok,pci=PCI))
            with self.assertRaises(ValueError):
                load(legacy,pci=PCI)
            with self.assertRaises(ValueError):
                load(ok,legacy)
            for pairs in [[normal[::-1]],[normal,normal[::-1]],[('01:00.0','01:00.0')],[('','')]]:
                with self.assertRaises(ValueError):
                    load(csv_file('bad',pairs),pci=PCI)
