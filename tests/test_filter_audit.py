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


def write_rows(folder, rows):
    with (folder/'gpu.filter.csv').open('w',encoding='utf-8',newline='') as target:
        writer = csv.writer(target)
        writer.writerow(check_live.FILTER_HEADER)
        writer.writerows(rows)


def filtered_file(folder, tick, width, value=0):
    path = folder/f'gpu-{tick}-filtered.rgba16f'
    path.write_bytes(bytes([value])*(width*(width*9//16)*8))
    return path


class FilterAudit(unittest.TestCase):
    def setUp(self):
        self.opts = dict(test='filter-audit',width=17,ticks=6,capture=2,capture_start=2,
                         bounces=4,single=False,audit_filter=True)
        self.gpu = [dict(serial=str(i),key=str(key),split_y='4')
                    for i,key in enumerate((7,7,8,16,24,32),1)]
        self.records = [(i,int(p['key']),(i-1)%3,5,3,2) for i,p in enumerate(self.gpu,1)]

    def test_plan_checks_denoise_and_scripted_path_capture_in_both_modes(self):
        experiment = dict(DENOISE=1,AUDIT_FILTER=1)
        for single in (True,False):
            self.assertTrue(check_live.check_filter_audit_setting(dict(self.opts,single=single),experiment))
        self.assertFalse(check_live.check_filter_audit_setting({},{}))
        for changes in (dict(test=None),dict(natural=True),dict(capture=0),dict(bounces=None),dict(packed_gi=True)):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,'scripted path GI capture'):
                check_live.check_filter_audit_setting(dict(self.opts,**changes),experiment)
        with self.assertRaisesRegex(ValueError,'with denoising'):
            check_live.check_filter_audit_setting(self.opts,dict(experiment,DENOISE=0))
        with self.assertRaisesRegex(ValueError,'Inconsistent filter audit'):
            check_live.check_filter_audit_setting(self.opts,dict(DENOISE=1))
        with self.assertRaisesRegex(ValueError,'Inconsistent filter audit'):
            check_live.check_filter_audit_setting({},experiment)

    def test_dispatch_counts_warmup_and_filtered_images(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            write_rows(folder,self.records)
            filtered_file(folder,2,17)
            filtered_file(folder,4,17)
            result = check_live.audit_filter(folder,self.gpu,self.opts,2)
            self.assertEqual(result,dict(frames=4,warmup_frames=2,total_passes=20,passes_per_frame=5,
                                         groups_x=3,groups_y=2,slots=[0,1,2],captured_frames=2))
            single = [(serial,key,-1,passes,x,y) for serial,key,_,passes,x,y in self.records]
            write_rows(folder,single)
            self.assertEqual(check_live.audit_filter(folder,self.gpu,dict(self.opts,single=True),2)['slots'],[-1])

    def test_dispatch_rejects_bad_row_fields_missing_extra_and_unpaired_warmup(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for index,value in enumerate((7,99,2,4,2,3)):
                a = list(self.records[3])
                a[index] = value
                with self.subTest(index=index), self.assertRaisesRegex(ValueError,'Filter dispatch mismatch'):
                    write_rows(folder,[*self.records[:3],a,*self.records[4:]])
                    check_live.audit_filter(folder,self.gpu,self.opts,2)
            for records, error in [(self.records[:-1],'Missing filter audit row'),
                                   ([*self.records,self.records[-1]],'Unexpected filter audit row')]:
                with self.subTest(error=error), self.assertRaisesRegex(ValueError,error):
                    write_rows(folder,records)
                    check_live.audit_filter(folder,self.gpu,self.opts,2)
            write_rows(folder,self.records)
            with self.assertRaisesRegex(ValueError,'Unexpected filter warmup or active key'):
                check_live.audit_filter(folder,self.gpu,self.opts,1)
            (folder/'gpu.filter.csv').write_text('serial,key,slot\n',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'Invalid gpu.filter.csv header'):
                check_live.audit_filter(folder,self.gpu,self.opts,2)

    def test_missing_and_short_capture_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            write_rows(folder,self.records)
            filtered_file(folder,2,17)
            with self.assertRaisesRegex(ValueError,'Tick 4 .*filtered capture'):
                check_live.audit_filter(folder,self.gpu,self.opts,2)
            path = filtered_file(folder,4,17)
            path.write_bytes(path.read_bytes()[:-1])
            with self.assertRaisesRegex(ValueError,'Tick 4 .*filtered capture'):
                check_live.audit_filter(folder,self.gpu,self.opts,2)

    def test_filter_compare_requires_both_flags_and_records_exact_equality(self):
        settings = {key:1 for key in ('MASTER','DI','GI','DENOISE','WIDTH','HEIGHT',
                                       'REFLECTIONS','SPLIT_PASS','PRESENT')}
        plan = dict(experiment=settings,revision='same',config={},binaries={})
        opts = dict(capture=1,gi=2,ticks=1,width=16,single=False,audit_filter=True)
        rows = [dict(tick=1,key=8,level=16,area=1,static=0,dynamic=0,lights=0,reset='0')]
        passes = [dict(key=8,split_y='4',reset='0')]
        candidate = dict(plan,options=opts)
        reference = dict(plan,options=dict(opts,single=True))
        image = dict(ssim=1,rgb_rmse=0,rgb_max=0,gi_rmse=0,history_max=0,worker_reused=1,master_reused=1)
        with tempfile.TemporaryDirectory() as temp:
            folder,ref = Path(temp)/'dual',Path(temp)/'single'
            for directory in (ref,folder):
                directory.mkdir()
                (directory/'gpu-1.ppm').write_bytes(b'P6\n16 9\n255\n'+bytes(3*16*9))
                (directory/'gpu-1.rgba16f').write_bytes(bytes(8*16*9))
                filtered_file(directory,1,16,value=int(directory==folder))
            without_flag = dict(plan,options=dict(opts,single=True,audit_filter=False))
            with (patch.object(check_live,'inspect',side_effect=[
                      (candidate,rows,passes,{}),(without_flag,rows,[])]),
                  self.assertRaisesRegex(ValueError,'requires both captures')):
                check_live.compare(folder,ref)

            for exact in (False,True):
                with (patch.object(check_live,'inspect',side_effect=[
                          (candidate,rows,passes,{}),(reference,rows,[])]),
                      patch.object(check_live.subprocess,'check_output',return_value=json.dumps(image)),
                      contextlib.redirect_stdout(io.StringIO())):
                    if exact:
                        with self.assertRaisesRegex(ValueError,'Tick 1 differs in filtered GI bytes'):
                            check_live.compare(folder,ref,exact=True)
                    else:
                        check_live.compare(folder,ref)
                self.assertFalse(json.loads((folder/'quality.json').read_text())[0]['filtered_bytes_equal'])
            filtered_file(folder,1,16)
            with (patch.object(check_live,'inspect',side_effect=[(candidate,rows,passes,{}),(reference,rows,[])]),
                  patch.object(check_live.subprocess,'check_output',return_value=json.dumps(image)),
                  contextlib.redirect_stdout(io.StringIO())):
                check_live.compare(folder,ref,exact=True)
            self.assertTrue(json.loads((folder/'quality.json').read_text())[0]['filtered_bytes_equal'])

    def test_live_cli_sets_renderer_audit_flag_without_gpu(self):
        args = ['--audit-filter','--test','test-filter-capture','--capture','60','--single']
        with (patch.object(live,'adapters') as adapters,
              contextlib.redirect_stderr(io.StringIO()) as stderr,
              self.assertRaises(SystemExit)):
            live.main(args)
        self.assertIn('--audit-filter requires',stderr.getvalue())
        adapters.assert_not_called()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'runs').mkdir()
            (root/'res').mkdir()
            exe = root/'host.exe'
            for path in (exe,root/'rt64lib.dll',root/'res/base.zip'):
                path.write_bytes(b'fixture')
            pci = dict(master='01:00.0',worker=None)
            with (patch.object(live,'ROOT',root),
                  patch.object(live,'adapters',return_value=('master',None,None,pci)),
                  patch.object(live,'stage_bridge',return_value=exe),
                  patch.object(live.subprocess,'run',return_value=CompletedProcess([],0)) as launch,
                  contextlib.redirect_stdout(io.StringIO())):
                live.main(args+['--bounces','4'])
            plan = json.loads((root/'runs/test-filter-capture/plan.json').read_text())
            self.assertTrue(plan['options']['audit_filter'])
            self.assertEqual(plan['experiment']['AUDIT_FILTER'],1)
            self.assertEqual(launch.call_args.kwargs['env']['SM64RT_AUDIT_FILTER'],'1')


if __name__ == '__main__':
    unittest.main()
