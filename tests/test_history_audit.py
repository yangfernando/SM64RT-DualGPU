import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.host import check_live as c


class HistoryAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.opts = dict(width=16, gi=8, ticks=6, capture=1, capture_start=1,
                         single=False, test=True, bounces=8, partition='adaptive',
                         audit_history=True)
        self.experiment = dict(DENOISE=1, AUDIT_HISTORY=1)
        self.rows = []
        for tick, split in [(1, 5), (2, 3), (5, 5), (6, 3)]:
            active = tick in (2, 6)
            self.rows.append(dict(key=str(tick*8), split_y=str(split),
                                  temporal=str(int(active)), resolve=str(int(active)),
                                  reset=str(int(not active)), payload_bytes=str(16*(9-split)*8)))
            if active:
                for name, stride in [('batch.rgba16f', 8), ('prev.rgba16f', 8), ('flow.rg16f', 4)]:
                    (self.folder/f'gpu-{tick}-{name}').write_bytes(bytes(144*stride))

    def audit(self, **overrides):
        counts = dict(pixels=144, hits=140, reused=135, moved_to_worker=32, moved_to_master=0,
                      reused_to_worker=30, reused_to_master=1, motion_crossed=4)
        counts.update(overrides)
        result = SimpleNamespace(returncode=0, stdout=json.dumps(counts))
        reset = SimpleNamespace(returncode=0,stdout=json.dumps(dict(pixels=144,hits=140)))
        with patch.object(c.subprocess, 'run', side_effect=lambda args,**kw: reset if '--reset' in args else result):
            return c.audit_history(self.folder, self.rows, self.opts)

    def test_settings(self):
        self.assertFalse(c.check_history_setting({}, {}))
        self.assertTrue(c.check_history_setting(self.opts, self.experiment))
        for bad in [dict(single=True), dict(test=False), dict(natural=True), dict(bounces=0),
                    dict(partition='fixed'), dict(capture=2), dict(capture_start=6),
                    dict(packed_gi=True), dict(audit_history=False)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                c.check_history_setting(self.opts | bad, self.experiment)
        for settings in [{}, dict(AUDIT_HISTORY=True, DENOISE=1), dict(AUDIT_HISTORY=1)]:
            with self.assertRaises(ValueError):
                c.check_history_setting(self.opts, settings)

    def test_reset_after_gap(self):
        report = self.audit()
        self.assertEqual(report['payload_bytes'], 20*16*8)
        self.assertEqual(report['skipped_temporal_ticks'], [1, 5])
        self.assertEqual(report['reset_frames'],[dict(tick=t,pixels=144,hits=140) for t in (1,5)])
        self.assertEqual([p['tick'] for p in report['pairs']], [2, 6])
        self.assertEqual(report['reused'], 270)

    def test_invalid_reset_counts(self):
        for bad in (dict(pixels=143,hits=5),dict(pixels=144,hits=145),dict(pixels=144,hits=True)):
            proc = SimpleNamespace(returncode=0,stdout=json.dumps(bad))
            with patch.object(c.subprocess,'run',return_value=proc),self.assertRaisesRegex(ValueError,'reset counts'):
                c.history_reset(self.folder,16,9,8,1)

    def test_reuse_across_gap(self):
        self.rows.pop(2)
        with self.assertRaisesRegex(ValueError, 'uncaptured gap'):
            self.audit()

    def test_invalid_transfer_size(self):
        self.rows[0]['payload_bytes'] = '513'
        with self.assertRaisesRegex(ValueError, 'transfer size'):
            self.audit()

    def test_merge_uses_current_rows_and_reset_output(self):
        width, height, split = 16, 40, 4
        image = b''.join(bytes([row])*(width*8) for row in range(height))
        imported = self.folder/'gpu-9-import.rgba16f'
        imported.write_bytes(image[split*width*8:])
        batch = self.folder/'gpu-9-batch.rgba16f'
        result = self.folder/'gpu-9.rgba16f'
        batch.write_bytes(image)
        result.write_bytes(bytes(len(image)))
        def verify(temporal):
            return c.check_merged_rows(self.folder,9,width,height,split,temporal)
        self.assertEqual(verify(True),576)
        with self.assertRaisesRegex(ValueError, 'merge mismatch'):
            verify(False)
        result.write_bytes(image)
        self.assertEqual(verify(False),576)
        batch.write_bytes(image[width*8:]+image[:width*8])
        with self.assertRaisesRegex(ValueError, r'Tick 9 merge mismatch at \(0,4\) channel R'):
            verify(True)
        batch.write_bytes(image[:-1]+bytes([0]))
        with self.assertRaisesRegex(ValueError, r'Tick 9 merge mismatch at \(15,39\) channel A'):
            verify(True)
        imported.write_bytes(imported.read_bytes()[8:])
        with self.assertRaisesRegex(ValueError, 'incomplete merge'):
            verify(False)

    def test_invalid_counts(self):
        for bad in [dict(moved_to_worker=31), dict(reused=141), dict(motion_crossed=136),
                    dict(hits=True), dict(reused_to_worker=97)]:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'inconsistent history'):
                self.audit(**bad)

    def test_invalid_files(self):
        (self.folder/'gpu-6-flow.rg16f').write_bytes(bytes(575))
        with self.assertRaisesRegex(ValueError, 'Tick 6 .*flow'):
            self.audit()
        (self.folder/'gpu-5-prev.rgba16f').write_bytes(bytes(1152))
        with self.assertRaisesRegex(ValueError, 'Tick 5 .*prev'):
            self.audit()
