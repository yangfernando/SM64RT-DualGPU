import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.dev import check_abi, check_replay, run

BASE = ['fixture','--master','00000000-00000001','--worker','00000000-00000002']


class AbiCheck(unittest.TestCase):
    def test_reverse_repeat_checks_pci_and_every_luid(self):
        opts = ['--capture-every','1','--modes','pose-stream','--split-pass','gi','--bounces','8']
        direct = run.parse(BASE+opts)
        reverse = run.parse(['reverse','--master',direct.worker,'--worker',direct.master]+opts)
        a = dict(revision='a',client_revision='a',jobs=[list(j) for j in run.plan(direct)],frames=[1],
                 binaries={'sample.exe':'client','rt64lib.dll':'library'},
                 adapter_pci=dict(master='01:00.0',worker='03:00.0'),
                 files={'display-1-1.ppm':'a','pose-stream-1-1.ppm':'a'})
        b = dict(a,jobs=[list(j) for j in run.plan(reverse)],adapter_pci=dict(master='03:00.0',worker='01:00.0'))
        self.assertTrue(check_replay.compare(a,b,reverse_pair=True)['passed'])
        for invalid in (dict(b,adapter_pci=a['adapter_pci']),dict(b,jobs=a['jobs']),dict(b,revision='b')):
            with self.assertRaises(ValueError):
                check_replay.compare(a,invalid,reverse_pair=True)
        b['jobs'][2][2]['MASTER']=direct.worker
        with self.assertRaises(ValueError):
            check_replay.compare(a,b,reverse_pair=True)

    def test_pre_audit_plans_keep_their_actual_jobs(self):
        opts = BASE+['--capture-every','1','--modes','adaptive-wide','--split-pass','gi']
        args = run.parse(opts)
        raw = dict(kind='plan',arguments=vars(args),jobs=[list(j) for j in run.plan(args)])
        for field in ('audit_rows','capture_splits','bounces','swing'):
            del raw['arguments'][field]
        for _,_,job in raw['jobs']:
            del job['SWING']
        loaded,jobs = check_replay.capture_plan(raw)
        self.assertFalse(loaded.audit_rows)
        self.assertIsNone(loaded.capture_splits)
        self.assertIsNone(loaded.bounces)
        self.assertTrue(all(j['SWING']==0 for _,_,j in jobs))
        raw['jobs'][-1][-1]['AUDIT_ROWS']=1
        with self.assertRaises(ValueError):
            check_replay.capture_plan(raw)

    def test_repeat_identity_and_original_error(self):
        a = dict(revision='a',client_revision='a',jobs=['stream'],frames=[1],
                 binaries={'sample.exe':'client','rt64lib.dll':'library'},
                 adapter_pci=dict(master='01:00.0',worker='03:00.0'),partitions={'stream-1':[10]},
                 files={'display-1-1.ppm':'a','stream-1-1.ppm':'b'})
        b = dict(a,partitions={'stream-1':[11]},files={k:'a' for k in a['files']})
        result = check_replay.compare(a,b,same_build=True)
        self.assertFalse(result['passed'])
        self.assertFalse(result['partitions_equal'])
        self.assertEqual(result['reference_divergent'],['stream-1-1.ppm'])
        self.assertEqual(result['divergent'],[])
        self.assertTrue(check_replay.compare(b,dict(b),same_build=True)['passed'])
        for change in (dict(revision='new'),dict(binaries={}),dict(client_revision='new'),
                       dict(adapter_pci=None),dict(adapter_pci=dict(master='03:00.0',worker='01:00.0'))):
            with self.assertRaises(ValueError):
                check_replay.compare(a,dict(b,**change),same_build=True)

    def test_cross_build_capture_rejects_mismatched_jobs_and_client(self):
        baseline = dict(revision='a',client_revision='a',jobs=['pose-stream'],frames=[100],
                        binaries={'sample.exe':'old','rt64lib.dll':'first'},
                        files={'display-1-100.ppm':'hash','pose-stream-1-100.ppm':'hash'})
        candidate = dict(baseline,revision='b',binaries={'sample.exe':'old','rt64lib.dll':'second'})
        self.assertTrue(check_replay.compare(baseline,candidate)['passed'])
        for change in (dict(jobs=['pose']),dict(frames=[99]),dict(files={}),dict(revision='a'),
                       dict(binaries={'sample.exe':'other','rt64lib.dll':'second'})):
            with self.assertRaises(ValueError):
                check_replay.compare(baseline,dict(candidate,**change))

    def test_detects_regression_and_same_wrong_image_in_both_builds(self):
        before = dict(revision='a',client_revision='a',jobs=['pose-stream'],frames=[100],
                      binaries={'sample.exe':'old','rt64lib.dll':'first'},
                      files={'display-1-100.ppm':'ref','pose-stream-1-100.ppm':'wrong'})
        current = dict(before,revision='b',client_revision='b',
                       binaries={'sample.exe':'new','rt64lib.dll':'second'})
        result = check_replay.compare(before,current)
        self.assertFalse(result['passed'])
        self.assertEqual(result['divergent'],['pose-stream-1-100.ppm'])
        current['files'] = {name:'new' for name in before['files']}
        result = check_replay.compare(before,current)
        self.assertFalse(result['passed'])
        self.assertEqual(len(result['changed']),2)
        self.assertEqual(result['divergent'],[])

    def test_export_table_matches_public_loader(self):
        header = 'GetProcAddress(lib.handle, "RT64_DrawDevice");'
        row = '    31 1E 00071234 RT64_DrawDevice = RT64_DrawDevice\n'
        self.assertEqual(check_abi.public_exports(row+' 32 1F 00045000 External\n',header),
                         {'RT64_DrawDevice':31})
        for table in ('',row+row,row.replace('Draw','Create'),row+' 32 1F 00045000 RT64_Test\n'):
            with self.assertRaises(ValueError):
                check_abi.public_exports(table,header)

    def test_interface_changes_fail_independently(self):
        baseline = dict(header='a',layout=['T sizeof=4 alignof=4'],exports={'RT64_DrawDevice':31})
        self.assertTrue(all(check_abi.compare(baseline,baseline).values()))
        for key,value in dict(header='b',layout=['T sizeof=4 alignof=2'],exports={'RT64_DrawDevice':30}).items():
            result = check_abi.compare(baseline,dict(baseline,**{key:value}))
            self.assertEqual([k for k,ok in result.items() if not ok],[key])

    def test_capture_only_and_local_reference(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for args in (['--client-run','old'], ['--reference-run','../old'],
                         ['--client-run','old','--reference-run','old','--capture-every','1']):
                with self.assertRaises(SystemExit):
                    run.parse(BASE+args)
        with self.assertRaises(ValueError):
            run.prior_build('../other')

    def test_baseline_requires_matching_source_and_binaries(self):
        with tempfile.TemporaryDirectory(dir=run.ROOT/'build') as d, patch.object(run,'ROOT',Path(d)):
            tree = Path(d)/'build'/('rt64-'+'a'*16)
            directory = tree/'bin/Release'
            directory.mkdir(parents=True)
            (directory/'sample.exe').write_bytes(b'old-client')
            (directory/'rt64lib.dll').write_bytes(b'old-library')
            manifest = Path(d)/'runs/old/manifest.json'
            manifest.parent.mkdir(parents=True)
            data = dict(kind='measured',scene='RT64 Sample',revision='a'*64,binaries=run.binary_ids(directory))
            manifest.write_text(json.dumps(data))
            with patch.object(run,'verify',return_value=(tree,dict(revision='a'*64))):
                self.assertEqual(run.prior_build('old')[0],tree)
                for key,value in [('kind','synthetic'),('revision','a'*63+'b'),('scene','host')]:
                    manifest.write_text(json.dumps(dict(data,**{key:value})))
                    with self.assertRaises(ValueError):
                        run.prior_build('old')
                manifest.write_text(json.dumps(data))
                (directory/'rt64lib.dll').write_bytes(b'replaced')
                with self.assertRaises(ValueError):
                    run.prior_build('old')

    def test_mixed_client_keeps_both_trees_intact_after_failure(self):
        args = run.parse(BASE+['--client-run','old','--capture-every','1'])
        with tempfile.TemporaryDirectory(dir=run.ROOT/'build') as d, patch.object(run,'ROOT',Path(d)):
            paths = [Path(d)/'build'/name for name in ('old','new')]
            for tree in paths:
                directory = tree/'bin/Release'
                (directory/'res').mkdir(parents=True)
                for file in ('sample.exe','rt64lib.dll','res/texture'):
                    (directory/file).write_text(tree.name)
            with (patch.object(run,'verify',return_value=(paths[1],dict(revision='new'))),
                  patch.object(run,'prior_build',return_value=(paths[0],dict(revision='old')))):
                with self.assertRaisesRegex(RuntimeError,'interrupted'):
                    with run.replay_build(args) as (mixed,revision,client):
                        self.assertEqual((revision,client),('new','old'))
                        self.assertEqual((mixed/'sample.exe').read_text(),'old')
                        self.assertEqual((mixed/'rt64lib.dll').read_text(),'new')
                        self.assertEqual((mixed/'res/texture').read_text(),'new')
                        raise RuntimeError('interrupted')
                self.assertFalse(mixed.exists())
                for tree in paths:
                    self.assertEqual((tree/'bin/Release/rt64lib.dll').read_text(),tree.name)
                    self.assertEqual((tree/'bin/Release/sample.exe').read_text(),tree.name)
