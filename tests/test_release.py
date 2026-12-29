import json
from pathlib import Path
import tempfile
import unittest

from tools.dev import release


class ReleaseTests(unittest.TestCase):
    def test_path_gi_data(self):
        data=json.loads((release.ROOT/'reports/data/path-gi.json').read_bytes())
        fixed=data['fixed']
        self.assertEqual((fixed['mode'],fixed['settings']['gi'],fixed['bounces']),('fixed_work',8,8))
        windows=[w for pair in fixed['pairs'] for w in pair['windows']]
        self.assertEqual(len(windows),fixed['windows']['count'])
        self.assertEqual(sum(w['speedup']>1.8 for w in windows),fixed['windows']['above_1_8'])
        self.assertEqual(len(fixed['pairs']),3)
        for pair in fixed['pairs']:
            self.assertEqual(pair['single']['active']['frames'],pair['dual']['active']['frames'])
            self.assertAlmostEqual(pair['speedup'],
                pair['single']['active']['duration_s']/pair['dual']['active']['duration_s'])
        real=data['realtime_gi1']
        self.assertEqual(real['mode'],'realtime')
        self.assertEqual(real['binaries'],fixed['binaries'])
        for mode in ('single','dual'):
            self.assertLess(abs(real['pairs'][0][mode]['clock']['hz']-30),.03)
        self.assertEqual(len(data['quality_8']),10)
        self.assertTrue(all(x['gi_rmse']==x['rgb_max']==0 for x in data['quality_8']))
        self.assertTrue(all(x['gi_rmse']>0 for x in data['depth_1_vs_8']))

    def test_only_reviewed_text_paths(self):
        for name in ('../README.md', 'build/a.py', '.git/config', 'runs/plan.json',
                     'src/sm64rt-legacy-renderer/a.h', 'reports/source-data.csv',
                     'tools/host/.env', 'tools/dev/../../x.py', 'tests/input.z64',
                     'docs/a.md:stream', 'tools/host/game.dll', 'tests/fixture.sav'):
            with self.subTest(name=name):
                self.assertFalse(release.allowed(name))

    def test_private_and_binary_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for data in (b'a\0b', b'ghp_' + b'x' * 40, b'C:' + b'/Users/' + b'example/test'):
                (root / 'README.md').write_bytes(data)
                with self.assertRaises(ValueError):
                    release.read_file(root, 'README.md')

    def test_snapshot_inputs_and_benchmark(self):
        files = release.collect(release.ROOT)
        for name in ('tools/host/probe.mk', 'tools/host/play-dual.cmd',
                     'src/renderer/patch_rt64.py', 'tools/host/packages.json'):
            self.assertIn(name, files)
        report = json.loads(files['reports/data/uncapped-4k-gi8.json'])
        self.assertEqual(len(report['pairs']), 3)
        self.assertEqual(sum(len(pair['windows']) for pair in report['pairs']), 84)
        for mode in ('single', 'dual'):
            runs = [pair[mode] for pair in report['pairs']]
            fps = sum(r['active']['frames'] for r in runs) / sum(r['active']['duration_s'] for r in runs)
            self.assertAlmostEqual(fps, report['pooled'][mode]['active']['fps'])
            self.assertTrue(all(r['clock']['missing_updates'] == 0 for r in runs))
        pooled = report['pooled']
        self.assertAlmostEqual(pooled['speedup'], pooled['dual']['active']['fps'] / pooled['single']['active']['fps'])
