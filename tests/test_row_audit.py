"""Synthetic transport errors must be attributed to the right stage."""
import json
from pathlib import Path
import tempfile
import unittest

from tools.dev import row_audit, run


class AuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        args = run.parse(['fixture','--master','00000000-00000001','--worker','00000000-00000002',
                          '--width','64','--height','64','--warmup','0','--frames','1',
                          '--split-pass','gi','--modes','stream','--capture-every','1',
                          '--capture-splits','50','--audit-rows'])
        self.plan = dict(kind='plan',arguments=vars(args),jobs=run.plan(args))
        self.plan['adapter_pci'] = dict(master='01:00.0',worker='03:00.0')
        (self.folder/'adapters.csv').write_text('luid,name,device8_fl12_1,dxr_tier,render_pci\n'
                                               '00000000-00000001,A,yes,1.2,01:00.0\n'
                                               '00000000-00000002,B,yes,1.2,03:00.0\n')
        self.save_plan()
        self.log = self.folder/'stream-1.passes.csv'
        self.log.write_text('frame,split_y,worker_rows,tail_rows\n0,50,14,2\n')
        for side in ('master','worker'):
            for name,size in [('id.r32s',4),('depth.r32f',4),('normal.rgba16f',8)]:
                self.path(f'-{side}-{name}').write_bytes(bytes(size*14*64))
        self.prefix = b'p'*512*12
        self.last = b'l'*512*2
        self.path('-prefix.rgba16f').write_bytes(self.prefix)
        self.path('-last.rgba16f').write_bytes(self.last)
        self.path('-import.rgba16f').write_bytes(self.prefix+self.last)
        self.path('.rgba16f').write_bytes(bytes(512*50)+self.prefix+self.last)

    def save_plan(self):
        (self.folder/'plan.json').write_text(json.dumps(self.plan))

    def path(self,suffix):
        return self.folder/('stream-1-0'+suffix)

    def test_equal(self):
        result = row_audit.report(self.folder)
        self.assertTrue(result['bitwise_equal'])
        self.assertEqual(result['worker_pixels'],896)

    def test_position_low_byte_and_missing_snapshot(self):
        self.plan['arguments']['audit_positions'] = True
        self.plan['jobs'][-1][-1]['AUDIT_POSITIONS'] = 1
        self.save_plan()
        data = bytearray(64*14*16)
        self.path('-master-position.rgba32f').write_bytes(data)
        with self.assertRaises(FileNotFoundError):
            row_audit.report(self.folder)
        data[(64+5)*16+8] = 1
        self.path('-worker-position.rgba32f').write_bytes(data)
        report = row_audit.report(self.folder)
        self.assertFalse(report['bitwise_equal'])
        self.assertEqual(report['frames'][0]['first_mismatch']['position'],dict(x=5,y=51,byte=8))

    def test_tail_and_primary(self):
        self.path('-last.rgba16f').write_bytes(b'x'+self.last[1:])
        self.path('-worker-depth.r32f').write_bytes(bytes(64*14*4-1)+b'x')
        result = row_audit.report(self.folder)
        self.assertFalse(result['bitwise_equal'])
        changes = result['frames'][0]['first_mismatch']
        self.assertEqual(changes['transport'],dict(x=0,y=62,byte=0))
        self.assertEqual(changes['depth'],dict(x=63,y=63,byte=3))
        self.assertIsNone(changes['merge'])

    def test_wrong_merge_offset(self):
        self.path('.rgba16f').write_bytes(bytes(512*49)+self.prefix+self.last+bytes(512))
        changes = row_audit.report(self.folder)['frames'][0]['first_mismatch']
        self.assertEqual(changes['merge']['y'],61)
        self.assertIsNone(changes['transport'])

    def test_sizes(self):
        for size in (1023,1025):
            self.path('-last.rgba16f').write_bytes(bytes(size))
            with self.assertRaisesRegex(ValueError,'1024 bytes'):
                row_audit.report(self.folder)

    def test_log(self):
        for row in ('0,49,15,3','0,50,14,1','1,50,14,2',''):
            self.log.write_text('frame,split_y,worker_rows,tail_rows\n'+row)
            with self.assertRaises(ValueError):
                row_audit.report(self.folder)

    def test_stale_pci(self):
        self.plan['adapter_pci']['worker']='01:00.0'
        self.save_plan()
        with self.assertRaisesRegex(ValueError,'PCI'):
            row_audit.report(self.folder)

    def test_bad_job(self):
        self.plan['jobs'][-1] = ['../fake','stream',self.plan['jobs'][-1][2]]
        self.save_plan()
        with self.assertRaises(ValueError):
            row_audit.report(self.folder)
