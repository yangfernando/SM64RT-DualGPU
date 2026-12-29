import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.host import diagnostics, live, check_live


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        (self.folder/'exit.txt').write_text('0')
        (self.folder/'out.log').write_text('Normal output\n')
        self.err = self.folder/'err.log'
        self.err.write_text("unknown texture format: `gfx/example`, skipping\n"*2)

    def test_texture_skips_separate_from_faults(self):
        result = diagnostics.scan(self.folder)
        self.assertTrue(result['ok'])
        self.assertEqual((result['texture_skips'],result['unique_texture_skips']),(2,1))

    def test_device_removal_or_timeout_despite_zero_exit(self):
        self.err.write_text('Draw failed: DIRECT queue wait failed or timed out\n'
                            'master frame 3 device status 00000000\n'
                            'worker frame 3 device status 887A0005\n'
                            'DRED list 17/21 next op 6\nDRED fault address 0\n')
        result = diagnostics.scan(self.folder)
        self.assertFalse(result['ok'])
        self.assertEqual(result['failures'],dict(draw=1,timeout=1,device=1,dred=2))
        self.assertEqual(result['first']['device'],dict(file='err.log',line=3))

    def test_failed_texture_import_is_not_a_precache_skip(self):
        for line in ('could not load texture: missing.png','NULL texture: tile 0',
                     'stb_image was unable to load the texture file.'):
            self.err.write_text(line)
            result = diagnostics.scan(self.folder)
            self.assertFalse(result['ok'])
            self.assertEqual(result['failures'],{'texture':1})

    def test_log_markers_and_missing_evidence(self):
        for message in ['D3D12 ERROR', 'DXGI_ERROR_DEVICE_HUNG', 'unhandled exception',
                        'unexpected warning', 'assertion failed', 'out of memory']:
            with self.subTest(message=message):
                self.err.write_text(message)
                self.assertFalse(diagnostics.scan(self.folder)['ok'])
        self.err.unlink()
        self.assertEqual(diagnostics.scan(self.folder)['missing'],['err.log'])
        self.err.write_text('')
        (self.folder/'exit.txt').write_text('3')
        self.assertFalse(diagnostics.scan(self.folder)['ok'])
        (self.folder/'exit.txt').write_text('')
        self.assertIn('exit.txt',diagnostics.scan(self.folder)['missing'])
        (self.folder/'exit.txt').unlink()
        self.assertFalse(diagnostics.scan(self.folder)['ok'])

    def test_health_settings_and_legacy_plan(self):
        opts = dict(test='test-health',audit_health=True,realtime=True)
        self.assertFalse(diagnostics.enabled({},{}))
        self.assertTrue(diagnostics.enabled(opts,dict(AUDIT_HEALTH=1)))
        for flag in [{},dict(AUDIT_HEALTH=True),dict(AUDIT_HEALTH=0)]:
            with self.assertRaises(ValueError):
                diagnostics.enabled(opts,flag)
        for bad in [dict(natural=True),dict(target=60),dict(realtime=False),dict(capture=1),
                    dict(fixed_work=True),dict(test=None)]:
            with self.assertRaises(ValueError):
                diagnostics.enabled(opts|bad,dict(AUDIT_HEALTH=1))

    def test_cannot_enable_in_play_or_performance_runs(self):
        for args in [[],['--realtime'],['--test','bad','--fixed-work'],['--test','bad','--capture','1'],
                     ['--test','bad','--realtime','--natural']]:
            with (patch.object(live,'adapters') as probe,
                  contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit)):
                live.main(args+['--audit-health'])
            probe.assert_not_called()

    def test_gap_resets_and_room_reentry(self):
        rows,gpu = [],[]
        for i,(tick,reset) in enumerate([(7,1),(7,0),(9,0),(12,1),(16,1),(17,1),(18,1)]):
            key = str(8+i)
            rows.append(dict(frame=i+int(i==6),key=key,tick=tick,level=6,area=1,reset=str(reset)))
            gpu.append(dict(key=key,temporal=str(1-reset),keep_split=str(int(i==3))))
        first,second = check_live.history_cadence(rows,gpu)
        self.assertEqual(first['steps'],{'0':1,'2':1,'3':1,'4':1,'1':1})
        self.assertEqual(first['gap_resets'],2)
        self.assertEqual(first['retained_splits'],1)
        self.assertEqual(first['other_resets'],1)
        self.assertEqual(first['temporal_frames'],2)
        self.assertEqual(first['longest_without_temporal'],3)
        self.assertEqual(second['frames'],1)
        self.assertEqual(second['gap_resets'],0)
        rows[3]['reset']='0'
        with self.assertRaisesRegex(ValueError,'invalid tick gap'):
            check_live.history_cadence(rows,gpu)
