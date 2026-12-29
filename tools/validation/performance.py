"""Three-round replay measurements, mode comparisons, and regressions."""

import csv
import math
from pathlib import Path
from statistics import median

from tools.phase0.baseline import read_run

from .common import distribution, duration, load_manifest, manifest_file, positive_int
from .adapters import verify_sample

PASS_DURATIONS = (
    "blas_ms", "tlas_ms", "primary_ms", "di_ms", "gi_ms", "refraction_ms",
    "reflection_ms", "merge_ms", "post_ms", "present_ms", "wait_ms",
)
PASS_GEOMETRY = ("split_y", "worker_rows")
READY_TIMES = ("master_ready_ms", "worker_ready_ms")
OPTIONAL_TIMES = ("worker_primary_ms", "worker_di_ms", "worker_gi_ms", "pack_ms",
                  "copy_out_ms", "copy_in_ms", "worker_gi_end_ms", "export_begin_ms",
                  "early_export_ms", "early_import_ms")
TIMESTAMP_BASIS = "calibrated-qpc-frame-start"
CAMERA_PERIOD = {"sample-v1-sweep250": 250, "sample-v1-swing200": 200}


def split_row(value, height, context):
    if value == "":
        return None
    rows = int(value)
    if rows < 0 or (height is not None and rows > height):
        raise ValueError(f"{context}: 行数越界")
    return rows


def balance_metrics(master, worker, rows, warmup, replay):
    """Keep missing frames in place so they cannot create a recovery streak."""
    relative = [abs(m-w) / max(m,w) if m and w else None for m,w in zip(master,worker)]
    valid = [g for g in relative if g is not None]
    if not valid:
        return None
    result = {
        "absolute_gap_ms": distribution([abs(m-w) for m,w in zip(master,worker) if m and w]),
        "relative_gap": distribution(valid),
        "within_5_percent": sum(g <= .05 for g in valid) / len(valid),
        "row_step": distribution([abs(y-x) for x,y in zip(rows,rows[1:])
                                  if x is not None and y is not None]),
    }
    if replay in CAMERA_PERIOD:
        interval = CAMERA_PERIOD[replay] // 2
        events = []
        for i in range(len(relative)):
            frame = warmup + i
            if not frame or frame % interval:
                continue
            end = min(i+interval, len(relative))
            delay = next((j-i for j in range(i,end-2)
                          if all(g is not None and g <= .05 for g in relative[j:j+3])), None)
            events.append({"frame": frame, "frames_observed": end-i, "recovery_frames": delay,
                           "cut_relative_gap": relative[i], "cut_gap_ms":
                           abs(master[i]-worker[i]) if relative[i] is not None else None})
        result["cuts"] = events
    return result


def read_passes(path, warmup, count, height, timestamp_basis, replay=None):
    columns = {key: [] for key in (*PASS_DURATIONS, *PASS_GEOMETRY, *READY_TIMES)}
    required = {"frame", *columns}
    with path.open(encoding="utf-8-sig", newline="") as src:
        rows = csv.DictReader(src)
        if not required.issubset(rows.fieldnames or []) or len(set(rows.fieldnames)) != len(rows.fieldnames):
            raise ValueError(f"{path}: 分项 CSV 缺少列或有重复列")
        optional = {key: [] for key in OPTIONAL_TIMES if key in rows.fieldnames}
        total = 0
        for index, row in enumerate(rows):
            context = f"{path} 第 {index} 帧"
            if None in row or None in row.values() or int(row["frame"]) != index:
                raise ValueError(f"{context}: 数据不全或帧号不连续")
            total += 1
            for key in PASS_DURATIONS:
                value = duration(row[key], f"{context} {key}")
                if index >= warmup:
                    columns[key].append(value)
            for key, times in optional.items():
                if row[key] and index >= warmup:
                    times.append(duration(row[key], f"{context} {key}"))
            for key in PASS_GEOMETRY:
                value = split_row(row[key], height, f"{context} {key}")
                if index >= warmup:
                    columns[key].append(value)
            for key in READY_TIMES:
                value = row[key]
                if value and timestamp_basis != TIMESTAMP_BASIS:
                    raise ValueError(f"{context} {key}: 必须声明 {TIMESTAMP_BASIS}")
                if index >= warmup:
                    columns[key].append(duration(value, f"{context} {key}") if value else None)
                elif value:
                    duration(value, f"{context} {key}")
    if total != warmup + count:
        raise ValueError(f"{path}: 分项 CSV 需要 {warmup + count} 帧，实际 {total}")

    joined_times = []
    added_ms = []
    ready_gap_ms = []
    after_gi = []
    if "worker_gi_end_ms" in optional and len(optional["worker_gi_end_ms"]) == count:
        after_gi = [w-end for w,end in zip(columns["worker_ready_ms"],optional["worker_gi_end_ms"])
                    if w and end > 0]
    for master, worker, merge in zip(*(columns[key] for key in (*READY_TIMES, "merge_ms"))):
        if master is not None and worker is not None:
            joined_times.append(max(master, worker))
            added_ms.append(max(0, worker - master) + merge)
            ready_gap_ms.append(master - worker)
    return {
        "pass_ms": {**{key: distribution(columns[key]) for key in PASS_DURATIONS},
                    **{key: distribution(times) for key, times in optional.items()}},
        "split": {key: distribution([value for value in columns[key] if value is not None])
                  for key in PASS_GEOMETRY},
        "ready_ms": {key: distribution([value for value in columns[key] if value is not None])
                     for key in READY_TIMES},
        "same_frame_ready_pairs": len(joined_times),
        "import_after_worker_gi_ms": distribution(after_gi),
        "balance": balance_metrics(columns["master_ready_ms"], columns["worker_ready_ms"],
                                   columns["worker_rows"], warmup, replay),
        "premerge_ms": distribution(joined_times),
        "master_minus_worker_ms": distribution(ready_gap_ms),
        "critical_path_added_ms": distribution(added_ms),
    }


def read_replay(manifest):
    cfg = load_manifest(manifest)
    if cfg.get("split_pass", "di") not in ("di","gi"):
        raise ValueError("Invalid split_pass")
    warmup = positive_int(cfg.get("warmup"), "warmup", minimum=0)
    count = positive_int(cfg.get("frames"), "frames")
    adapters = cfg.get("adapters")
    display = cfg.get("display")
    if not isinstance(adapters, dict) or len(adapters) != 2 or not isinstance(display, str) or display not in adapters:
        raise ValueError(f"{manifest}: 需要两张单卡及有效的显示主卡")
    if any(not key.strip() for key in adapters):
        raise ValueError(f"{manifest}: 设备标识不能为空")
    verify_sample(manifest,cfg)
    modes = cfg.get("modes", {})
    if not isinstance(modes, dict) or any(not mode.strip() for mode in modes):
        raise ValueError(f"{manifest}: modes 应映射模式名到三轮文件")
    if "scene" in cfg and (not isinstance(cfg["scene"], str) or not cfg["scene"].strip()):
        raise ValueError(f"{manifest}: 场景标识无效")
    if {"width", "height"} & cfg.keys():
        for key in ("width", "height"):
            positive_int(cfg.get(key), key)
    timestamp_basis = cfg.get("timestamp_basis")
    if timestamp_basis not in (None, TIMESTAMP_BASIS):
        raise ValueError(f"{manifest}: timestamp_basis 必须是 {TIMESTAMP_BASIS}")
    seen = set()

    def runs(files):
        if not isinstance(files, list) or len(files) != 3:
            raise ValueError(f"{manifest}: 每个设备或模式需要三轮文件")
        rounds = []
        for name in files:
            path = manifest_file(manifest, name)
            pass_path = path.with_suffix(".passes.csv")
            if path in seen or pass_path.resolve() in seen or pass_path.resolve() == path:
                raise ValueError(f"{manifest}: 重复采集文件 {path}")
            seen.add(path)
            stats = read_run(path, warmup, count)
            period = CAMERA_PERIOD.get(cfg["replay"])
            if period and count % period == 0:
                with path.open(encoding="utf-8-sig", newline="") as src:
                    times = [float(r['frame_ms']) for i,r in enumerate(csv.DictReader(src)) if i >= warmup]
                stats['cycle_ms'] = [math.fsum(times[i:i+period]) for i in range(0,count,period)]
            stats["file"] = name
            stats["mean_di_fraction"] = None
            stats["mean_gi_fraction"] = None
            stats["passes"] = None
            if pass_path.exists():
                pass_path = manifest_file(manifest, str(pass_path))
                seen.add(pass_path)
                passes = read_passes(pass_path, warmup, count, cfg.get("height"), timestamp_basis, cfg["replay"])
                stats["passes"] = passes
                stats["mean_di_fraction"] = passes["pass_ms"]["di_ms"]["mean"] / stats["mean_ms"]["frame_ms"]
                stats["mean_gi_fraction"] = passes["pass_ms"]["gi_ms"]["mean"] / stats["mean_ms"]["frame_ms"]
            rounds.append(stats)
        fps = [item["fps"] for item in rounds]
        fractions = [item["mean_di_fraction"] for item in rounds]
        gi_fractions = [item["mean_gi_fraction"] for item in rounds]
        return {
            "median_fps": median(fps),
            "fps_range": [min(fps), max(fps)],
            "median_trace_ms": median(item["mean_ms"]["trace_ms"] for item in rounds),
            "median_di_fraction": median(fractions) if None not in fractions else None,
            "median_gi_fraction": median(gi_fractions) if None not in gi_fractions else None,
            "rounds": rounds,
        }

    per_adapter = {luid: runs(files) for luid, files in adapters.items()}
    faster = max(per_adapter, key=lambda a: (per_adapter[a]["median_fps"], a == display))
    return {"inputs": cfg, "scene": cfg.get("scene", cfg["replay"]), "per_adapter": per_adapter,
            "faster": faster, "trace_ge_20ms": per_adapter[faster]["median_trace_ms"] >= 20,
            "per_mode": {mode: runs(files) for mode, files in modes.items()}}


def acceptance(speedup):
    for threshold, tier in ((1.80, "challenge"), (1.65, "excellent"), (1.45, "effective"), (1.20, "feasible")):
        if speedup >= threshold or math.isclose(speedup, threshold, rel_tol=1e-12):
            return tier
    return "below-target"


def compare_mode(report, mode):
    per_adapter = report["per_adapter"]
    display = report["inputs"]["display"]
    worker = next(luid for luid in per_adapter if luid != display)
    faster = report["faster"]

    def compare_to(luid):
        pairs = list(zip(mode["rounds"], per_adapter[luid]["rounds"]))
        ratios = [run["fps"] / baseline["fps"] for run, baseline in pairs]
        return {"adapter": luid, "round_speedups": ratios, "median_speedup": median(ratios),
                "min_speedup": min(ratios), "max_speedup": max(ratios)}

    mode["vs_faster"] = compare_to(faster)
    mode["vs_display"] = compare_to(display)
    mode["performance_tier"] = acceptance(mode["vs_faster"]["median_speedup"])
    # Stricter than the project's median gate. For each round and each
    # complete camera cycle, choose the shorter of the two single-GPU runs.
    rounds = list(zip(mode["rounds"], per_adapter[display]["rounds"], per_adapter[worker]["rounds"]))
    strict = [dual["fps"]/max(m["fps"],w["fps"]) for dual,m,w in rounds]
    pooled = min(math.fsum(1/r["fps"] for r in a["rounds"]) for a in per_adapter.values()) / math.fsum(
        1/r["fps"] for r in mode["rounds"])
    cycles = [min(m,w)/d for dual,ma,wo in rounds for d,m,w in
              zip(dual.get('cycle_ms',[]),ma.get('cycle_ms',[]),wo.get('cycle_ms',[]))]
    mode["stability"] = {
        "round_speedups_vs_round_fastest": strict, "pooled_speedup": pooled,
        "all_rounds_and_pooled_gt_1_8": min(*strict,pooled) > 1.8,
        "cycle_speedups_vs_cycle_fastest": cycles,
        "cycles_gt_1_8": sum(x>1.8 for x in cycles),
    }
    for run, master, worker_run in zip(mode["rounds"], per_adapter[display]["rounds"], per_adapter[worker]["rounds"]):
        lighting = report["inputs"].get("split_pass", "di")
        key = f"premerge_{lighting}_efficiency"
        run[key] = None
        if not all(item["passes"] for item in (run, master, worker_run)):
            continue
        premerge = run["passes"]["premerge_ms"]
        m, w = (item["passes"]["pass_ms"][lighting + "_ms"]["mean"] for item in (master, worker_run))
        if premerge and premerge["samples"] == report["inputs"]["frames"] and premerge["mean"] > 0 and min(m, w) > 0:
            ideal = 1 / m + 1 / w
            actual = 1 / premerge["mean"]
            run[key] = {"actual_frame_equivalent_per_ms": actual,
                        "ideal_frame_equivalent_per_ms": ideal, "ratio": actual / ideal}


def comparable(reference, candidate, keys):
    old, new = reference["inputs"], candidate["inputs"]
    for key in keys:
        if old.get(key) != new.get(key):
            raise ValueError(f"对照采集条件不一致: {key}")
    for level in ("per_adapter", "per_mode"):
        if reference[level].keys() != candidate[level].keys():
            raise ValueError(f"对照项目不一致: {level}")


def performance(manifests):
    reports = [read_replay(path) for path in manifests]
    names = [report["scene"] for report in reports]
    if len(set(names)) != len(names):
        raise ValueError("多场景报告中的 scene 必须唯一")
    for report in reports:
        comparable(reports[0], report, ("kind", "revision", "settings", "width", "height",
                                        "warmup", "frames", "display", "timestamp_basis"))
        for mode in report["per_mode"].values():
            compare_mode(report, mode)
    worst = {}
    for name in reports[0]["per_mode"]:
        worst[name] = {}
        for baseline in ("vs_faster", "vs_display"):
            value, scene = min((report["per_mode"][name][baseline]["median_speedup"], report["scene"])
                               for report in reports)
            worst[name][baseline] = {"scene": scene, "median_speedup": value}
    return {"kind": reports[0]["inputs"]["kind"], "scenes": reports, "worst_scene_by_mode": worst}


def regression(reference: Path, candidate: Path, max_fps_loss, max_p95_growth):
    old, new = read_replay(reference), read_replay(candidate)
    comparable(old, new, ("kind", "scene", "replay", "settings", "width", "height", "warmup", "frames",
                          "display", "timestamp_basis"))
    results = {}
    for group in ("per_adapter", "per_mode"):
        results[group] = {}
        for label in old[group]:
            rounds = []
            for ref, test in zip(old[group][label]["rounds"], new[group][label]["rounds"]):
                frame = {key: test["frame_percentile_ms"][key] / ref["frame_percentile_ms"][key] - 1
                         for key in ("p50", "p95", "p99")}
                passes = None
                if ref["passes"] and test["passes"]:
                    passes = {key: test["passes"]["pass_ms"][key]["mean"] - ref["passes"]["pass_ms"][key]["mean"]
                              for key in PASS_DURATIONS}
                rounds.append({"reference": ref["file"], "candidate": test["file"],
                               "fps_change": test["fps"] / ref["fps"] - 1,
                               "frame_percentile_change": frame, "pass_mean_delta_ms": passes})
            fps = median(row["fps_change"] for row in rounds)
            frames = {key: median(row["frame_percentile_change"][key] for row in rounds)
                      for key in ("p50", "p95", "p99")}
            fps_ok = fps >= -max_fps_loss or math.isclose(fps, -max_fps_loss, abs_tol=1e-12)
            p95_ok = frames["p95"] <= max_p95_growth or math.isclose(frames["p95"], max_p95_growth, abs_tol=1e-12)
            results[group][label] = {"rounds": rounds, "median_fps_change": fps,
                                     "median_frame_percentile_change": frames,
                                     "passed": fps_ok and p95_ok}
    return {"kind": old["inputs"]["kind"], "reference_inputs": old["inputs"], "candidate_inputs": new["inputs"],
            "limits": {"max_fps_loss": max_fps_loss, "max_p95_growth": max_p95_growth},
            "passed": all(item["passed"] for group in results.values() for item in group.values()), **results}
