import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/phase0"))
import baseline
import source


class Scratch(unittest.TestCase):
    def setUp(self):
        (ROOT / "build").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "build")
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)


class Metrics(Scratch):
    def setUp(self):
        super().setUp()
        self.csv = self.work / "one.csv"
        self.header = "frame,frame_ms,bvh_ms,primary_ms,trace_ms,post_ms\n"

    def test_end_to_end(self):
        exe = ROOT / "build" / ("frame_fixture.exe" if sys.platform == "win32" else "frame_fixture")
        subprocess.run([str(exe)], check=True, cwd=self.work)
        manifest = self.work / "manifest.json"
        shutil.copyfile(ROOT / "tests/fixture.json", manifest)
        result = baseline.summarize(manifest)
        self.assertEqual(result["faster"], "A")
        self.assertTrue(result["trace_ge_20ms"])
        self.assertEqual(result["inputs"]["kind"], "synthetic")
        self.assertAlmostEqual(result["per_adapter"]["A"]["median_fps"], 1000 / 24)
        self.assertEqual(result["per_adapter"]["B"]["rounds"][0]["frame_percentile_ms"]["p99"], 28)
        self.assertEqual(result["per_adapter"]["A"]["rounds"][1]["mean_ms"]["trace_ms"], 20)

    def test_wall_time_and_percentiles(self):
        self.csv.write_text(self.header + "0,10,1,1,6,2\n1,30,1,1,26,2\n")
        data = baseline.read_run(self.csv, 0, 2)
        self.assertEqual(data["fps"], 50)
        self.assertEqual(data["frame_percentile_ms"], {"p50": 10, "p95": 30, "p99": 30})

    def test_reject_broken_samples(self):
        for row in ["2,10,1,1,6,2", "0,10,1,1,6,2", "1,nan,1,1,6,2",
                    "1,10,1,1,inf,2", "1,10,1,-1,6,2", "1,0,1,1,6,2", "1,10,1,1,6", ""]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.csv.write_text(self.header + "0,10,1,1,6,2\n" + row + "\n")
                baseline.read_run(self.csv, 0, 2)

    def test_reject_repeat(self):
        cfg = json.loads((ROOT / "tests/fixture.json").read_text())
        cfg.update(warmup=0, frames=1)
        cfg["adapters"]["A"] = ["one.csv"] * 3
        self.csv.write_text(self.header + "0,10,1,1,6,2\n")
        manifest = self.work / "manifest.json"
        manifest.write_text(json.dumps(cfg))
        with self.assertRaisesRegex(ValueError, "重复"):
            baseline.summarize(manifest)


class Audit(Scratch):
    def test_lock_and_dirty_tree(self):
        repo = self.work / "fixture"
        (repo / "src").mkdir(parents=True)
        (repo / "src/RT64.sln").touch()
        shader = repo / "src/example.cpp"
        shader.write_text("DispatchRays();\nDispatchRaysIndex();\n")
        def git(*args):
            return source.git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                              "-c", "commit.gpgSign=false", *args)
        git("init", "-q", "-b", "test")
        git("add", "src")
        git("commit", "-qm", "test")
        lock = self.work / "lock.json"
        with patch.multiple(source, ROOT=self.work, SRC=repo, LOCK=lock), patch.object(sys, "argv", ["source.py"]):
            source.main()
            original = lock.read_text()
            self.assertEqual(json.loads(original)["commit"], git("rev-parse", "HEAD"))
            self.assertEqual([x[0] for x in source.hits(repo)], ["dispatch", "coordinates"])
            shader.write_text("DispatchRays();\n")
            with self.assertRaisesRegex(ValueError, "修改"):
                source.main()
            git("commit", "-qam", "changed")
            with self.assertRaisesRegex(ValueError, "不同"):
                source.main()
            self.assertEqual(lock.read_text(), original)


if __name__ == "__main__":
    unittest.main()
