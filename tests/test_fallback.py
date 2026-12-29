import contextlib
from copy import deepcopy
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.host import check_fallback as harness
from tools.host import live


MASTER = '00000000-00000001'
WORKER = '00000000-00000002'
DEVICES = ('index,luid,primary_display,device8_fl12_1_dxr\n'
           f'0,{MASTER},1,1\n2,{WORKER},0,1\n')
BUSES = f'luid,name,render_pci\n{MASTER},device,01:00.0\n{WORKER},device,03:00.0\n'


class FallbackCheck(unittest.TestCase):
    def test_strict_launches_reject_the_injected_failure_before_staging(self):
        for mode in (['--test','strict-test'], ['--require-dual'], ['--test','strict-test','--require-dual']):
            with self.subTest(mode=mode), \
                    patch.object(live.subprocess,'check_output',side_effect=[DEVICES,BUSES]), \
                    patch.object(live,'probe_transfer',side_effect=RuntimeError(harness.FAILURE)) as probe, \
                    patch.object(live,'stage_bridge') as stage, self.assertRaisesRegex(RuntimeError,'preflight failed'):
                try:
                    live.main([*mode,'--probe-worker','--width','1280'])
                finally:
                    probe.assert_called_once()
                    stage.assert_not_called()

    def test_worker_must_reach_the_injected_probe(self):
        only_master = f'luid,name,render_pci\n{MASTER},device,01:00.0\n'
        with patch.object(live.subprocess,'check_output',side_effect=[DEVICES,only_master]), \
                patch.object(live,'stage_bridge') as stage, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'two eligible devices'):
                harness.run('missing-worker',1280,235)
            stage.assert_not_called()

    def test_real_selection_plan_and_game_command_with_mocked_io(self):
        original_probe, original_select = live.probe_transfer, live.adapters
        width, height, ticks = 1280, 720, 233
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'runs').mkdir()
            (root/'res').mkdir()
            exe = root/'host_route.exe'
            for path in (exe,root/'rt64lib.dll',root/'res/base.zip'):
                path.write_bytes(b'fixture')
            folder = root/'runs'/'isolated-fallback'
            def fake_game(args, *, env, **kwargs):
                self.assertEqual(args[0],exe)
                self.assertEqual(args[args.index('--savepath')+1],folder.as_posix())
                self.assertIn('--skip-intro',args)
                self.assertNotIn('SM64RT_WORKER',env)
                self.assertEqual(env['SM64RT_MODE'],'single')
                self.assertEqual(env['SM64RT_MASTER'],MASTER)
                self.assertEqual(env['HOST_TICKS'],str(ticks))
                self.assertEqual(env['HOST_LOCKSTEP'],'1')
                header = f'P6\n{width} {height}\n255\n'.encode('ascii')
                with (folder/f'gpu-{ticks}.ppm').open('wb') as file:
                    file.write(header)
                    file.truncate(len(header)+width*height*3)
                with (folder/f'gpu-{ticks}.rgba16f').open('wb') as file:
                    file.truncate(width*height*8)
                return subprocess.CompletedProcess(args,0)
            checked = (None,[dict(tick=ticks)],[dict(key=ticks*8)],dict(temporal=1))
            with patch.object(live,'ROOT',root), \
                    patch.object(live.subprocess,'check_output',side_effect=[DEVICES,BUSES]), \
                    patch.object(live,'stage_bridge',return_value=exe) as stage, \
                    patch.object(live.subprocess,'run',side_effect=fake_game), \
                    patch.object(harness.check_live,'inspect',return_value=checked) as inspection, \
                    contextlib.redirect_stdout(io.StringIO()):
                result = harness.run(folder.name,width,ticks)
                stage.assert_called_once_with(False,live=True,route=True)
                inspection.assert_called_once_with(folder,allow_test_fallback=True,include_report=True)
            self.assertIs(live.probe_transfer,original_probe)
            self.assertIs(live.adapters,original_select)
            self.assertEqual(result,json.loads((folder/'fallback-check.json').read_text()))
            self.assertEqual(result['attempted_worker'],WORKER)
            self.assertIs(result['simulated'],True)
            self.assertIsNone(result['active_worker'])
            plan = json.loads((folder/'plan.json').read_text())
            for section,key,bad in [('options','require_dual',True),('worker_probe','worker',MASTER),
                                    ('worker_probe','reason','real failure'),('experiment','WORKER',WORKER),
                                    ('adapter_pci','worker','03:00.0')]:
                damaged = deepcopy(plan)
                damaged[section][key] = bad
                with self.subTest(field=key), self.assertRaises(ValueError):
                    harness.verify_plan(damaged,folder.name,width,ticks,MASTER,WORKER)
