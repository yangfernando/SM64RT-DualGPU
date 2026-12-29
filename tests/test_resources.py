import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.host import check_live


def snapshot(key, lights, stage):
    row = dict(key=key,lights=lights,mesh_writes=stage+2,instance_writes=stage*(stage+1)//2+2,
               rebinds=stage,light_updates=stage+1,bindings=stage)
    for kind in check_live.RESOURCE_KINDS:
        created = stage if kind=='instance' else 5
        dropped = 1 if kind=='mesh' and stage>=3 else 0
        row.update({f'{kind}_created':created,f'{kind}_dropped':dropped,f'{kind}_live':created-dropped})
    return row


def write_resources(path, rows):
    with path.open('w',encoding='utf-8',newline='') as target:
        writer = csv.DictWriter(target,fieldnames=check_live.RESOURCE_HEADER)
        writer.writeheader()
        writer.writerows(rows)


class ResourceAudit(unittest.TestCase):
    def setUp(self):
        self.frames = [dict(key='0',lights='0',level='0'),
                       dict(key='8',lights='2',level='16'),
                       dict(key='16',lights='3',level='16'),
                       dict(key='0',lights='6',level='0'),
                       dict(key='24',lights='4',level='6'),
                       dict(key='32',lights='2',level='16')]
        self.records = [snapshot(key,lights,stage)
                        for stage,(key,lights) in enumerate([(8,2),(16,3),(24,4),(32,2)],1)]
        for i, frame in enumerate((r for r in self.frames if r['key']!='0')):
            frame.update(static=str(i),dynamic='1')

    def test_summary_skips_upload_frames_and_preserves_level_reentry(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'resources.csv'
            write_resources(path,self.records)
            report = check_live.audit_resources(path,self.frames)
        self.assertEqual(report['frames'],4)
        self.assertEqual(report['first'],self.records[0])
        self.assertEqual(report['last'],self.records[-1])
        self.assertEqual(report['cumulative']['light_updates'],5)
        self.assertEqual(report['cumulative']['mesh_dropped'],1)
        courtyard = report['levels']['16']
        self.assertEqual(courtyard['frames'],3)
        self.assertEqual(courtyard['first']['key'],8)
        self.assertEqual(courtyard['last']['key'],32)
        self.assertEqual(courtyard['peak']['lights'],3)
        self.assertEqual(courtyard['peak']['mesh_live'],5)
        self.assertEqual(report['levels']['6']['peak']['mesh_live'],4)

    def test_rejects_missing_extra_reordered_or_misaligned_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'resources.csv'
            cases = [
                (self.records[:-1],'Missing resource audit row.*32'),
                (self.records+[snapshot(40,0,5)],'Unexpected resource audit row'),
                ([self.records[1],self.records[0],*self.records[2:]],'mismatch.*key 8'),
                ([dict(self.records[0],lights=1),*self.records[1:]],'mismatch.*key 8'),
            ]
            for records, error in cases:
                with self.subTest(error=error), self.assertRaisesRegex(ValueError,error):
                    write_resources(path,records)
                    check_live.audit_resources(path,self.frames)

    def test_checks_cumulative_work_and_live_resource_invariants(self):
        changes = [
            (dict(mesh_writes=1),'cumulative count regressed'),
            (dict(scene_live=4),'Unbalanced live resource'),
            (dict(bindings=1),'Invalid instance bindings'),
            (dict(instance_writes=4),'Unexpected instance update count'),
            (dict(instance_writes=6),'Unexpected instance update count'),
            (dict(instance_created=3,instance_live=3,bindings=3),'Instance count differs'),
            (dict(rebinds=7),'Invalid instance bindings'),
            (dict(light_updates=2),'Light updates did not advance'),
            (dict(shader_created=4,shader_live=4),'cumulative count regressed'),
            (dict(mesh_writes=-1),'Invalid nonnegative resource counts'),
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'resources.csv'
            for fields, error in changes:
                with self.subTest(fields=fields), self.assertRaisesRegex(ValueError,error):
                    records = [self.records[0],dict(self.records[1],**fields),*self.records[2:]]
                    write_resources(path,records)
                    check_live.audit_resources(path,self.frames)

    def test_warmup_probe_requires_one_marker_and_retirement(self):
        marker = 'Live texture probe rebound and retired\n'
        first = dict(texture_dropped=1,rebinds=1)
        probe = check_live.check_texture_probe
        self.assertTrue(probe(True,True,marker,first))
        self.assertFalse(probe(False,False,'',first))
        for enabled, warm, log, counts in [
                (True,False,marker,first), (True,True,'',first), (True,True,marker*2,first),
                (False,False,marker,first), (True,True,marker,dict(first,texture_dropped=0)),
                (True,True,marker,dict(first,rebinds=0))]:
            with self.assertRaises(ValueError):
                probe(enabled,warm,log,counts)

    def test_requires_exact_header_and_nonzero_first_light_update(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'resources.csv'
            path.write_text('key,lights,mesh_writes\n',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'Invalid resources.csv header'):
                check_live.audit_resources(path,self.frames)
            write_resources(path,[dict(self.records[0],light_updates=0),*self.records[1:]])
            with self.assertRaisesRegex(ValueError,'Light updates did not advance at key 8'):
                check_live.audit_resources(path,self.frames)

    def test_inspect_validates_before_replacing_report_and_accepts_legacy_plan(self):
        opts = dict(test='res-audit',width=3840,gi=3,ticks=4,capture=1,target=30,
                    single=False,no_warmup=True,natural=False,audit_resources=True)
        plan = dict(options=opts,experiment=dict(CAPTURE_EVERY=1))
        frames = [dict(key='8',lights='2',level='16',sub='0',tick='1',static='0',dynamic='1')]
        passes = [dict(serial='1',key='8')]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder/'plan.json').write_text(json.dumps(plan),encoding='utf-8')
            (folder/'exit.txt').write_text('0',encoding='utf-8')
            (folder/'out.log').write_text('Render buffer: 3840X2160\n'*2,encoding='utf-8')
            (folder/'err.log').write_text('',encoding='utf-8')
            prior = folder/'report.json'
            prior.write_bytes(b'old report')
            log = folder/'resources.csv'
            write_resources(log,[snapshot(8,3,1)])
            with (patch.object(check_live,'check_partition_plan'),
                  patch.object(check_live,'read',side_effect=[frames,passes]*3),
                  patch.object(check_live,'verify',side_effect=[{},{},{}])):
                with self.assertRaisesRegex(ValueError,'Resource key or light count mismatch'):
                    check_live.inspect(folder)
                self.assertEqual(prior.read_bytes(),b'old report')
                write_resources(log,[snapshot(8,2,1)])
                _,_,_,report = check_live.inspect(folder,write_report=False,include_report=True)
                self.assertEqual(report['resource_audit']['frames'],1)
                del opts['audit_resources']
                (folder/'plan.json').write_text(json.dumps(plan),encoding='utf-8')
                log.unlink()
                _,_,_,report = check_live.inspect(folder,write_report=False,include_report=True)
                self.assertNotIn('resource_audit',report)
            self.assertEqual(prior.read_bytes(),b'old report')


if __name__ == '__main__':
    unittest.main()
