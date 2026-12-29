"""Synthetic CPU fixtures for spatial GI history and ownership changes."""
import json
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HISTORY_DIFF = ROOT/'build/history_diff.exe'
BATCH = (0, 0, 1, 4)
MISS = (.25, .25, .25, 0)
PRIOR = (2, -2, 0, 4)
BLEND = (1, -1, .5, 8)


@unittest.skipUnless(HISTORY_DIFF.is_file(), 'Windows history comparator is not built')
class HistoryDiff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT/'build')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def capture(self, previous, batch, flow, output):
        for name, fmt, values in [('gpu-199.rgba16f', '<4e', previous),
                                  ('gpu-200-prev.rgba16f', '<4e', previous),
                                  ('gpu-200-batch.rgba16f', '<4e', batch),
                                  ('gpu-200-flow.rg16f', '<2e', flow),
                                  ('gpu-200.rgba16f', '<4e', output)]:
            (self.folder/name).write_bytes(b''.join(struct.pack(fmt, *v) for v in values))

    def one(self, previous=PRIOR, batch=BATCH, flow=(0, 0), output=BLEND):
        self.capture([previous], [batch], [flow], [output])

    def audit(self, width=1, height=1, samples=4, old=1, split=0, error=None):
        run = subprocess.run([HISTORY_DIFF, str(width), str(height), str(samples),
                              str(old), str(split), 'gpu-199', 'gpu-200'],
                             cwd=self.folder, capture_output=True, text=True)
        if error is not None:
            self.assertNotEqual(run.returncode, 0)
            self.assertIn(error, run.stderr)
            self.assertFalse(run.stdout)
            return
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertTrue(all(type(v) is int for v in result.values()))
        return result

    def test_reset_requires_exact_hit_weight_across_blocks(self):
        def verify(last):
            (self.folder/'gpu-200.rgba16f').write_bytes(
                struct.pack('<4e',*MISS)*4096+struct.pack('<4e',*last))
            return subprocess.run([HISTORY_DIFF,'4097','1','4','--reset','gpu-200'],
                                  cwd=self.folder,capture_output=True,text=True)
        self.assertEqual(json.loads(verify(BATCH).stdout),dict(pixels=4097,hits=1))
        for bad in (BLEND,(0,0,1,3.5),(math.nan,0,0,0)):
            result = verify(bad)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('pixel 4096:',result.stderr)
            self.assertFalse(result.stdout)

    def test_motion_and_split_changes_are_independent(self):
        # Rows 0..3, two pixels each. The new split moves row 1 to worker.
        # Pixels 0, 3, 4 cross the old split under motion, including pixel 3
        # whose history stays on the worker despite the split change.
        self.capture([PRIOR]*8, [BATCH, MISS, BATCH, BATCH, BATCH, BATCH, MISS, BATCH],
                     [(0, 1.5), (0, 0), (0, 0), (-.75, .5),
                      (.5, -1), (100, 0), (0, 0), (0, 0)],
                     [BLEND, MISS, BLEND, BLEND, BLEND, (0, 0, .99, 4), MISS, BLEND])
        self.assertEqual(self.audit(2, 4, old=2, split=1),
                         dict(pixels=8, hits=6, reused=5, moved_to_worker=2,
                              moved_to_master=0, reused_to_worker=2,
                              reused_to_master=1, motion_crossed=3))

    def test_split_moves_misses_but_only_hits_reuse(self):
        self.capture([PRIOR]*2, [MISS, BATCH], [(0, 0)]*2, [MISS, BLEND])
        self.assertEqual(self.audit(1, 2, old=0, split=2),
                         dict(pixels=2, hits=1, reused=1, moved_to_worker=0,
                              moved_to_master=2, reused_to_worker=0,
                              reused_to_master=1, motion_crossed=0))

    def test_floor_after_pixel_center_and_two_channel_flow(self):
        self.capture([MISS, MISS, PRIOR, MISS], [MISS, BATCH, MISS, MISS],
                     [(0, 0), (-1.5, .5), (0, 0), (0, 0)], [MISS, BLEND, MISS, MISS])
        result = self.audit(2, 2, old=1, split=1)
        self.assertEqual((result['motion_crossed'], result['reused_to_master']), (1, 1))
        for flow in [(-.501, 0), (.5, 0), (0, -.501), (0, .5), (math.nan, 0), (0, math.inf)]:
            with self.subTest(flow=flow):
                self.one(flow=flow)
                self.audit(error='pixel 0: reused with invalid prior')

    def test_history_alpha_cap_and_rounding(self):
        self.one(previous=(2, -2, 0, 64), output=(1.875, -1.875, .0625, 64))
        self.assertEqual(self.audit()['reused'], 1)
        # 4 + 0.003 rounds up to the next half above 4.
        self.one(previous=(2, -2, 0, .003), output=(.001499, -.001499, .99925, 4+2**-8))
        self.assertEqual(self.audit()['reused'], 1)
        self.one(previous=MISS)
        self.audit(error='pixel 0: reused empty history')
        self.one(output=(1, -1, .5, 8+2**-7))
        self.audit(error='pixel 0: output alpha exceeds')
        self.one(output=(0, 0, 1, 3))
        self.audit(error='pixel 0: output alpha lost')
        self.one(batch=(0, 0, 1, 3))
        self.audit(error='pixel 0: batch alpha')
        self.one(batch=MISS, output=(.25, .25, .26, 0))
        self.audit(error='pixel 0: miss changed')

    def test_blend_bounds_for_each_channel_and_negative_rgb(self):
        self.one(output=(.5, -.5, .75, 8))
        self.audit(error='RGB inconsistent with history weight')
        for rgb in [(2.1, -1, .5), (1, -2.1, .5), (1, -1, -.02), (1, -1, 1.01)]:
            with self.subTest(rgb=rgb):
                self.one(output=(*rgb, 8))
                self.audit(error='pixel 0: reused RGB')

    def test_truncation_at_low_contrast_surface(self):
        # 4K run night-history-seq-a, first reused pixel of tick 200.
        self.one(previous=(.221435546875,.296875,.3623046875,8),
                 batch=(.2371826171875,.302001953125,.380859375,8),
                 output=(.2294921875,.29931640625,.371826171875,15.3984375))
        self.assertEqual(self.audit(samples=8)['reused'],1)

    def test_invalid_gi_even_when_history_is_not_used(self):
        for plane in ('previous', 'batch', 'output'):
            for value in [(0, 0, math.nan, 4), (math.inf, 0, 0, 4), (0, 0, 0, -1),
                          (0, 0, 0, 65), (0, 0, 0, math.nan)]:
                with self.subTest(plane=plane, value=value):
                    inputs = dict(output=BATCH)
                    inputs[plane] = value
                    self.one(**inputs)
                    self.audit(error='pixel 0: '+plane)

    def test_cached_history_is_bit_exact_across_blocks(self):
        n = 4097
        self.capture([PRIOR]*n, [BATCH]*n, [(0, 0)]*n, [BLEND]*n)
        self.assertEqual(self.audit(n)['reused_to_worker'], n)
        path = self.folder/'gpu-200-prev.rgba16f'
        with path.open('r+b') as f:
            f.seek(-4, 2)
            f.write(struct.pack('<e', -0.))
        self.audit(n, error='pixel 4096: previous frame differs')

    def test_bad_arguments_missing_and_wrong_sizes(self):
        self.one()
        for path in self.folder.iterdir():
            saved = path.read_bytes()
            for bad in (saved[:-1], saved+b'\0'):
                path.write_bytes(bad)
                self.audit(error='byte count mismatch')
            path.write_bytes(saved)
        for args in [(0,), ('1x',), (1, -1), (1, 1, 0), (1, 1, 33),
                     (1, 1, 4, 2), (1, 1, 4, 1, -1), (1, 1, 4, 0, 2)]:
            self.audit(*args, error='invalid')
        self.audit(2**32-1, 2**32-1, error='overflow')
        (self.folder/'gpu-200-flow.rg16f').unlink()
        self.audit(error='cannot open')
