"""CPU validation of FP16 capture statistics and DirectXMath round trips."""
import json
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
GI_RANGE = ROOT/'build/gi_range.exe'


class GIRange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not GI_RANGE.is_file():
            raise unittest.SkipTest('Windows GI range tool is not built')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT/'build')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def capture(self, name, *pixels):
        path = self.folder/(name+'.rgba16f')
        path.write_bytes(b''.join(struct.pack('<4e',*pixel) for pixel in pixels))
        return path

    def hits(self, *ids):
        path = self.folder/'firstHit.r32s'
        path.write_bytes(struct.pack(f'<{len(ids)}i',*ids))
        return path

    def audit(self, width, height, *images, status=0):
        run = subprocess.run([GI_RANGE,str(width),str(height),*images],capture_output=True)
        self.assertEqual(run.returncode,status,run.stderr)
        if status==1:
            self.assertTrue(run.stderr)
            self.assertFalse(run.stdout)
            return
        if status==2:
            self.assertIn(b'nonfinite',run.stderr)
        if status==3:
            self.assertIn(b'alpha mismatch',run.stderr)
        return json.loads(run.stdout,parse_constant=lambda value: self.fail(value))

    def test_verify_alpha_signed_ids_and_exact_budget(self):
        ids = self.hits(0,-1,-2**31,2**31-1)
        for spp in (1,3,32):
            image = self.capture('raw',(2,1,1,spp),(0,0,0,0),(0,0,0,-0.),(1,1,1,spp))
            original = self.audit(2,2,image)
            verified = self.audit(2,2,'--verify-alpha',str(spp),image,ids)
            self.assertEqual(verified,dict(original,hits=2,misses=2,alpha_mismatches=0,
                                           first_mismatch_index=None))

    def test_verify_alpha_counts_both_directions_and_tracks_packed_index(self):
        ids = self.hits(0,-1,7,-2)
        image = self.capture('bad',(0,0,0,8),(0,0,0,8),(0,0,0,0),(0,0,0,0))
        result = self.audit(2,2,'--verify-alpha','8',image,ids,status=3)
        self.assertEqual((result['hits'],result['misses']),(2,2))
        self.assertEqual((result['alpha_mismatches'],result['first_mismatch_index']),(2,1))
        result = self.audit(2,2,'--verify-alpha','7',image,ids,status=3)
        self.assertEqual((result['alpha_mismatches'],result['first_mismatch_index']),(3,0))
        # A partial read block after 4096 pixels must keep the original offset.
        image = self.capture('block',*([(0,0,0,1)]*4097))
        ids = self.hits(*([0]*4096),-1)
        result = self.audit(4097,1,'--verify-alpha','1',image,ids,status=3)
        self.assertEqual((result['alpha_mismatches'],result['first_mismatch_index']),(1,4096))

    def test_verify_alpha_prefers_nonfinite_status(self):
        image = self.capture('nan',(0,1,2,math.nan),(math.inf,0,1,0))
        result = self.audit(2,1,'--verify-alpha','1',image,self.hits(-1,-1),status=2)
        self.assertEqual((result['nonfinite_rgb'],result['nonfinite_alpha']),(1,1))
        self.assertEqual((result['alpha_mismatches'],result['first_mismatch_index']),(1,0))

    def test_verify_alpha_rejects_bad_spp_count_and_size(self):
        image = self.capture('raw',(0,0,0,1))
        ids = self.hits(0)
        for spp in ('0','-1','33','1.0','1x','4294967296'):
            self.audit(1,1,'--verify-alpha',spp,image,ids,status=1)
        self.audit(1,1,'--verify-alpha','1',image,status=1)
        self.audit(1,1,'--verify-alpha','1',image,ids,ids,status=1)
        for size in (3,5):
            ids.write_bytes(bytes(size))
            self.audit(1,1,'--verify-alpha','1',image,ids,status=1)
        ids = self.hits(0)
        for size in (7,9):
            image.write_bytes(bytes(size))
            self.audit(1,1,'--verify-alpha','1',image,ids,status=1)

    def test_exact_hdr_and_history(self):
        a = self.capture('first',(0,.5,1,0),(2,4,8,2))
        b = self.capture('second',(1,2,1,-0.),(.25,.125,0,64))
        m = self.audit(2,1,a,b)
        self.assertEqual((m['width'],m['height'],m['files'],m['pixels']),(2,1,2,4))
        self.assertEqual(m['rgb_min'],[0,.125,0])
        self.assertEqual(m['rgb_max'],[2,4,8])
        self.assertEqual((m['above_one_pixels'],m['above_one_rgb']),(2,4))
        self.assertEqual((m['alpha_min'],m['alpha_max']),(0,64))
        self.assertEqual((m['alpha_nonzero'],m['alpha_distinct']),(2,3))
        self.assertEqual(m['r11g11b10_rgb_samples'],12)
        self.assertEqual(m['r11g11b10_rgb_rmse'],0)
        self.assertEqual(m['r11g11b10_rgb_max_abs_error'],0)

    def test_negative_channels_are_counted_before_clamping(self):
        a = self.capture('negative',(-2,-.25,4,1),(0,0,-1,1))
        m = self.audit(1,2,a)
        self.assertEqual(m['rgb_min'],[-2,-.25,-1])
        self.assertEqual((m['negative_pixels'],m['negative_rgb']),(2,3))
        self.assertEqual(m['above_one_pixels'],1)
        self.assertEqual(m['nonfinite_pixels'],0)
        self.assertEqual(m['r11g11b10_rgb_max_abs_error'],2)
        self.assertAlmostEqual(m['r11g11b10_rgb_rmse'],math.sqrt((4+.25**2+1)/6))

    def test_blue_has_one_less_mantissa_bit(self):
        # R and G store this exactly. B rounds the halfway value to 1.
        x = 1+1/64
        m = self.audit(1,1,self.capture('blue',(x,x,x,0)))
        self.assertEqual(m['r11g11b10_rgb_max_abs_error'],1/64)
        self.assertAlmostEqual(m['r11g11b10_rgb_rmse'],1/(64*math.sqrt(3)))

    def test_nonfinite_components_are_reported_but_reject_the_capture(self):
        a = self.capture('bad',(math.nan,math.inf,-math.inf,2),(math.nan,1,0,math.nan))
        m = self.audit(2,1,a,status=2)
        self.assertEqual((m['nonfinite_pixels'],m['nonfinite_rgb'],m['nonfinite_alpha']),(2,4,1))
        self.assertEqual(m['negative_rgb']+m['above_one_rgb'],0)
        self.assertEqual(m['rgb_min'],[None,1,0])
        self.assertEqual((m['alpha_distinct'],m['alpha_nonzero']),(1,1))
        self.assertEqual(m['r11g11b10_rgb_samples'],2)
        self.assertEqual(m['r11g11b10_rgb_rmse'],0)
        m = self.audit(1,1,self.capture('invalid',(math.inf,)*4),status=2)
        self.assertIsNone(m['r11g11b10_rgb_rmse'])
        self.assertIsNone(m['r11g11b10_rgb_max_abs_error'])
        self.assertIsNone(m['alpha_max'])
        self.assertEqual(m['alpha_distinct'],0)

    def test_reject_bad_length_dimensions_and_missing_files(self):
        ok = self.capture('ok',(1,1,1,1))
        bad = self.folder/'bad.rgba16f'
        for n in (0,7,9,16):
            bad.write_bytes(bytes(n))
            self.audit(1,1,ok,bad,status=1)
        for w,h in ((0,1),(1,-1),('1x',1),(2**32-1,2**32-1)):
            self.audit(w,h,ok,status=1)
        self.audit(1,1,self.folder/'missing.rgba16f',status=1)
        self.audit(1,1,status=1)
