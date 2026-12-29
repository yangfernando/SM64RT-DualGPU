import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest


EXE = Path(__file__).resolve().parents[1]/'build/filter_diff.exe'


@unittest.skipUnless(EXE.is_file(), 'Run tools/dev/test.cmd to build filter_diff.exe')
class FilterDiff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root/'maps'
        self.args = [EXE,'3','1',self.root/'s',self.root/'d',self.target]
        for base in ('s','s-filtered','d','d-filtered'):
            (self.root/(base+'.rgba16f')).write_bytes(bytes(24))

    def test_numeric_maps_and_alpha(self):
        pixel = struct.pack('<4e',0,0,1/32,8)
        (self.root/'d.rgba16f').write_bytes(bytes(8)+pixel+bytes(8))
        (self.root/'d-filtered.rgba16f').write_bytes(
            struct.pack('<4e',0,0,0,8)+bytes(8)+struct.pack('<4e',1,0,0,0))
        data = json.loads(subprocess.check_output(self.args))
        self.assertEqual(data['pixels'],3)
        self.assertAlmostEqual(data['before']['rgb_rmse'],1/96)
        self.assertEqual(data['before']['changed'],1)
        self.assertEqual(data['after']['changed'],1)
        self.assertEqual(data['dual_filter_change']['changed'],2)
        for label,values in [('before',[0,128,0]),('after',[0,0,255]),('dual_filter_change',[0,128,255])]:
            self.assertEqual((self.target/(label+'.pgm')).read_bytes(),b'P5\n3 1\n255\n'+bytes(values))
        self.assertNotEqual(subprocess.run(self.args,capture_output=True).returncode,0)

    def test_rejects_bad_buffers_before_writing(self):
        for invalid in [bytes(22),bytes(25),struct.pack('<e',float('inf'))+bytes(22)]:
            (self.root/'s-filtered.rgba16f').write_bytes(invalid)
            self.assertNotEqual(subprocess.run(self.args,capture_output=True).returncode,0)
            self.assertFalse(self.target.exists())
