import csv
from pathlib import Path
import tempfile
import unittest

from tools.host.run_index import inventory


class RunIndexTest(unittest.TestCase):
    def test_incomplete_failed_stopped_and_valid_are_separate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'build').mkdir()
            for name in ['exit','broken','old','stop','failed','sample']:
                folder=root/'runs'/name
                folder.mkdir(parents=True)
                (folder/'host.txt').write_text('must not be copied')
                (folder/'sm64_save_file.bin').write_bytes(b'save data')
            runs = root/'runs'
            (runs/'exit/plan.json').write_text('{"options":{"realtime":true,"gi":4}}')
            (runs/'exit/exit.txt').write_text('0')
            (runs/'failed/exit.txt').write_text('3221226505')
            (runs/'broken/plan.json').write_text('not json')
            (runs/'old/exit.txt').write_text('')
            (runs/'stop/STOP').touch()
            (runs/'sample/plan.json').write_text('{"jobs":[]}')
            totals=inventory(root,'test-index')
            self.assertEqual(totals['total'],6)
            self.assertEqual(totals['review'],['broken','failed','old'])
            self.assertEqual(totals['states']['stop_recorded'],1)
            dest=root/'build/test-index'
            self.assertEqual(sorted(f.name for f in dest.iterdir()),['runs.csv','summary.json'])
            with (dest/'runs.csv').open(newline='') as file:
                rows={row['run']:row for row in csv.DictReader(file)}
            self.assertEqual(rows['exit']['mode'],'realtime')
            self.assertEqual(rows['sample']['state'],'no_exit_file')
            self.assertEqual(len(rows['exit']['plan_sha256']),64)
            with self.assertRaises(FileExistsError):
                inventory(root,'test-index')
            with self.assertRaises(ValueError):
                inventory(root,'../runs')
