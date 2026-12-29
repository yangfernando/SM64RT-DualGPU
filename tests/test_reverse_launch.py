import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.host import live


DISPLAY = '00000000-00000001'
SECOND = '00000000-00000003'
ALIAS = '00000000-00000008'
IDS = {DISPLAY: '2', SECOND: '5', ALIAS: '7'}
PCI = {DISPLAY: '01:00.0', SECOND: '03:00.0', ALIAS: '01:00.0'}


def inventory():
    # A second LUID for the display card shares the same physical bus.
    table = 'index,luid,primary_display,device8_fl12_1_dxr,render_pci\n'
    cards = 'luid,name,render_pci\n'
    for luid in (SECOND, ALIAS, DISPLAY):
        table += f'{IDS[luid]},{luid},{int(luid==DISPLAY)},1,{PCI[luid]}\n'
        cards += f'{luid},fixture gpu,{PCI[luid]}\n'
    return [table, cards]


def probe_output(master, worker):
    header = ('case,mode,master_luid,worker_luid,master_pci,worker_pci,frame,slot,'
              'format,segments,width,height,rows,verified\n')
    return header + ''.join(
        f'720p,verify,{master},{worker},{PCI[master]},{PCI[worker]},{i+4},{i%3},rgba16f,4,1280,720,360,1\n'
        for i in range(4))


class ReverseLaunch(unittest.TestCase):
    def test_only_scripted_dual_captures_accept_reversal(self):
        for args in (['--capture','1'], ['--test','reverse-run'],
                     ['--test','reverse-run','--capture','1','--natural'],
                     ['--test','reverse-run','--capture','1','--single']):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), \
                    patch.object(live,'adapters',side_effect=AssertionError('unexpected adapter query')):
                with self.assertRaises(SystemExit) as rejection:
                    live.main(['--reverse-pair', *args])
                self.assertEqual(rejection.exception.code, 2)

    def test_binding_audit_needs_paired_device_trace(self):
        with patch.object(live,'adapters',side_effect=AssertionError('unexpected GPU access')), \
                contextlib.redirect_stderr(io.StringIO()):
            for args in ([],['--audit-resources'],['--audit-devices'],
                         ['--audit-resources','--audit-devices','--single']):
                with self.subTest(args=args), self.assertRaises(SystemExit):
                    live.main(['--audit-bindings','--test','audit','--capture','1',*args])

    def test_adapter_api_requires_strict_probe_before_inventory(self):
        with patch.object(live.subprocess,'check_output',side_effect=AssertionError('unexpected GPU access')):
            for single, fallback, width in ((True,False,1280), (False,True,1280), (False,False,None)):
                with self.subTest(single=single,fallback=fallback,width=width), self.assertRaises(ValueError):
                    live.adapters(single,fallback,width,reverse_pair=True)

    def test_plan_launch_and_probe_use_the_selected_direction(self):
        capture = ['--width','1280','--ticks','2','--capture','1']
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'runs').mkdir()
            (root/'res').mkdir()
            exe = root/'host_route.exe'
            for f in (exe, root/'rt64lib.dll', root/'res/base.zip'):
                f.write_bytes(b'fixture')
            for name, flags, master, worker in (
                    ('default-run', [], DISPLAY, SECOND),
                    ('default-probe', ['--probe-worker'], DISPLAY, SECOND),
                    ('binding-run', ['--probe-worker','--audit-bindings','--audit-devices',
                                     '--audit-resources'], DISPLAY, SECOND),
                    ('reverse-run', ['--reverse-pair'], SECOND, DISPLAY)):
                folder = root/'runs'/name
                results = [subprocess.CompletedProcess([],0)]
                if flags:
                    results.insert(0,subprocess.CompletedProcess([],0,stdout=probe_output(master,worker),stderr=''))
                with self.subTest(name=name), patch.object(live,'ROOT',root), \
                        patch.object(live.subprocess,'check_output',side_effect=inventory()), \
                        patch.object(live,'stage_bridge',return_value=exe) as stage, \
                        patch.object(live.subprocess,'run',side_effect=results) as run, \
                        contextlib.redirect_stdout(io.StringIO()):
                    live.main(['--test',name,*capture,*flags])
                    stage.assert_called_once_with(False, live=True, route=True)
                    plan = json.loads((folder/'plan.json').read_text())
                    self.assertIs(plan['fallback'],False)
                    self.assertIs(plan['options']['single'],False)
                    self.assertIs(plan['options']['reverse_pair'],master==SECOND)
                    self.assertIs(plan['options']['probe_worker'],bool(flags))
                    self.assertEqual(plan['adapter_pci'],dict(master=PCI[master],worker=PCI[worker]))
                    self.assertEqual((plan['experiment']['MASTER'],plan['experiment']['WORKER']),(master,worker))
                    self.assertEqual(run.call_count,1+bool(flags))
                    game = run.call_args_list[-1]
                    env = game.kwargs['env']
                    if '--audit-bindings' in flags:
                        self.assertEqual(env['HOST_BINDING_TRACE'],str(folder/'bindings.csv'))
                        self.assertEqual(env['SM64RT_AUDIT_SLOTS'],'1')
                        self.assertEqual(plan['binding_trace_version'],2)
                    else:
                        self.assertNotIn('HOST_BINDING_TRACE',env)
                        self.assertNotIn('SM64RT_AUDIT_SLOTS',env)
                        self.assertNotIn('binding_trace_version',plan)
                    self.assertEqual((env['SM64RT_MASTER'],env['SM64RT_WORKER']),(master,worker))
                    self.assertEqual(env['HOST_LOCKSTEP'],'1')
                    command = game.args[0]
                    self.assertEqual(command[0],exe)
                    self.assertEqual(command[command.index('--savepath')+1],folder.as_posix())
                    if flags:
                        command = run.call_args_list[0].args[0]
                        self.assertEqual(command[0].name,'transfer_bench.exe')
                        self.assertEqual(command[command.index('--master')+1],IDS[master])
                        self.assertEqual(command[command.index('--worker')+1],IDS[worker])
                        self.assertEqual(plan['worker_probe'],dict(ok=True,case='720p',frames=4,segments=4,
                                                                 master=master,worker=worker))
                    else:
                        self.assertIsNone(plan['worker_probe'])

    def test_reverse_probe_failure_stops_before_game_launch(self):
        for result in (subprocess.CompletedProcess([],5,stdout='',stderr='failure'),
                       subprocess.CompletedProcess([],0,stdout=probe_output(DISPLAY,SECOND),stderr='')):
            with self.subTest(returncode=result.returncode), tempfile.TemporaryDirectory() as temp, \
                    patch.object(live,'ROOT',Path(temp)), \
                    patch.object(live.subprocess,'check_output',side_effect=inventory()), \
                    patch.object(live.subprocess,'run',return_value=result) as process, \
                    patch.object(live,'stage_bridge') as stage:
                with self.assertRaisesRegex(RuntimeError,'Dual GPU preflight failed'):
                    live.main(['--test','reject-run','--width','1280','--capture','1','--ticks','2','--reverse-pair'])
                process.assert_called_once()
                stage.assert_not_called()
                self.assertFalse((Path(temp)/'runs/reject-run').exists())
