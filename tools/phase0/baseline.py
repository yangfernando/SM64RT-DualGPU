"""Summarize paired, single-GPU benchmark runs. Uses only Python's standard library."""
import argparse
import csv
import json
import math
from pathlib import Path
import statistics
import sys

DURATIONS = ["frame_ms", "bvh_ms", "primary_ms", "trace_ms", "post_ms"]


def percentile(values, p):
    s = sorted(values)
    return s[math.ceil(p * len(s)) - 1]


def read_run(path, warmup, count):
    data = {field: [] for field in DURATIONS}
    with path.open(encoding="utf-8-sig", newline="") as src:
        rows = csv.DictReader(src)
        if rows.fieldnames != ["frame", *DURATIONS]:
            raise ValueError(f"{path}: CSV 列名不匹配")
        for idx, row in enumerate(rows):
            if None in row or None in row.values() or int(row["frame"]) != idx:
                raise ValueError(f"{path}: 第 {idx} 帧数据不全或帧号不连续")
            for key in DURATIONS:
                value = float(row[key])
                if not math.isfinite(value) or value < 0 or (key == "frame_ms" and value == 0):
                    raise ValueError(f"{path}: 第 {idx} 帧 {key} 无效")
                if idx >= warmup:
                    data[key].append(value)
    frames = data["frame_ms"]
    if len(frames) != count:
        raise ValueError(f"{path}: 需要 {count} 个有效帧，实际 {len(frames)}")
    if not any(data["trace_ms"]):
        raise ValueError(f"{path}: 缺少有效追踪计时")
    return {
        "fps": count * 1000 / math.fsum(frames),
        "frame_percentile_ms": {f"p{p}": percentile(frames, p / 100) for p in (50, 95, 99)},
        "mean_ms": {key: statistics.fmean(values) for key, values in data.items()},
    }


def summarize(manifest):
    cfg = json.loads(manifest.read_text(encoding="utf-8"))
    kind = cfg["kind"]
    if kind not in ("synthetic", "measured"):
        raise ValueError("kind 必须标明 synthetic 或 measured")
    for key in ("revision", "replay", "settings"):
        if not isinstance(cfg[key], str) or not cfg[key].strip():
            raise ValueError(f"缺少 {key}")
    warmup, count = cfg["warmup"], cfg["frames"]
    if type(warmup) is not int or type(count) is not int or warmup < 0 or count < 1:
        raise ValueError("无效的预热或采集帧数")
    adapters = cfg["adapters"]
    if len(adapters) != 2 or cfg["display"] not in adapters:
        raise ValueError("需要两个不同设备标识及有效的显示设备")
    seen = set()
    result = {}
    for luid, files in adapters.items():
        if not luid.strip() or not isinstance(files, list) or len(files) != 3:
            raise ValueError("两张卡需各有三轮数据")
        rounds = []
        for name in files:
            path = (manifest.parent / name).resolve()
            if path in seen or not path.is_relative_to(manifest.parent.resolve()):
                raise ValueError(f"重复或越界的采集文件 {path}")
            seen.add(path)
            rounds.append(read_run(path, warmup, count))
        result[luid] = {"median_fps": statistics.median(r["fps"] for r in rounds),
                        "median_trace_ms": statistics.median(r["mean_ms"]["trace_ms"] for r in rounds),
                        "rounds": rounds}
    faster = max(result, key=lambda a: result[a]["median_fps"])
    return {"inputs": cfg, "per_adapter": result, "faster": faster,
            "trace_ge_20ms": result[faster]["median_trace_ms"] >= 20}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    try:
        print(json.dumps(summarize(parser.parse_args().manifest), indent=2, allow_nan=False))
    except (OSError, KeyError, TypeError, ValueError, csv.Error) as e:
        sys.exit(f"无法生成基线报告：{e}")
