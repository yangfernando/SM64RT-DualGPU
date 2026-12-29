import contextlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from tools.validation import half_diff


class HalfDiff(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)/'sample-run'
        self.folder.mkdir()
        self.width,self.height,self.split = 3,40,20
        self.manifest = self.folder/'pose-stream-rgba16f.json'
        self.cfg = dict(kind='synthetic',scene='RT64 Sample',format='rgba16f',revision='fixture',
                        replay='static',settings='test',width=self.width,height=self.height,
                        comparison='pose-stream',frames=[
                            dict(reference=dict(file='display-1-12.rgba16f',frame=12,input_id='input-12'),
                                 candidate=dict(file='pose-stream-1-12.rgba16f',frame=12,input_id='input-12'),
                                 split_y=self.split)])
        self.write_manifest()
        self.write_plan()

    def write_manifest(self):
        self.manifest.write_text(json.dumps(self.cfg),encoding='utf-8')

    def write_plan(self, mode='adaptive'):
        dims = dict(WIDTH=self.width,HEIGHT=self.height)
        plan = dict(jobs=[['display-1','display',dict(dims,MODE='single')],
                          ['pose-stream-1','pose-stream',dict(dims,MODE=mode)]])
        (self.folder/'plan.json').write_text(json.dumps(plan),encoding='utf-8')

    def write_captures(self, ref=None, candidate=None):
        for role,changes in [('reference',ref or {}),('candidate',candidate or {})]:
            image = bytearray(self.width*self.height*8)
            for (x,y,channel),bits in changes.items():
                struct.pack_into('<H',image,(y*self.width+x)*8+channel*2,bits)
            path = self.folder/self.cfg['frames'][0][role]['file']
            path.write_bytes(image)

    def test_numeric_signed_zero_nonfinite_and_region_counts(self):
        ref = {(0,0,0):0x3c00,(2,20,2):0x8001,(1,0,3):0x7c00,(2,24,3):0xfc00}
        candidate = {(0,0,0):0x3c01,(1,19,1):0x8000,(2,20,2):0x0001,
                     (0,39,3):0x7e02,(1,0,3):0x7c00,(2,24,3):0xfc00}
        self.write_captures(ref,candidate)
        report = half_diff.report(self.manifest)
        self.assertFalse(report['bitwise_equal'])
        frame, = report['frames']
        self.assertEqual((frame['first_changed_y'],frame['last_changed_y']),(0,39))
        self.assertEqual(frame['changed_components'],4)
        self.assertEqual(frame['changed_pixels'],4)
        self.assertEqual(frame['channels']['r']['max_ulp'],1)
        self.assertEqual(frame['channels']['r']['max_abs_error'],2**-10)
        self.assertEqual(frame['channels']['g']['signed_zero_changes'],1)
        self.assertEqual(frame['channels']['g']['numeric_changes'],0)
        self.assertEqual(frame['channels']['b']['max_ulp'],2)
        self.assertEqual(frame['channels']['a']['reference_nonfinite'],2)
        self.assertEqual(frame['channels']['a']['candidate_nonfinite'],3)
        self.assertEqual(frame['channels']['a']['nonfinite_changes'],1)
        for region,count in [('master',2),('worker',2),('seam',2),('first_row',1),('last_row',1)]:
            self.assertEqual(frame['regions'][region],dict(pixels=count,components=count))
        self.assertEqual(frame['samples'][-1]['candidate'],'nan')
        self.assertIsNone(frame['samples'][-1]['ulp'])

    def test_bitwise_equal_skips_decode_but_counts_identical_nonfinite_components(self):
        changes = {(2,39,3):0xff80}
        self.write_captures(changes,changes)
        with patch.object(half_diff,'number',side_effect=AssertionError('equal component decoded')):
            result = half_diff.report(self.manifest)
        self.assertTrue(result['bitwise_equal'])
        channels = result['frames'][0]['channels']
        self.assertEqual(channels['a']['reference_nonfinite'],1)
        self.assertEqual(channels['a']['candidate_nonfinite'],1)
        self.assertEqual(channels['a']['nonfinite_changes'],0)

    def test_block_offsets_preserve_pixel_and_channel(self):
        self.write_captures(candidate={(0,10,1):1,(1,22,2):2})
        with patch.object(half_diff,'CHUNK_BYTES',64), patch.object(half_diff,'BLOCK_BYTES',16):
            report = half_diff.report(self.manifest)['frames'][0]
        self.assertEqual([(v['x'],v['y'],v['channel']) for v in report['samples']],[(0,10,'g'),(1,22,'b')])

    def test_rejects_bad_path_and_invalid_file_length(self):
        self.write_captures()
        path = self.folder/'pose-stream-1-12.rgba16f'
        path.write_bytes(b'\x00')
        with self.assertRaisesRegex(ValueError,'tightly packed RGBA16F bytes'):
            half_diff.report(self.manifest)
        self.cfg['frames'][0]['candidate']['file'] = '../pose-stream-1-12.rgba16f'
        self.write_manifest()
        with self.assertRaises(ValueError):
            half_diff.report(self.manifest)

    def test_checks_job_layout_and_capture_identity(self):
        self.write_captures()
        self.write_plan('stripe')
        with self.assertRaisesRegex(ValueError,'unexpected mode'):
            half_diff.report(self.manifest)
        self.write_plan()
        self.cfg['frames'][0]['candidate']['input_id'] = 'another-input'
        self.write_manifest()
        with self.assertRaisesRegex(ValueError,'unmatched'):
            half_diff.report(self.manifest)
        self.cfg['frames'][0]['candidate']['input_id'] = 'input-12'
        self.cfg['frames'][0]['split_y'] = self.height
        self.write_manifest()
        with self.assertRaisesRegex(ValueError,'split outside'):
            half_diff.report(self.manifest)

    def test_cli_writes_json_with_finite_values(self):
        self.write_captures(candidate={(1,20,1):0x7c00})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            half_diff.main([str(self.manifest)])
        self.assertEqual(json.loads(output.getvalue())['frames'][0]['samples'][0]['candidate'],'inf')


if __name__ == '__main__':
    unittest.main()
