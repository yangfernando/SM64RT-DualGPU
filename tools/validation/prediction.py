"""Estimate the critical path of fixed spatial DI or GI splitting."""

import csv
import math
from statistics import median

from .common import distribution, duration
from .performance import read_replay
from .adapters import pair

LOADS = ("idle", "master", "both")
TIMES = ("transfer_ms", "copy_out_ms", "copy_in_ms", "wait_ms", "host_ms")
TRANSFER_COLUMNS = {
    "case", "mode", "load", "frame", "slot", "width", "height", "rows", "format", "segments",
    "payload_bytes", "delay_ms", "verified", "source", "master_luid", "worker_luid", *TIMES,
}


def read_transport(paths, width, height, master, worker, timing_source, *, expected_pci=None):
    groups = {}
    seen_files = set()
    pci = expected_pci
    with_pci = None
    for path in paths:
        path = path.resolve()
        if path in seen_files:
            raise ValueError(f"重复通信文件 {path}")
        seen_files.add(path)
        seen = set()
        with path.open(encoding="utf-8-sig", newline="") as src:
            entries = csv.DictReader(src)
            if not TRANSFER_COLUMNS.issubset(entries.fieldnames or []) or len(set(entries.fieldnames)) != len(entries.fieldnames):
                raise ValueError(f"{path}: 通信 CSV 缺少列或有重复列")
            fields = {'master_pci','worker_pci'}.intersection(entries.fieldnames)
            if len(fields)==1 or (not fields and expected_pci is not None):
                raise ValueError(f"{path}: 缺少主卡或副卡的渲染 PCI 地址")
            if with_pci is not None and with_pci != bool(fields):
                raise ValueError(f"{path}: 不可混用有无 PCI 记录的通信结果")
            with_pci = bool(fields)
            for row in entries:
                context = f"{path}:{entries.line_num}"
                if None in row or None in row.values():
                    raise ValueError(f"{context}: 通信数据不全")
                if (row["master_luid"].casefold(), row["worker_luid"].casefold()) != (master.casefold(), worker.casefold()):
                    raise ValueError(f"{context}: 通信设备或方向与基线不符")
                if with_pci:
                    current = pair(row['master_pci'],row['worker_pci'])
                    if pci is not None and current != pci:
                        raise ValueError(f"{context}: 渲染 PCI 地址或方向与基线不符")
                    pci = current
                if (int(row["width"]), int(row["height"]), row["format"].lower(), int(row["segments"])) != (width, height, "rgba16f", 1):
                    continue
                count, frame, slot = (int(row[key]) for key in ("rows", "frame", "slot"))
                if not 0 < count <= height or frame < 1 or slot != (frame - 1) % 3:
                    raise ValueError(f"{context}: 行、帧或槽位编号无效")
                if int(row["payload_bytes"]) != 8 * width * count:
                    raise ValueError(f"{context}: RGBA16F 有效载荷字节数不符")
                mode, load, source = (row[key] for key in ("mode", "load", "source"))
                if mode not in ("perf", "verify") or load not in LOADS:
                    raise ValueError(f"{context}: 通信模式、负载或计时来源无效")
                key = (row["case"], count, mode, load, frame)
                if key in seen:
                    raise ValueError(f"{context}: 重复通信帧")
                seen.add(key)
                group = groups.setdefault(count, {"verify_runs": {}, "profiles": {load: [] for load in LOADS}})
                if mode == "verify":
                    if load != "idle" or row["verified"] not in ("0", "1") or source not in ("", "gpu", "host"):
                        raise ValueError(f"{context}: 校验帧必须有明确验证结果")
                    delay = duration(row["delay_ms"], context)
                    group["verify_runs"].setdefault((path, row["case"]), {})[frame] = (row["verified"] == "1", delay)
                elif source not in ("gpu", "host"):
                    raise ValueError(f"{context}: 通信计时来源无效")
                elif source == timing_source:
                    if duration(row["delay_ms"], context) or row["verified"]:
                        raise ValueError(f"{context}: 性能帧不能包含故意延迟或校验结果")
                    times = {key: duration(row[key], f"{context} {key}") if row[key] else None for key in TIMES}
                    if times["transfer_ms"] is None:
                        raise ValueError(f"{context}: 缺少端到端回传时间")
                    group["profiles"][load].append(times)
    return groups


def model_round(master, worker, fraction, transfer, merge, master_extra, worker_extra, lighting="di"):
    master_times = master["passes"]["pass_ms"]
    worker_times = worker["passes"]["pass_ms"]
    key = lighting + "_ms"
    master_pass, worker_pass = master_times[key]["mean"], worker_times[key]["mean"]
    trailing = master_times["post_ms"]["mean"] + master_times["present_ms"]["mean"]
    master_unsplit = master["mean_ms"]["frame_ms"] - trailing - master_pass
    worker_prep = sum(worker_times[key]["mean"] for key in ("blas_ms", "tlas_ms", "primary_ms"))
    if master_unsplit < -1e-6:
        raise ValueError("主卡拆分项、后处理和 Present 超过整帧时间，串行关键路径模型不适用于此采集")
    if min(master_pass, worker_pass) <= 0:
        raise ValueError(f"Phase 1 预测需要两张单卡的有效 {lighting.upper()} 计时")
    master_ready = max(0, master_unsplit) + master_extra + (1 - fraction) * master_pass
    worker_ready = worker_prep + worker_extra + fraction * worker_pass + transfer
    return {"master_ready_ms": master_ready, "worker_ready_ms": worker_ready, "trailing_ms": trailing,
            "transfer_ms": transfer, "merge_ms": merge,
            "estimated_frame_ms": max(master_ready, worker_ready) + merge + trailing}


def verification_status(runs, verify_frames):
    required = set(range(4, 4 + verify_frames))
    if any(not passed for rows in runs.values() for passed, delay in rows.values()):
        return "failed"
    if runs and all(set(rows) == required for rows in runs.values()) and any(
        delay > 0 for rows in runs.values() for passed, delay in rows.values()
    ):
        return "passed"
    return "incomplete"


def predict(manifest, transfers, ratios, *, merge_ms, master_extra_ms=0, worker_extra_ms=0,
            timing_source="gpu", verify_frames=12, resource_path="unresolved", actual_modes=()):
    report = read_replay(manifest)
    cfg = report["inputs"]
    lighting = cfg.get("split_pass", "di")
    width, height = cfg.get("width"), cfg.get("height")
    if not width:
        raise ValueError("Phase 1 预测需要内部 width 和 height")
    master = cfg["display"]
    worker = next(luid for luid in report["per_adapter"] if luid != master)
    faster = report["faster"]
    master_rounds, worker_rounds, fast_rounds = (report["per_adapter"][luid]["rounds"] for luid in (master, worker, faster))
    if not all(run["passes"] for run in master_rounds + worker_rounds):
        raise ValueError("Phase 1 预测需要两张单卡所有轮次的分项 CSV")
    groups = read_transport(transfers, width, height, master, worker, timing_source,
                            expected_pci=cfg.get('adapter_pci'))
    results = {}
    for ratio in ratios:
        count = math.floor(ratio * height + 0.5)
        if count <= 0 or count >= height or count in results:
            raise ValueError(f"无效或重复的副卡行数 {count}")
        group = groups.get(count, {"verify_runs": {}, "profiles": {load: [] for load in LOADS}})
        profiles = {load: {key: distribution([row[key] for row in rows if row[key] is not None]) for key in TIMES}
                    for load, rows in group["profiles"].items()}
        verification = verification_status(group["verify_runs"], verify_frames)
        actual_ratio = count / height
        models = {}
        transfer_profiles = {"optimistic": ("idle", "p50"), "typical": ("both", "p50"), "conservative": ("both", "p95")}
        # A measured idle run can be slower through noise. Keep the scenarios ordered.
        idle = profiles["idle"]["transfer_ms"]
        busy = profiles["both"]["transfer_ms"]
        for profile, (load, quantile) in transfer_profiles.items():
            transfers_ms = profiles[load]["transfer_ms"]
            if not transfers_ms:
                models[profile] = None
                continue
            transfer = transfers_ms[quantile]
            if profile == "optimistic" and idle and busy and transfer > busy[quantile]:
                transfer = busy[quantile]
                load = "both"
            rounds = []
            for m, w, f in zip(master_rounds, worker_rounds, fast_rounds):
                estimate = model_round(m, w, actual_ratio, transfer, merge_ms, master_extra_ms, worker_extra_ms, lighting)
                estimate["speedup_vs_faster"] = f["mean_ms"]["frame_ms"] / estimate["estimated_frame_ms"]
                estimate["speedup_vs_display"] = m["mean_ms"]["frame_ms"] / estimate["estimated_frame_ms"]
                rounds.append(estimate)
            models[profile] = {"load": load, "quantile": quantile, "rounds": rounds,
                               "median_frame_ms": median(row["estimated_frame_ms"] for row in rounds),
                               "median_speedup_vs_faster": median(row["speedup_vs_faster"] for row in rounds),
                               "median_speedup_vs_display": median(row["speedup_vs_display"] for row in rounds)}
        results[count] = {"requested_worker_fraction": ratio, "actual_worker_fraction": actual_ratio,
                          "worker_rows": count, "payload_bytes": 8 * width * count, "verification": verification,
                          "verification_samples": [len(run) for run in group["verify_runs"].values()],
                          "transport_ms": profiles, "models": models}

    target = 1.20

    def best(profile, *, verified=False):
        return max((entry["models"][profile]["median_speedup_vs_faster"] for entry in results.values()
                    if entry["models"][profile] and (not verified or entry["verification"] == "passed")), default=None)

    optimistic = best("optimistic")
    typical = best("typical")
    typical_verified = best("typical", verified=True)
    if cfg["kind"] == "synthetic":
        decision, reason = "fixture-only", "synthetic inputs"
    elif resource_path == "unavailable":
        decision, reason = "pause", "resource path unavailable"
    elif any(entry["verification"] == "failed" for entry in results.values()):
        decision, reason = "pause", "transport verification failed"
    elif resource_path == "ready" and typical_verified is not None and typical_verified >= target:
        decision, reason = "continue", "verified typical estimate meets target and resource path is ready"
    elif optimistic is None or any(None in entry["models"].values() for entry in results.values()):
        decision, reason = "insufficient-data", "requested splits lack matching idle or concurrent transfer measurements"
    elif optimistic < target:
        decision, reason = "pause", "optimistic estimate is below target"
    else:
        decision, reason = "adjust", "typical estimate, transport verification or resource path did not pass"

    comparisons = {}
    for name, ratio in actual_modes:
        count = math.floor(ratio * height + 0.5)
        mode = report["per_mode"].get(name)
        if mode is None or count not in results or name in comparisons:
            raise ValueError(f"无法匹配实测模式 {name} 的预测行数 {count}")
        model = results[count]["models"]["typical"]
        if model is None:
            raise ValueError(f"{name}: 缺少匹配的典型预测")
        paired = []
        for run, estimate in zip(mode["rounds"], model["rounds"]):
            split = run["passes"]["split"]["worker_rows"] if run["passes"] else None
            if not split or split["samples"] != cfg["frames"] or split["min"] != count or split["max"] != count:
                raise ValueError(f"{name}: 实测分割行数与预测不一致或缺少帧数据")
            actual = run["mean_ms"]["frame_ms"]
            predicted = estimate["estimated_frame_ms"]
            paired.append({"actual_frame_ms": actual, "predicted_frame_ms": predicted,
                           "frame_error_ms": predicted - actual, "relative_error": predicted / actual - 1})
        errors = [row["frame_error_ms"] for row in paired]
        comparisons[name] = {"rounds": paired, "mean_absolute_error_ms": sum(map(abs, errors)) / len(errors),
                             "rmse_ms": math.sqrt(sum(error**2 for error in errors) / len(errors)),
                             "median_relative_error": median(row["relative_error"] for row in paired)}

    return {"kind": cfg["kind"], "inputs": cfg, "transport_files": list(map(str, transfers)),
            "timing_source": timing_source, "verify_frames": verify_frames, "resource_path": resource_path,
            "faster": faster, "faster_frame_ms": median(run["mean_ms"]["frame_ms"] for run in fast_rounds),
            lighting + "_fraction": {luid: stats[f"median_{lighting}_fraction"]
                                     for luid, stats in report["per_adapter"].items()},
            f"equal_device_zero_overhead_min_{lighting}_fraction": 2 * (1 - 1 / target),
            "target_speedup": target, "merge_ms": merge_ms, "master_extra_ms": master_extra_ms,
            "worker_extra_ms": worker_extra_ms, "splits": list(results.values()),
            "best_optimistic_speedup": optimistic, "best_typical_speedup": typical,
            "best_conservative_speedup": best("conservative"),
            "best_verified_typical_speedup": typical_verified, "decision": decision, "reason": reason,
            "actual_vs_prediction": comparisons}
