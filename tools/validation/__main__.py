"""Validate measured SM64RT multi-GPU replays, transfers and captures."""

import argparse
import csv
import json
from pathlib import Path
import sys

from .common import duration
from .images import image_report
from .performance import performance, regression
from .prediction import predict


def nonnegative(value):
    try:
        return duration(value, "参数")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def unit(value):
    number = nonnegative(value)
    if number > 1:
        raise argparse.ArgumentTypeError("需要 [0, 1] 内的比例")
    return number


def ratio(value):
    number = unit(value)
    if not 0 < number < 1:
        raise argparse.ArgumentTypeError("需要 (0, 1) 内的副卡比例")
    return number


def actual_mode(value):
    name, separator, fraction = value.rpartition("=")
    if not name or not separator:
        raise argparse.ArgumentTypeError("实测对照参数须为 MODE=RATIO")
    return name, ratio(fraction)


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("需要正整数")
    return number


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    stats = sub.add_parser("performance", help="三轮性能与多场景对照")
    stats.add_argument("manifests", nargs="+", type=Path)
    model = sub.add_parser("predict", help="按清单中的 DI 或 GI 计时预测固定分屏性能")
    model.add_argument("manifest", type=Path)
    model.add_argument("transport", nargs="+", type=Path)
    model.add_argument("--ratios", nargs="+", type=ratio, default=(0.25, 0.5, 0.75))
    model.add_argument("--merge-ms", type=nonnegative, required=True)
    model.add_argument("--master-extra-ms", type=nonnegative, default=0)
    model.add_argument("--worker-extra-ms", type=nonnegative, default=0)
    model.add_argument("--timing-source", choices=("gpu", "host"), default="gpu")
    model.add_argument("--verify-frames", type=positive, default=12)
    model.add_argument("--resource-path", choices=("ready", "unresolved", "unavailable"), default="unresolved")
    model.add_argument("--actual", action="append", type=actual_mode, default=[], metavar="MODE=RATIO")
    compare = sub.add_parser("regression", help="比较相同回放的两个版本")
    compare.add_argument("reference", type=Path)
    compare.add_argument("candidate", type=Path)
    compare.add_argument("--max-fps-loss", type=unit, default=0.05)
    compare.add_argument("--max-p95-growth", type=nonnegative, default=0.05)
    images = sub.add_parser("images", help="比较配对的图像序列")
    images.add_argument("manifest", type=Path)
    images.add_argument("--diff-dir", type=Path)
    images.add_argument("--diff-gain", type=nonnegative, default=1)
    images.add_argument("--min-ssim", type=unit)
    images.add_argument("--max-rmse", type=nonnegative)
    images.add_argument("--max-seam-rmse", type=nonnegative)
    images.add_argument("--max-temporal-rmse", type=nonnegative)
    return cli


def main():
    cli = parser()
    args = cli.parse_args()
    try:
        status = 0
        if args.command == "performance":
            report = performance(args.manifests)
        elif args.command == "predict":
            report = predict(args.manifest, args.transport, args.ratios, merge_ms=args.merge_ms,
                             master_extra_ms=args.master_extra_ms, worker_extra_ms=args.worker_extra_ms,
                             timing_source=args.timing_source, verify_frames=args.verify_frames,
                             resource_path=args.resource_path, actual_modes=args.actual)
        elif args.command == "regression":
            report = regression(args.reference, args.candidate, args.max_fps_loss, args.max_p95_growth)
            status = int(not report["passed"])
        else:
            report = image_report(args.manifest, diff_dir=args.diff_dir, diff_gain=args.diff_gain,
                                  min_ssim=args.min_ssim, max_rmse=args.max_rmse, max_seam_rmse=args.max_seam_rmse,
                                  max_temporal_rmse=args.max_temporal_rmse)
            status = int(not report["summary"]["passed"])
        print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
        return status
    except (OSError, KeyError, TypeError, ValueError, OverflowError, csv.Error) as exc:
        cli.exit(2, f"验证失败：{exc}\n")


if __name__ == "__main__":
    sys.exit(main())
