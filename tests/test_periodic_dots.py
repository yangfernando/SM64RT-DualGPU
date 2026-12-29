from contextlib import redirect_stdout
from contextlib import redirect_stderr
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest

from tools.host.periodic_dots import main, scan, scan_sequence


class PeriodicDots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'gpu-1.ppm'

    def write(self, coords):
        data = bytearray([150])*(131*70*3)
        for x,y,g in coords:
            data[3*(131*y+x)+1] = g
        self.path.write_bytes(b'P6\n131 70\n255\n'+data)

    def test_partial_tiles_and_peak_gate(self):
        self.write([(1,2,104),(65,2,104),(129,66,104),(8,21,0)])
        result = scan(self.path)
        self.assertEqual(result['isolated'],4)
        self.assertEqual(result['phases'][0], dict(x=1,y=2,count=3))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.path),'--max-peak','3']),0)
            self.assertEqual(main([str(self.path),'--max-peak','2']),1)

    def test_edges_pairs_and_contrast_threshold(self):
        self.write([(0,2,0),(130,3,0),(5,0,0),(8,69,0),(9,9,0),(10,9,0),(5,5,105)])
        self.assertEqual(scan(self.path)['peak'],0)

    def test_invalid_ppm(self):
        for data in (b'P5\n3 3\n255\n',b'P6\n2 3\n255\n',b'P6\n3 3\n255\n'+bytes(26),
                     b'P6\n3 3\n255\n'+bytes(28),b'P6\n3 3\n65535\n'+bytes(27)):
            self.path.write_bytes(data)
            with self.assertRaises(ValueError):
                scan(self.path)


class PeriodicSequence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)/'synthetic-run'
        self.folder.mkdir()
        self.plan = dict(options=dict(capture=1,capture_start=3,ticks=5,width=131),
                         experiment=dict(WIDTH=131,HEIGHT=73,CAPTURE_START=3,CAPTURE_EVERY=1))
        self.save_plan()
        self.rows = [dict(tick=t,width=131,height=73,level=16 if t>=3 else 0,area=1 if t>=3 else 0,
                          key=t*8 if t>=3 else 0,reset=int(t<3)) for t in range(1,6)]
        self.save_rows(self.rows)
        self.write(3,[(1,2)])
        self.write(4,[(1,2),(65,2),(129,66)])
        self.write(5,[(1,2),(65,2),(129,66)])

    def save_plan(self):
        (self.folder/'plan.json').write_text(json.dumps(self.plan),encoding='utf-8')

    def save_rows(self, rows):
        with (self.folder/'frames.csv').open('w',encoding='utf-8',newline='') as source:
            writer = csv.DictWriter(source,fieldnames=('tick','level','area','key','reset','width','height'))
            writer.writeheader()
            writer.writerows(rows)

    def write(self, tick, coords, width=131, height=73):
        data = bytearray([150])*(width*height*3)
        for x,y in coords:
            data[3*(width*y+x)+1] = 0
        path = self.folder/f'gpu-{tick}.ppm'
        path.write_bytes(f'P6\n{width} {height}\n255\n'.encode('ascii')+data)

    def test_scans_every_frame_and_preserves_peak_tick(self):
        report = scan_sequence(self.folder)
        self.assertEqual((report['run'],report['level'],report['area']),('synthetic-run',16,1))
        self.assertEqual((report['first_tick'],report['last_tick'],report['frame_count']),(3,5,3))
        self.assertEqual([(r['tick'],r['key'],r['peak']) for r in report['frames']],
                         [(3,24,1),(4,32,3),(5,40,3)])
        self.assertEqual((report['peak'],report['peak_tick'],report['peak_image']),(3,4,'gpu-4.ppm'))

    def test_cli_writes_single_json_even_when_peak_exceeds_threshold(self):
        for limit,code in [('3',0),('2',1)]:
            output = io.StringIO()
            with self.subTest(limit=limit), redirect_stdout(output):
                self.assertEqual(main(['--sequence',str(self.folder),'--max-peak',limit]),code)
            self.assertEqual(len(output.getvalue().splitlines()),1)
            self.assertEqual(json.loads(output.getvalue())['peak'],3)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main([str(self.folder/'gpu-3.ppm'),'--sequence',str(self.folder)])

    def test_rejects_reorders_gaps_resets_and_changes_of_scene(self):
        reordered = [*self.rows[:2],self.rows[3],self.rows[2],self.rows[4]]
        for rows,error in [(reordered,'Missing capture tick 3'),
                           ([*self.rows[:3],self.rows[4]],'Missing capture tick 4'),
                           (self.rows[:-1],'Missing capture tick 5')]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError,error):
                self.save_rows(rows)
                scan_sequence(self.folder)
        for changes,error in [(dict(reset=1),'resets history'),(dict(key=33),'not an active lockstep'),
                              (dict(key=0),'not an active lockstep'),(dict(level=17),'changes level or area'),
                              (dict(area=2),'changes level or area'),(dict(width=128),'frame resolution')]:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,error):
                self.save_rows([*self.rows[:3],dict(self.rows[3],**changes),self.rows[4]])
                scan_sequence(self.folder)

    def test_rejects_incomplete_missing_or_wrong_size_frame(self):
        self.write(4,[],width=128,height=72)
        with self.assertRaisesRegex(ValueError,'Tick 4 .*resolution'):
            scan_sequence(self.folder)
        self.write(4,[])
        path = self.folder/'gpu-4.ppm'
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError,'Tick 4 .*Unexpected PPM payload size'):
            scan_sequence(self.folder)
        path.unlink()
        with self.assertRaisesRegex(ValueError,'Tick 4 invalid capture'):
            scan_sequence(self.folder)

    def test_rejects_invalid_capture_plan(self):
        self.plan['options']['capture'] = 2
        self.save_plan()
        with self.assertRaisesRegex(ValueError,'requires --capture 1'):
            scan_sequence(self.folder)
        self.plan['options'].update(capture=1,capture_start=5)
        self.save_plan()
        with self.assertRaisesRegex(ValueError,'requires consecutive ticks'):
            scan_sequence(self.folder)
        self.plan['options']['capture_start'] = 3
        self.plan['experiment']['HEIGHT'] = 72
        self.save_plan()
        with self.assertRaisesRegex(ValueError,'experiment settings disagree'):
            scan_sequence(self.folder)
        del self.plan['experiment']['HEIGHT']
        self.save_plan()
        with self.assertRaisesRegex(ValueError,'experiment settings disagree'):
            scan_sequence(self.folder)
