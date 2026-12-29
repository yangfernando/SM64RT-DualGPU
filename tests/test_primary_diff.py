"""CPU-only checks of packed Primary ID, depth and normal capture pairs."""
import json
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PRIMARY_DIFF = ROOT/'build/primary_diff.exe'


@unittest.skipUnless(PRIMARY_DIFF.is_file(),'Windows Primary comparator is not built')
class PrimaryDiff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT/'build')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def capture(self,name,pixels):
        base = self.folder/name
        for i,(suffix,fmt) in enumerate([('-id.r32s','<i'),('-depth.r32f','<f'),
                                         ('-normal.rgba16f','<4e')]):
            data = b''.join(struct.pack(fmt,*(p[i] if i==2 else (p[i],))) for p in pixels)
            (self.folder/(name+suffix)).write_bytes(data)
        return base

    def audit(self,width,rows,*bases,status=0):
        run = subprocess.run([PRIMARY_DIFF,str(width),str(rows),*bases],capture_output=True)
        self.assertEqual(run.returncode,status,(run.stderr,run.stdout))
        if status==1:
            self.assertTrue(run.stderr)
            self.assertFalse(run.stdout)
            return
        return json.loads(run.stdout,parse_constant=lambda value: self.fail(value))

    def test_coverage_requires_correct_pixel_and_valid_history(self):
        samples = [(1,1,(0,1,0,0)),(-1,1,(0,0,0,0))]*2
        bases = [self.capture(side,samples) for side in ('left','right')]
        path = self.folder/'gi.rgba16f'
        for alpha,expected in [([8,0,16,0],0),([0,8,16,0],2),([8,0,math.nan,0],1),
                               ([8,0,65,0],1),([8,-1,64,0],1)]:
            path.write_bytes(b''.join(struct.pack('<4e',0,0,0,v) for v in alpha))
            result = self.audit(2,2,*bases,path,status=3 if expected else 0)
            self.assertEqual(result['mask_mismatches'],expected)
            self.assertEqual(result['upper_hits'],1)
        path.write_bytes(b'')
        self.audit(2,2,*bases,path,status=1)

    def test_slot_hits_and_identical_invalid_ids(self):
        samples = [(i,1,(0,1,0,0)) for i in (-1,0,2,2)]
        bases = [self.capture(side,samples) for side in ('left','right')]
        self.assertEqual(self.audit(2,2,*bases,'--slots','3')['slot_hits'],[1,0,2])
        self.audit(2,2,*bases,'--slots','2',status=1)
        self.audit(2,2,*bases,'--slots','0',status=1)
        samples[0] = (-2,1,(0,1,0,0))
        bases = [self.capture(side,samples) for side in ('left','right')]
        self.audit(2,2,*bases,'--slots','3',status=1)

    def test_exact_signed_ids_and_all_channels(self):
        pixels = [(0,.25,(1,0,0,.125)),(-1,-.5,(0,0,0,0)),
                  (2**31-1,2,(0,1,-1,1)),(-2**31,0,(-1,0,1,-.25))]
        m = self.audit(2,2,self.capture('master',pixels),self.capture('worker',pixels))
        self.assertEqual(m,dict(width=2,rows=2,pixels=4,hits=2,misses=2,
                               id_mismatches=0,depth_mismatches=0,normal_mismatches=0,
                               nonfinite_pixels=0,first_mismatch_index=None,
                               max_depth_abs=0,max_normal_abs=0))

    def test_count_pixels_including_misses_and_fourth_normal_channel(self):
        master = [(4,1,(0,1,0,0)),(-1,.5,(0,0,0,0)),(2,3,(1,0,0,1)),(-4,1,(1,0,0,1))]
        worker = [master[0],(9,1,(-1,1,0,0)),(2,3,(1,0,0,-1)),(-1,-2,master[3][2])]
        m = self.audit(2,2,self.capture('m',master),self.capture('w',worker),status=3)
        self.assertEqual((m['hits'],m['misses']),(2,2))
        self.assertEqual((m['id_mismatches'],m['depth_mismatches'],m['normal_mismatches']),(2,2,2))
        self.assertEqual(m['nonfinite_pixels'],0)
        self.assertEqual(m['first_mismatch_index'],1)
        self.assertEqual((m['max_depth_abs'],m['max_normal_abs']),(3,2))

    def test_signed_zero_is_a_bit_mismatch_without_numeric_error(self):
        a = self.capture('a',[(0,0,(0,0,0,0))])
        b = self.capture('b',[(0,-0.,(0,-0.,0,0))])
        m = self.audit(1,1,a,b,status=3)
        self.assertEqual(m['first_mismatch_index'],0)
        self.assertEqual((m['depth_mismatches'],m['normal_mismatches']),(1,1))
        self.assertEqual((m['max_depth_abs'],m['max_normal_abs']),(0,0))

    def test_nonfinite_precedes_mismatch_and_other_lanes_still_contribute(self):
        a = self.capture('a',[(0,math.nan,(math.inf,0,1,0)),(1,4,(0,0,0,0))])
        b = self.capture('b',[(0,math.nan,(math.inf,0,1,0)),(2,1,(1,0,-.5,-math.inf))])
        m = self.audit(2,1,a,b,status=2)
        self.assertEqual(m['nonfinite_pixels'],2)
        self.assertEqual(m['first_mismatch_index'],0)
        self.assertEqual((m['id_mismatches'],m['depth_mismatches'],m['normal_mismatches']),(1,1,1))
        self.assertEqual((m['max_depth_abs'],m['max_normal_abs']),(3,1))

    def test_identical_nonfinite_is_still_invalid(self):
        pixel = [(-1,math.inf,(math.nan,)*4)]
        m = self.audit(1,1,self.capture('a',pixel),self.capture('b',pixel),status=2)
        self.assertEqual(m['nonfinite_pixels'],1)
        self.assertEqual(m['first_mismatch_index'],0)
        self.assertEqual((m['depth_mismatches'],m['normal_mismatches']),(0,0))
        self.assertIsNone(m['max_depth_abs'])
        self.assertIsNone(m['max_normal_abs'])

    def test_index_after_full_block_and_finite_large_depth_delta(self):
        prefix = [(0,1,(1,0,0,0))]*4096
        a = self.capture('a',prefix+[(0,2**127,(1,1,0,0))])
        b = self.capture('b',prefix+[(0,-2**127,(1,1,0,0))])
        m = self.audit(4097,1,a,b,status=3)
        self.assertEqual(m['first_mismatch_index'],4096)
        self.assertEqual(m['depth_mismatches'],1)
        self.assertEqual(m['max_depth_abs'],float(2**128))
        self.assertEqual(m['nonfinite_pixels'],0)

    def test_every_plane_must_have_exact_length_and_dimensions(self):
        p = [(0,1,(0,1,0,0))]
        a,b = self.capture('a',p),self.capture('b',p)
        for path in self.folder.iterdir():
            saved = path.read_bytes()
            for corrupted in (saved[:-1],saved+b'\0'):
                path.write_bytes(corrupted)
                self.audit(1,1,a,b,status=1)
            path.write_bytes(saved)
        for w,h in ((0,1),(1,-1),('1x',1),(2**32-1,2**32-1),(2,1)):
            self.audit(w,h,a,b,status=1)
        self.audit(1,1,a,self.folder/'missing',status=1)
        self.audit(1,1,a,status=1)
