"""Compare paired P6 RGB8 or tightly packed little-endian RGBA16F captures."""

from contextlib import nullcontext
import math
import struct

from .common import duration, load_manifest, manifest_file, positive_int
from .adapters import verify_sample

LUMA = (0.2126, 0.7152, 0.0722)
TILE = 8
SEAM_ROWS = 16
PPM_WHITESPACE = b" \t\r\n\v\f"
RGB8 = struct.Struct("3B")
RGBA16F = struct.Struct("<4e")


def ppm_header(raw):
    start = end = 0
    tokens = []
    for _ in range(4):
        start = end
        while start < len(raw) and (raw[start] in PPM_WHITESPACE or raw[start] == 35):
            if raw[start] == 35:
                while start < len(raw) and raw[start] not in b"\r\n":
                    start += 1
            else:
                start += 1
        end = start
        while end < len(raw) and raw[end] not in PPM_WHITESPACE and raw[end] != 35:
            end += 1
        tokens.append(raw[start:end])
    magic, width, height, maximum = tokens
    if magic != b"P6" or not all(item.isdigit() for item in (width, height, maximum)) or int(maximum) != 255:
        raise ValueError("需要 P6 RGB8 PPM (maxval 255)")
    width, height = int(width), int(height)
    if width <= 0 or height <= 0 or end == len(raw) or raw[end] not in PPM_WHITESPACE:
        raise ValueError("PPM 头部无效")
    offset = end + 1
    expected = width * height * 3
    if len(raw) - offset == expected + 1 and raw[end:end + 2] == b"\r\n":
        offset += 1
    if len(raw) - offset != expected:
        raise ValueError("PPM 像素数据长度不符")
    return width, height, offset


def pixels(file, width, height, pixel_format):
    raw = file.read_bytes()
    try:
        if pixel_format is RGB8:
            ppm_w, ppm_h, offset = ppm_header(raw)
            if (ppm_w, ppm_h) != (width, height):
                raise ValueError("PPM 尺寸与清单不一致")
        else:
            offset = 0
            if len(raw) != width * height * pixel_format.size:
                raise ValueError("RGBA16F 长度不符，需要无行距的紧密布局")
    except ValueError as exc:
        raise ValueError(f"{file}: {exc}") from exc
    return memoryview(raw)[offset:]


def local_ssim(sums, n, c1, c2):
    sx, sy, sxx, syy, sxy = sums
    mx, my = sx / n, sy / n
    vx, vy = max(0, sxx / n - mx * mx), max(0, syy / n - my * my)
    limit = math.sqrt(vx * vy)
    cov = max(-limit, min(limit, sxy / n - mx * my))
    score = ((2 * mx * my + c1) * (2 * cov + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2))
    return max(-1, min(1, score))


def error_region(rows, start, end, width, channels, peak):
    count = (end - start) * width
    selected = rows[start:end]
    squared = [math.fsum(row[0][i] for row in selected) for i in range(len(channels))]
    maxima = [max(row[1][i] for row in selected) for i in range(len(channels))]
    rmse = math.sqrt(sum(squared[:3]) / (count * 3))
    return {
        "rows": [start, end], "pixels": count, "rmse": rmse,
        "psnr_db": None if rmse == 0 else 20 * (math.log10(peak) - math.log10(rmse)),
        "channel_rmse": {key: math.sqrt(value / count) for key, value in zip(channels, squared)},
        "channel_max_abs_error": dict(zip(channels, maxima)),
        "mean_luminance_error": math.fsum(row[2] for row in selected) / count,
        "changed_pixels": sum(row[3] for row in selected),
    }


def temporal_region(rows, start, end, width):
    selected = rows[start:end]
    count = (end - start) * width
    return {"rows": [start, end], "rgb_residual_delta_rmse": math.sqrt(math.fsum(row[0] for row in selected) / (count * 3)),
            "mean_luminance_residual_delta": math.fsum(row[1] for row in selected) / count}


def compare_pixels(reference, candidate, width, height, pixel_format, peak, split_y=None,
                   previous=None, previous_split=None, diff=None, diff_gain=1):
    channels = "rgb" if pixel_format is RGB8 else "rgba"
    stride = width * pixel_format.size
    if diff is not None:
        diff.write(f"P6\n{width} {height}\n255\n".encode("ascii"))
    tile_count = (width + TILE - 1) // TILE
    tiles = [[0.0] * 5 for _ in range(tile_count)]
    c1, c2 = (peak * 0.01) ** 2, (peak * 0.03) ** 2
    weighted_ssim = 0.0
    rows = []
    temporal_rows = []
    diff_scale = diff_gain * (255 / peak)
    red_luma, green_luma, blue_luma = LUMA
    has_alpha = pixel_format is RGBA16F
    # Exact replay pairs are common. Skip the per-pixel difference/SSIM loop
    # only if the previous residual is also zero and no diff file is requested.
    identical = (diff is None and reference == candidate and
                 (previous is None or previous[0] == previous[1]))
    if identical:
        if has_alpha:
            for i, pixel in enumerate(pixel_format.iter_unpack(reference)):
                if not math.isfinite(sum(pixel)):
                    raise ValueError(f"RGBA16F 像素 ({i % width}, {i // width}) 包含 NaN 或无穷")
        zeros = (0.0,) * len(channels)
        rows = [(zeros, zeros, 0.0, 0)] * height
        if previous is not None:
            temporal_rows = [(0.0, 0.0)] * height
    for y in range(0 if identical else height):
        pos = slice(y * stride, (y + 1) * stride)
        ref = pixel_format.iter_unpack(reference[pos])
        test = pixel_format.iter_unpack(candidate[pos])
        squared = [0.0] * len(channels)
        maxima = [0.0] * len(channels)
        luminance = 0.0
        changed = 0
        temporal_squared = 0.0
        temporal_luminance = 0.0
        if previous is not None:
            prev_ref = pixel_format.iter_unpack(previous[0][pos])
            prev_test = pixel_format.iter_unpack(previous[1][pos])
        if diff is not None:
            diff_row = bytearray(width * 3)
        for x, (a, b) in enumerate(zip(ref, test)):
            if has_alpha and not math.isfinite(sum(a) + sum(b)):
                raise ValueError(f"RGBA16F 像素 ({x}, {y}) 包含 NaN 或无穷")
            red, green, blue = a[:3]
            dr, dg, db = b[0] - red, b[1] - green, b[2] - blue
            da = abs(b[3] - a[3]) if has_alpha else 0
            for i, err in enumerate((abs(dr), abs(dg), abs(db))):
                squared[i] += err * err
                maxima[i] = max(maxima[i], err)
            if has_alpha:
                squared[3] += da * da
                maxima[3] = max(maxima[3], da)
            changed += bool(dr or dg or db or da)
            la = red * red_luma + green * green_luma + blue * blue_luma
            bias = dr * red_luma + dg * green_luma + db * blue_luma
            lb = la + bias
            tile = tiles[x // TILE]
            tile[0] += la
            tile[1] += lb
            tile[2] += la * la
            tile[3] += lb * lb
            tile[4] += la * lb
            luminance += bias
            if previous is not None:
                pa, pb = next(prev_ref), next(prev_test)
                tr, tg, tb = dr - (pb[0] - pa[0]), dg - (pb[1] - pa[1]), db - (pb[2] - pa[2])
                temporal_squared += tr * tr + tg * tg + tb * tb
                temporal_luminance += tr * red_luma + tg * green_luma + tb * blue_luma
            if diff is not None:
                for i, error in enumerate((dr, dg, db)):
                    diff_row[x * 3 + i] = round(min(255, max(abs(error), da) * diff_scale))
        rows.append((squared, maxima, luminance, changed))
        if previous is not None:
            temporal_rows.append((temporal_squared, temporal_luminance))
        if diff is not None:
            diff.write(diff_row)
        if (y + 1) % TILE == 0 or y + 1 == height:
            tile_height = (y % TILE) + 1
            for i, tile in enumerate(tiles):
                n = tile_height * min(width - i * TILE, TILE)
                weighted_ssim += n * local_ssim(tile, n, c1, c2)
            tiles = [[0.0] * 5 for _ in range(tile_count)]
    full = error_region(rows, 0, height, width, channels, peak)
    full["ssim"] = weighted_ssim / (width * height) if full["changed_pixels"] else 1.0
    seam = None
    temporal = None
    if split_y is not None:
        lo, hi = max(0, split_y - SEAM_ROWS), min(height, split_y + SEAM_ROWS)
        seam = {"both": error_region(rows, lo, hi, width, channels, peak),
                "above": error_region(rows, lo, split_y, width, channels, peak),
                "below": error_region(rows, split_y, hi, width, channels, peak)}
    if temporal_rows:
        temporal = {"full": temporal_region(temporal_rows, 0, height, width),
                    "current_seam": None, "previous_seam": None, "previous_split_y": previous_split}
        if seam:
            temporal["current_seam"] = temporal_region(temporal_rows, lo, hi, width)
        if previous_split is not None and previous_split != split_y:
            old_lo, old_hi = max(0, previous_split - SEAM_ROWS), min(height, previous_split + SEAM_ROWS)
            temporal["previous_seam"] = temporal_region(temporal_rows, old_lo, old_hi, width)
    return {"full": full, "seam": seam, "temporal": temporal}


def capture(manifest, cfg, record):
    if not isinstance(record, dict):
        raise ValueError("图像采集项必须含有 file、frame、input_id")
    frame = positive_int(record.get("frame"), "图像 frame", minimum=0)
    input_id = record.get("input_id")
    if not isinstance(input_id, str) or not input_id.strip():
        raise ValueError(f"第 {frame} 帧缺少输入标识 input_id")
    for key in ("replay", "settings"):
        if key in record and record[key] != cfg[key]:
            raise ValueError(f"第 {frame} 帧 {key} 与清单不一致")
    return frame, input_id, manifest_file(manifest, record.get("file"))


def image_report(manifest, *, diff_dir=None, diff_gain=1, min_ssim=None, max_rmse=None,
                 max_seam_rmse=None, max_temporal_rmse=None):
    cfg = load_manifest(manifest)
    verify_sample(manifest,cfg)
    width, height = (positive_int(cfg.get(key), key) for key in ("width", "height"))
    fmt = cfg.get("format")
    if fmt == "ppm":
        pixel_format, peak = RGB8, 255.0
        if min_ssim is None:
            min_ssim = 0.995
    elif fmt == "rgba16f":
        pixel_format = RGBA16F
        peak = duration(cfg.get("peak"), "RGBA16F peak")
        if not 2**-24 <= peak <= 65504:
            raise ValueError("RGBA16F peak 必须在 FP16 正值范围内")
    else:
        raise ValueError("图像 format 必须是 ppm 或 rgba16f")
    entries = cfg.get("frames")
    if not isinstance(entries, list) or not entries:
        raise ValueError("图像清单需要至少一帧")
    pairs = []
    seen = set()
    for entry in entries:
        frame, input_id, reference = capture(manifest, cfg, entry["reference"])
        test_frame, test_id, candidate = capture(manifest, cfg, entry["candidate"])
        if (frame, input_id) != (test_frame, test_id):
            raise ValueError(f"第 {frame} 帧的 reference 与 candidate 帧号或输入不匹配")
        if reference == candidate or reference in seen or candidate in seen or (pairs and frame <= pairs[-1][0]):
            raise ValueError(f"第 {frame} 帧重复或次序错误，或使用了同一采集文件")
        seen.update((reference, candidate))
        split_y = entry.get("split_y")
        if split_y is not None and not 0 < positive_int(split_y, "split_y") < height:
            raise ValueError(f"第 {frame} 帧分割线不在图像内")
        pairs.append((frame, input_id, split_y, reference, candidate))

    if diff_dir is not None:
        diff_dir.mkdir(parents=True, exist_ok=True)
    findings = []
    previous = None
    previous_frame = None
    previous_split = None
    for frame, input_id, split_y, reference_file, candidate_file in pairs:
        reference, candidate = (pixels(path, width, height, pixel_format) for path in (reference_file, candidate_file))
        consecutive = previous_frame is not None and frame == previous_frame + 1
        destination = diff_dir / f"frame-{frame:06d}.ppm" if diff_dir is not None else None
        diff = destination.open("xb") if destination is not None else nullcontext()
        try:
            with diff as stream:
                result = compare_pixels(reference, candidate, width, height, pixel_format, peak,
                                        split_y=split_y, previous=previous if consecutive else None,
                                        previous_split=previous_split, diff=stream, diff_gain=diff_gain)
        except (OSError, ValueError):
            if destination is not None:
                destination.unlink(missing_ok=True)
            raise
        failures = []
        if min_ssim is not None and result["full"]["ssim"] < min_ssim:
            failures.append("ssim")
        if max_rmse is not None and result["full"]["rmse"] > max_rmse:
            failures.append("rmse")
        if max_seam_rmse is not None and result["seam"] and result["seam"]["both"]["rmse"] > max_seam_rmse:
            failures.append("seam_rmse")
        if max_temporal_rmse is not None and result["temporal"]:
            if result["temporal"]["full"]["rgb_residual_delta_rmse"] > max_temporal_rmse:
                failures.append("temporal_rmse")
            for key in ("current_seam", "previous_seam"):
                seam = result["temporal"][key]
                if seam and seam["rgb_residual_delta_rmse"] > max_temporal_rmse:
                    failures.append(f"temporal_{key}_rmse")
        findings.append({"frame": frame, "input_id": input_id, "split_y": split_y, "failures": failures,
                         "difference_ppm": str(destination) if destination else None, **result})
        previous, previous_frame, previous_split = (reference, candidate), frame, split_y

    def worst(value, *, minimum=False):
        pairs = [(score, row["frame"]) for row in findings if (score := value(row)) is not None]
        if not pairs:
            return None
        score, frame = (min if minimum else max)(pairs)
        return {"frame": frame, "value": score}

    seam_count = sum(row["seam"] is not None for row in findings)
    temporal_count = sum(row["temporal"] is not None for row in findings)
    failure_count = sum(bool(row["failures"]) for row in findings)
    longest = streak = 0
    last = -2
    for row in findings:
        streak = (streak + 1 if row["frame"] == last + 1 else 1) if row["failures"] else 0
        longest = max(longest, streak)
        last = row["frame"]
    untested = []
    if max_seam_rmse is not None and not seam_count:
        untested.append("seam_rmse")
    if max_temporal_rmse is not None and not temporal_count:
        untested.append("temporal_rmse")
    return {"kind": cfg["kind"], "inputs": cfg, "peak": peak, "diff_gain": diff_gain,
            "limits": {"min_ssim": min_ssim, "max_rmse": max_rmse, "max_seam_rmse": max_seam_rmse,
                       "max_temporal_rmse": max_temporal_rmse}, "frames": findings,
            "summary": {"failures": failure_count, "longest_failure_streak": longest,
                        "seam_frames": seam_count, "consecutive_frame_pairs": temporal_count,
                        "lowest_ssim": worst(lambda row: row["full"]["ssim"], minimum=True),
                        "worst_full_rmse": worst(lambda row: row["full"]["rmse"]),
                        "worst_seam_rmse": worst(lambda row: row["seam"]["both"]["rmse"] if row["seam"] else None),
                        "worst_temporal_rmse": worst(lambda row: row["temporal"]["full"]["rgb_residual_delta_rmse"]
                                                     if row["temporal"] else None),
                        "untested_limits": untested, "passed": not (failure_count or untested)}}
