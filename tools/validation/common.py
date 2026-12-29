"""Read validation manifests and consistently summarize finite measurements."""

import json
import math
from statistics import fmean

from tools.phase0.baseline import percentile


def load_manifest(path):
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(cfg, dict) or cfg.get("kind") not in ("measured", "synthetic"):
        raise ValueError(f"{path}: kind 必须标明 measured 或 synthetic")
    for key in ("revision", "replay", "settings"):
        value = cfg.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{path}: 缺少 {key}")
    return cfg


def manifest_file(manifest, name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{manifest}: 文件名无效")
    folder = manifest.parent.resolve()
    path = (folder / name).resolve()
    if not path.is_relative_to(folder) or path == folder:
        raise ValueError(f"{manifest}: 文件越界 {path}")
    return path


def positive_int(value, name, minimum=1):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} 必须是大于或等于 {minimum} 的整数")
    return value


def duration(value, context):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{context}: 无效的数值 {value!r}") from None
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{context}: 必须是有限的非负数")
    return number


def distribution(values):
    if not values:
        return None
    return {
        "samples": len(values),
        "mean": fmean(values),
        "min": min(values),
        **{f"p{p}": percentile(values, p / 100) for p in (50, 95, 99)},
        "max": max(values),
    }
