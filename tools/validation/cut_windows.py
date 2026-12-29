"""Compare matched windows starting at camera cuts, independently of pose detection."""
import argparse
import csv
import json
import math
from pathlib import Path

from .common import manifest_file
from .performance import CAMERA_PERIOD, read_replay


def windows(rounds, warmup, interval, length):
    events = []
    for number, (a, b, dual) in enumerate(rounds, 1):
        if not len(a) == len(b) == len(dual):
            raise ValueError("单卡和双卡帧数不一致")
        for i in range(len(dual) - length + 1):
            frame = warmup + i
            if not frame or frame % interval:
                continue
            m, w, d = (math.fsum(t[i:i+length]) for t in (a, b, dual))
            events.append(dict(round=number, frame=frame, display_ms=m, other_ms=w, dual_ms=d,
                               speedup=min(m, w) / d))
    if not events:
        return None
    fastest = min(math.fsum(e[k] for e in events) for k in ("display_ms", "other_ms"))
    total = math.fsum(e["dual_ms"] for e in events)
    return dict(events=events, pooled_speedup=fastest / total, mean_frame_ms=total / len(events) / length,
                above_1_8=sum(e["speedup"] > 1.8 for e in events),
                worst=min(events, key=lambda e: e["speedup"]))


def cut_report(manifest):
    cfg = read_replay(manifest)["inputs"]
    if cfg["replay"] not in CAMERA_PERIOD:
        raise ValueError("需要有切镜的运动回放")
    interval = CAMERA_PERIOD[cfg["replay"]] // 2

    def times(files):
        result = []
        for name in files:
            with manifest_file(manifest, name).open(encoding="utf-8-sig", newline="") as src:
                result.append([float(r["frame_ms"]) for i, r in enumerate(csv.DictReader(src))
                               if i >= cfg["warmup"]])
        return result

    display = cfg["display"]
    a = times(cfg["adapters"][display])
    b = times(next(files for key, files in cfg["adapters"].items() if key != display))
    result = {}
    for mode, files in cfg["modes"].items():
        rounds = list(zip(a, b, times(files)))
        result[mode] = {str(n): windows(rounds, cfg["warmup"], interval, n) for n in (1, 10)}
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("manifest", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    report = cut_report(args.manifest)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2)
