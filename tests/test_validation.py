import csv
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from tools.validation.images import image_report, ppm_header
from tools.validation.cut_windows import windows
from tools.validation.performance import PASS_DURATIONS, PASS_GEOMETRY, READY_TIMES, balance_metrics, compare_mode, performance, regression
from tools.validation.prediction import TIMES, predict, verification_status

ROOT = Path(__file__).resolve().parents[1]


class Scratch(unittest.TestCase):
    def setUp(self):
        build = ROOT / "build"
        build.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=build)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def manifest(self, value, name="manifest.json"):
        path = self.folder / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path


class Performance(Scratch):
    def test_cut_windows(self):
        rounds = [([18.] * 10, [21.] * 10, [10.] * 10), ([23.] * 10, [19.] * 10, [10.] * 10)]
        result = windows(rounds, 300, 100, 10)
        self.assertEqual(result["above_1_8"], 1)
        self.assertEqual(result["pooled_speedup"], 2.)
        self.assertEqual(result["worst"]["frame"], 300)
        self.assertIsNone(windows(rounds, 299, 100, 10))
        self.assertIsNone(windows(rounds, 0, 100, 1))
        self.assertEqual(windows(rounds, 124, 125, 1)["worst"]["frame"], 125)

    def test_strict_baselines_and_cycles(self):
        def mode(a,b,c):
            return dict(rounds=[dict(fps=1000/t,passes=None,cycle_ms=[t*100,t*100]) for t in (a,b,c)])
        report = dict(inputs=dict(display='M'),faster='M',per_adapter=dict(M=mode(20,19,21),W=mode(18,23,20)))
        candidate = mode(10,10,10)
        compare_mode(report,candidate)
        s = candidate['stability']
        self.assertAlmostEqual(s['pooled_speedup'],2.)
        self.assertFalse(s['all_rounds_and_pooled_gt_1_8'])
        self.assertEqual(s['cycles_gt_1_8'],4)
        self.assertEqual(s['cycle_speedups_vs_cycle_fastest'],[1.8,1.8,1.9,1.9,2.,2.])
        candidate = mode(9,9,9)
        compare_mode(report,candidate)
        self.assertTrue(candidate['stability']['all_rounds_and_pooled_gt_1_8'])

    def test_sweep_recovery(self):
        master = [10.]*8
        worker = [10.,7.,9.5,None,10.,9.9,10.,9.]
        sweep = 'sample-v1-sweep250'
        metrics = balance_metrics(master, worker, list(range(8)),124,sweep)
        self.assertEqual(metrics['cuts'],[dict(frame=125,frames_observed=7,recovery_frames=3,
                                               cut_relative_gap=.3,cut_gap_ms=3.)])
        swing = balance_metrics(master,worker,list(range(8)),99,'sample-v1-swing200')
        self.assertEqual(swing['cuts'][0]['frame'],100)
        self.assertAlmostEqual(metrics['within_5_percent'],5/7)
        self.assertEqual(metrics['absolute_gap_ms']['max'],3)
        self.assertEqual(metrics['row_step']['max'],1)
        self.assertIsNone(balance_metrics(master,[None]*8,[0]*8,124,sweep))
        short = balance_metrics(master[:3],worker[:3],[1]*3,124,sweep)
        self.assertIsNone(short['cuts'][0]['recovery_frames'])
        self.assertNotIn('cuts',balance_metrics(master,worker,[1]*8,124,'static'))

    def write_round(self, name, frame_ms, di_ms, branch_times=("", ""), rows=""):
        full = self.folder / name
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text("frame,frame_ms,bvh_ms,primary_ms,trace_ms,post_ms\n"
                        + "".join(f"{i},{frame_ms},2,1,{di_ms + 1},2\n" for i in range(3)), encoding="utf-8")
        timing = {**dict.fromkeys(PASS_DURATIONS, 0), "blas_ms": 1, "tlas_ms": 1, "primary_ms": 1,
                  "di_ms": di_ms, "gi_ms": 1, "post_ms": 2, "present_ms": 1}
        if rows != "":
            timing["merge_ms"] = 1
        keys = ("frame", *PASS_DURATIONS, *PASS_GEOMETRY, *READY_TIMES, "future_column")
        with full.with_suffix(".passes.csv").open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, keys)
            writer.writeheader()
            for i in range(3):
                master, worker = branch_times if i != 2 else (branch_times[0], "")
                writer.writerow(dict(frame=i, **timing, split_y=rows, worker_rows=rows,
                                     master_ready_ms=master, worker_ready_ms=worker, future_column="ignored"))

    def replay(self, prefix, *, scene=None, mode_ms=12, revision="fixture", modes=True):
        cfg = {"kind": "synthetic", "revision": revision, "replay": scene or "deterministic",
               "settings": "fixture", "warmup": 1, "frames": 2, "display": "M", "width": 20, "height": 10,
               "timestamp_basis": "calibrated-qpc-frame-start",
               "adapters": {name: [f"{prefix}/{name}{i}.csv" for i in range(3)] for name in ("M", "W")}}
        for name, per_round in cfg["adapters"].items():
            for i, file in enumerate(per_round):
                self.write_round(file, (24 if name == "M" else 20) + i, 12)
        if modes:
            cfg["modes"] = {"fixed50": [f"{prefix}/fixed50-{i}.csv" for i in range(3)]}
            for i, file in enumerate(cfg["modes"]["fixed50"]):
                self.write_round(file, mode_ms + i, 6, (8, 10), 5)
        return self.manifest(cfg, f"{prefix}.json")

    def test_paired_speedups_and_worst_scene(self):
        a = self.replay("a", scene="sky")
        b = self.replay("b", scene="water", mode_ms=17)
        report = performance([a, b])
        first = report["scenes"][0]
        self.assertEqual(first["faster"], "W")
        mode = first["per_mode"]["fixed50"]
        self.assertAlmostEqual(mode["vs_faster"]["median_speedup"], 21 / 13)
        self.assertAlmostEqual(mode["stability"]["pooled_speedup"], 21 / 13)
        self.assertFalse(mode["stability"]["all_rounds_and_pooled_gt_1_8"])
        self.assertAlmostEqual(mode["vs_display"]["median_speedup"], 25 / 13)
        self.assertAlmostEqual(first["per_adapter"]["M"]["median_di_fraction"], 12 / 25)
        round_one = mode["rounds"][0]["passes"]
        self.assertEqual(round_one["critical_path_added_ms"]["p95"], 3)
        self.assertEqual(round_one["same_frame_ready_pairs"], 1)
        self.assertIsNone(mode["rounds"][0]["premerge_di_efficiency"])
        self.assertEqual(report["worst_scene_by_mode"]["fixed50"]["vs_faster"]["scene"], "water")
        self.assertEqual(report["kind"], "synthetic")

    def test_requires_common_clock_for_cross_gpu_markers(self):
        path = self.replay("a")
        cfg = json.loads(path.read_text())
        del cfg["timestamp_basis"]
        path = self.manifest(cfg)
        with self.assertRaisesRegex(ValueError, "calibrated-qpc-frame-start"):
            performance([path])

    def test_regression_rejects_mismatched_replay_and_reports_changed_revision(self):
        a = self.replay("a")
        b = self.replay("b", mode_ms=14, revision="next")
        result = regression(a, b, 0.05, 0.05)
        self.assertFalse(result["passed"])
        self.assertFalse(result["per_mode"]["fixed50"]["passed"])
        self.assertTrue(result["per_adapter"]["W"]["passed"])
        c = self.replay("c", scene="different")
        with self.assertRaisesRegex(ValueError, "replay"):
            regression(a, c, 0.05, 0.05)

    def transport(self, name="transfer.csv", timing_source="gpu", verify_count=3):
        path = self.folder / name
        keys = ("case", "mode", "load", "frame", "slot", "width", "height", "rows", "format", "segments",
                "payload_bytes", "slot_bytes", "delay_ms", "verified", "source", *TIMES, "gbps", "master_luid", "worker_luid")
        with path.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, keys)
            writer.writeheader()
            data = dict(case="small-half", width=20, height=10, rows=5, format="rgba16f", segments=1,
                        payload_bytes=800, master_luid="M", worker_luid="W")
            for frame in range(4, 4 + verify_count):
                writer.writerow(dict(**data, mode="verify", load="idle", frame=frame, slot=(frame - 1) % 3,
                                     verified=1, delay_ms=20 if frame == 4 else 0))
            for load, values in (("idle", (1, 1, 2)), ("both", (2, 3, 5))):
                for frame, time in enumerate(values, 11):
                    writer.writerow(dict(**data, mode="perf", load=load, frame=frame, slot=(frame - 1) % 3,
                                         source=timing_source, transfer_ms=time, delay_ms=0, copy_out_ms=11,
                                         copy_in_ms=12, wait_ms=13, host_ms=14))
        return path

    def test_gi_uses_indirect_timing(self):
        cfg = json.loads(self.replay("a").read_text())
        cfg["split_pass"] = "gi"
        path = self.manifest(cfg)
        report = predict(path, [self.transport()], [0.5], merge_ms=1, verify_frames=3)
        typical = report["splits"][0]["models"]["typical"]["rounds"][0]
        self.assertEqual(typical["worker_ready_ms"], 6.5)
        self.assertEqual(typical["master_ready_ms"], 20.5)
        self.assertAlmostEqual(report["gi_fraction"]["M"], 1 / 25)
        mode = performance([path])["scenes"][0]["per_mode"]["fixed50"]
        self.assertIn("premerge_gi_efficiency", mode["rounds"][0])

    def test_uses_end_to_end_return_once(self):
        path = self.replay("a")
        report = predict(path, [self.transport()], [0.5], merge_ms=1, verify_frames=3,
                         resource_path="ready", actual_modes=[("fixed50", 0.5)])
        split = report["splits"][0]
        self.assertEqual(split["verification"], "passed")
        models = split["models"]
        self.assertEqual(models["optimistic"]["rounds"][0]["worker_ready_ms"], 10)
        typical = models["typical"]["rounds"][0]
        self.assertEqual(typical["worker_ready_ms"], 12)
        self.assertEqual(typical["master_ready_ms"], 15)
        self.assertEqual(typical["estimated_frame_ms"], 19)
        self.assertEqual(models["conservative"]["rounds"][0]["transfer_ms"], 5)
        self.assertEqual(report["actual_vs_prediction"]["fixed50"]["mean_absolute_error_ms"], 7)
        self.assertEqual(report["decision"], "fixture-only")

    def test_clock_sources_and_incomplete_verification(self):
        path = self.replay("a", modes=False)
        transport = self.transport(timing_source="host", verify_count=2)
        gpu = predict(path, [transport], [0.5], merge_ms=1, verify_frames=3)
        self.assertIsNone(gpu["splits"][0]["models"]["typical"])
        host = predict(path, [transport], [0.5], merge_ms=1, verify_frames=3, timing_source="host")
        self.assertIsNotNone(host["splits"][0]["models"]["typical"])
        self.assertEqual(host["splits"][0]["verification"], "incomplete")
        self.assertEqual(verification_status({"first": {4: (False, 20)}}, 1), "failed")


class Images(Scratch):
    def captures(self, frames, fmt="ppm", width=2, height=36):
        cfg = {"kind": "synthetic", "revision": "fixture", "replay": "clip", "settings": "fixture",
               "format": fmt, "width": width, "height": height, "frames": []}
        if fmt == "rgba16f":
            cfg["peak"] = 1
        for i, (ref, cand) in enumerate(frames):
            frame = i + 55
            entry = {"split_y": height // 2} if height > 1 else {}
            for label, raw in (("reference", ref), ("candidate", cand)):
                name = f"{label}-{frame}.{fmt}"
                (self.folder / name).write_bytes(raw)
                entry[label] = {"file": name, "frame": frame, "input_id": f"input-{frame}"}
            cfg["frames"].append(entry)
        return self.manifest(cfg)

    def test_ppm_header_does_not_skip_binary_whitespace_or_comment_byte(self):
        header = b"P6\n# test\n1 1\n255\r\n"
        self.assertEqual(ppm_header(header + bytes((10, 35, 0))), (1, 1, len(header)))
        with self.assertRaisesRegex(ValueError, "长度"):
            ppm_header(header + bytes(8))

    def test_seam_and_dynamic_residual_with_diff(self):
        header = b"P6\n2 36\n255\n"
        base = bytes([10, 40, 100] * 72)
        test = bytearray(base)
        test[17 * 2 * 3] += 60
        name = self.captures([(header + base, header + base), (header + base, header + test)])
        cfg = json.loads(name.read_text())
        cfg["frames"][0]["split_y"] = 5
        self.manifest(cfg)
        diff_dir = self.folder / "diffs"
        results = image_report(name, diff_dir=diff_dir, max_seam_rmse=1)
        first, changed = results["frames"]
        self.assertEqual(first["full"]["ssim"], 1)
        self.assertIsNone(first["full"]["psnr_db"])
        self.assertEqual(changed["seam"]["above"]["rows"], [2, 18])
        self.assertEqual(changed["seam"]["below"]["rows"], [18, 34])
        self.assertEqual(changed["seam"]["above"]["changed_pixels"], 1)
        self.assertAlmostEqual(changed["full"]["rmse"], 60 / (72 * 3)**0.5)
        self.assertAlmostEqual(changed["temporal"]["full"]["rgb_residual_delta_rmse"], changed["full"]["rmse"])
        self.assertEqual(changed["temporal"]["previous_seam"]["rows"], [0, 21])
        self.assertIn("seam_rmse", changed["failures"])
        self.assertFalse(results["summary"]["passed"])
        diff = (diff_dir / "frame-000056.ppm").read_bytes()
        self.assertEqual(diff[len(header) + 17 * 2 * 3], 60)

    def test_linear_negative_and_alpha_values(self):
        ref = struct.pack("<4e", -0.5, 0.25, 2, 4)
        cand = struct.pack("<4e", -0.25, 0.25, 2, 5)
        manifest = self.captures([(ref, cand)], fmt="rgba16f", width=1, height=1)
        report = image_report(manifest)
        self.assertTrue(report["summary"]["passed"])
        metrics = report["frames"][0]["full"]
        self.assertEqual(metrics["channel_rmse"], {"r": 0.25, "g": 0, "b": 0, "a": 1})
        (self.folder / "candidate-55.rgba16f").write_bytes(struct.pack("<4e", -0.25, 0.25, 2, float("nan")))
        with self.assertRaisesRegex(ValueError, "NaN"):
            image_report(manifest)

    def test_identical_captures_preserve_finite_and_temporal_checks(self):
        invalid = struct.pack("<4e", 1, 0, 0, float("inf"))
        with self.assertRaisesRegex(ValueError, "NaN"):
            image_report(self.captures([(invalid,invalid)], fmt="rgba16f", width=1, height=1))
        black = b"P6\n1 1\n255\n" + bytes(3)
        white = b"P6\n1 1\n255\n" + bytes([255] * 3)
        path = self.captures([(black,white),(black,black),(white,white)],width=1,height=1)
        frames = image_report(path)["frames"]
        self.assertEqual(frames[1]["temporal"]["full"]["rgb_residual_delta_rmse"], 255)
        self.assertEqual(frames[2]["temporal"]["full"]["rgb_residual_delta_rmse"], 0)

    def test_rejects_mismatched_inputs(self):
        frame = b"P6\n1 1\n255\n" + bytes(3)
        manifest = self.captures([(frame, frame)], width=1, height=1)
        cfg = json.loads(manifest.read_text())
        cfg["frames"][0]["candidate"]["input_id"] = "different"
        with self.assertRaisesRegex(ValueError, "不匹配"):
            image_report(self.manifest(cfg))

    def test_cli_writes_report_even_when_quality_gate_fails(self):
        ref = b"P6\n1 1\n255\n" + bytes(3)
        cand = b"P6\n1 1\n255\n" + bytes([255] * 3)
        manifest = self.captures([(ref, cand)], width=1, height=1)
        result = subprocess.run([sys.executable, "-m", "tools.validation", "images", str(manifest)],
                                cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["summary"]["failures"], 1)


if __name__ == "__main__":
    unittest.main()
