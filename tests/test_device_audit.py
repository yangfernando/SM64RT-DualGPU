import contextlib
import csv
import io
import json
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

from tools.host import check_live, live


def device_row(key, instances=6, **changes):
    row = dict(key=key,master_luid=2**64-1,worker_luid=92330,instances=instances,
               unique_blas=3,raygen=5,miss=2,hit_groups=2*instances,descriptors=24,samplers=8)
    row.update(changes)
    return row


def write_rows(path, rows):
    with path.open('w',encoding='utf-8',newline='') as target:
        writer = csv.DictWriter(target,fieldnames=check_live.DEVICE_HEADER)
        writer.writeheader()
        writer.writerows(rows)


class DeviceAudit(unittest.TestCase):
    def setUp(self):
        self.passes = [dict(key='0'),dict(key='8'),dict(key='16')]
        self.records = [device_row(8),device_row(16,instances=5,unique_blas=2,descriptors=40)]

    def test_summary_preserves_uint64_identity_and_ignores_zero_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'gpu.devices.csv'
            write_rows(path,self.records)
            report = check_live.audit_devices(path,self.passes)
        self.assertEqual(report,dict(frames=2,warmup_frames=0,instances=11,hit_groups=22,
                                     master_luid=str(2**64-1),worker_luid='92330',raygen=5,miss=2,
                                     unique_blas_range=[2,3],descriptors_range=[24,40],samplers_range=[8,8]))

    def test_rejects_bad_schema_reordered_missing_and_extra_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'gpu.devices.csv'
            path.write_text('key,master_luid,worker_luid\n',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'Invalid gpu.devices.csv header'):
                check_live.audit_devices(path,self.passes)
            for rows,error in [(self.records[::-1],'key mismatch'),(self.records[:1],'Missing device audit row'),
                               ([*self.records,device_row(24)],'Unexpected device audit row'),
                               ([dict(self.records[0],samplers=-1),self.records[1]],'Invalid decimal')]:
                with self.subTest(error=error), self.assertRaisesRegex(ValueError,error):
                    write_rows(path,rows)
                    check_live.audit_devices(path,self.passes)

    def test_rejects_incorrect_device_identity_shader_counts_and_heap_capacity(self):
        cases = [
            (dict(worker_luid=0),'Invalid device audit LUIDs'),
            (dict(worker_luid=2**64),'Invalid device audit LUIDs'),
            (dict(worker_luid=2**64-1),'Invalid device audit LUIDs'),
            (dict(worker_luid=92331),'LUIDs changed'),
            (dict(unique_blas=0),'Invalid DXR instance'),
            (dict(instances=1),'Invalid DXR instance'),
            (dict(raygen=4),'Invalid DXR shader table'),
            (dict(miss=3),'Invalid DXR shader table'),
            (dict(hit_groups=5),'Invalid DXR shader table'),
            (dict(descriptors=0),'Invalid DXR descriptor heap'),
            (dict(samplers=0),'Invalid DXR descriptor heap'),
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'gpu.devices.csv'
            for changes,error in cases:
                with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,error):
                    write_rows(path,[self.records[0],dict(self.records[1],**changes)])
                    check_live.audit_devices(path,self.passes)

    def test_preload_and_host_bindings(self):
        opts = dict(warm=2, experiment=dict(MASTER='FFFFFFFF-FFFFFFFF',WORKER='00000000-000168AA'))
        gpu = [dict(key='7'),dict(key='7'),dict(key='8')]
        rows = [device_row(7,instances=1,unique_blas=1)]*2 + self.records[:1]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'gpu.devices.csv'
            write_rows(path,rows)
            binding = dict(key=8,instance_live=7,mesh_live=3)
            data = check_live.audit_devices(path,gpu,resources=iter([binding]),**opts)
            self.assertEqual((data['warmup_frames'],data['frames'],data['instances']),(2,1,6))
            for bad in [dict(instance_live=5),dict(mesh_live=2),dict(key=16)]:
                with self.assertRaisesRegex(ValueError,'live host resources'):
                    check_live.audit_devices(path,gpu,resources=iter([binding | bad]),**opts)
            opts['experiment']['MASTER'] = '00000000-00000100'
            with self.assertRaisesRegex(ValueError,'MASTER adapter selection'):
                check_live.audit_devices(path,gpu,**opts)
            write_rows(path,[device_row(7),*rows[1:]])
            with self.assertRaisesRegex(ValueError,'warmup scene'):
                check_live.audit_devices(path,gpu,**opts)

    def test_requires_matching_setting_and_scripted_resource_capture(self):
        opts = dict(test='device-audit',audit_devices=True,audit_resources=True,capture=60,single=False)
        self.assertFalse(check_live.check_device_audit_setting({},{}))
        self.assertTrue(check_live.check_device_audit_setting(opts,dict(AUDIT_DEVICES=1)))
        for changes in (dict(audit_resources=False),dict(test=None),dict(single=True),
                        dict(natural=True),dict(capture=0)):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,'scripted dual GPU capture'):
                check_live.check_device_audit_setting(dict(opts,**changes),dict(AUDIT_DEVICES=1))
        for options,flag in [(opts,{}),(opts,dict(AUDIT_DEVICES=True)),({},dict(AUDIT_DEVICES=1))]:
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError,'Inconsistent device audit'):
                check_live.check_device_audit_setting(options,flag)

    def test_live_cli_rejects_before_adapter_probe_and_sets_plan_and_renderer_flag(self):
        args = ['--audit-devices','--test','test-device-capture','--capture','60']
        with (patch.object(live,'adapters') as adapters,
              contextlib.redirect_stderr(io.StringIO()) as stderr,
              self.assertRaises(SystemExit)):
            live.main(args)
        self.assertIn('--audit-devices requires --audit-resources',stderr.getvalue())
        adapters.assert_not_called()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'runs').mkdir()
            (root/'res').mkdir()
            exe = root/'host.exe'
            for path in (exe,root/'rt64lib.dll',root/'res/base.zip'):
                path.write_bytes(b'fixture')
            pci = dict(master='01:00.0',worker='03:00.0')
            with (patch.object(live,'ROOT',root),
                  patch.object(live,'adapters',return_value=('master','worker',None,pci)),
                  patch.object(live,'stage_bridge',return_value=exe),
                  patch.object(live.subprocess,'run',return_value=CompletedProcess([],0)) as launch,
                  contextlib.redirect_stdout(io.StringIO())):
                live.main(args+['--audit-resources'])
            plan = json.loads((root/'runs/test-device-capture/plan.json').read_text())
            self.assertTrue(plan['options']['audit_devices'])
            self.assertEqual(plan['experiment']['AUDIT_DEVICES'],1)
            self.assertEqual(launch.call_args.kwargs['env']['SM64RT_AUDIT_DEVICES'],'1')

    def test_inspect_device_failure_preserves_existing_report(self):
        opts = dict(test='device-audit',width=3840,gi=3,ticks=4,capture=1,target=30,
                    single=False,no_warmup=True,audit_resources=True,audit_devices=True)
        plan = dict(options=opts,experiment=dict(CAPTURE_EVERY=1,AUDIT_DEVICES=1,
                                                MASTER='FFFFFFFF-FFFFFFFF',WORKER='00000000-000168AA'))
        frames = [dict(key='8',sub='0',tick='1')]
        passes = [dict(serial='1',key='8')]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder/'plan.json').write_text(json.dumps(plan),encoding='utf-8')
            (folder/'exit.txt').write_text('0',encoding='utf-8')
            (folder/'out.log').write_text('Render buffer: 3840X2160\n'*2,encoding='utf-8')
            (folder/'err.log').write_text('',encoding='utf-8')
            prior = folder/'report.json'
            prior.write_bytes(b'old report')
            csv_path = folder/'gpu.devices.csv'
            write_rows(csv_path,[device_row(8,raygen=6)])
            with (patch.object(check_live,'check_partition_plan'),
                  patch.object(check_live,'read',side_effect=[frames,passes,[dict(key=8,instance_live=6,mesh_live=3)]]*2),
                  patch.object(check_live,'verify',side_effect=[{},{}]),
                  patch.object(check_live,'audit_resources',return_value=dict(frames=1))):
                with self.assertRaisesRegex(ValueError,'Invalid DXR shader table counts'):
                    check_live.inspect(folder)
                self.assertEqual(prior.read_bytes(),b'old report')
                write_rows(csv_path,[device_row(8)])
                _,_,_,report = check_live.inspect(folder,write_report=False,include_report=True)
            self.assertEqual(report['device_audit']['frames'],1)
            self.assertEqual(report['resource_audit']['frames'],1)
            self.assertEqual(prior.read_bytes(),b'old report')


if __name__ == '__main__':
    unittest.main()
