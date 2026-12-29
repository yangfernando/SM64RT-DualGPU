"""Acquire the upstream renderer on request, then inventory tracked code and revisions."""
import argparse
import csv
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = "https://github.com/DarioSamo/sm64rt-legacy-renderer.git"
SRC = ROOT / "src/sm64rt-legacy-renderer"
LOCK = ROOT / "docs/renderer.lock.json"
PATTERNS = {
    "device": r"\b(?:D3D12CreateDevice|EnumAdapters\w*|CreateSwapChain\w*)\s*\(",
    "bvh": r"\bBuildRaytracingAccelerationStructure\s*\(",
    "dispatch": r"\bDispatchRays\s*\(",
    "coordinates": r"\bDispatchRays(?:Index|Dimensions)\s*\(",
    "history": r"history|reproject|previousFrame|prevFrame|motionVector",
    "rng": r"initRand|blueNoise|randomSeed|sampleIndex",
    "lighting": r"directLight|indirectLight|reflection|refraction|primaryRay",
    "post": r"denois|upscal|compose|DLSS|XeSS|FSR",
    "format": r"DXGI_FORMAT_|RWTexture2D",
}
MATCHERS = [(k, re.compile(v, re.I)) for k, v in PATTERNS.items()]


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True,
                                   encoding="utf-8").strip()


def submodules(path, prefix=""):
    """Read pinned gitlinks, including nested modules. Never parse decoration text."""
    modules, missing = [], []
    for record in git(path, "ls-files", "--stage", "-z").split("\0"):
        if not record.startswith("160000 "):
            continue
        meta, name = record.split("\t", 1)
        expected = meta.split()[1]
        child = path / name
        relative = prefix + name
        if not (child / ".git").exists():
            missing.append(relative)
            continue
        actual = git(child, "rev-parse", "HEAD")
        if actual != expected:
            raise ValueError(f"{relative} 提交与父仓库记录不一致，已保留现有版本。")
        modules.append({"path": relative, "commit": actual})
        nested, absent = submodules(child, relative + "/")
        modules.extend(nested)
        missing.extend(absent)
    return modules, missing


def check_checkout(path):
    if not (path / ".git").exists() or not (path / "src/RT64.sln").is_file():
        raise ValueError(f"缺少完整 Git 工作副本或 src/RT64.sln，检查 {path}")
    if git(path, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=none"):
        raise ValueError("已跟踪的源码或子模块有修改，请用干净的基线副本进行首次审计。")


def inventory(path):
    check_checkout(path)
    modules, missing = submodules(path)
    if missing:
        raise ValueError("缺少子模块：" + ", ".join(missing) + "。请在联网终端运行 make fetch 续传。")
    return {"commit": git(path, "rev-parse", "HEAD"), "submodules": modules}


def acquire(pinned):
    """Retry missing modules on a clean checkout, without resetting user changes."""
    if not SRC.exists():
        SRC.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--no-checkout", UPSTREAM, str(SRC)], check=True)
        git(SRC, "checkout", "--detach", pinned["commit"] if pinned else "HEAD")
    check_checkout(SRC)
    if pinned and git(SRC, "rev-parse", "HEAD") != pinned["commit"]:
        raise ValueError("已有工作副本与锁定提交不一致，未切换分支或覆盖文件。")
    _, missing = submodules(SRC)
    if missing:
        origin = git(SRC, "config", "--get", "remote.origin.url")
        if origin.rstrip("/").removesuffix(".git") != UPSTREAM.removesuffix(".git"):
            raise ValueError("已有仓库的 origin 与上游不一致，未自动下载子模块。")
        print("补齐子模块：" + ", ".join(missing), flush=True)
        subprocess.run(["git", "-C", str(SRC), "submodule", "update", "--init",
                        "--recursive", "--checkout", "--jobs", "2"], check=True)


def hits(path):
    for name in git(path, "-c", "core.quotepath=false", "ls-files", "-z", "--", "src").split("\0"):
        source = path / name
        if source.suffix.lower() not in {".h", ".hpp", ".cpp", ".c", ".hlsl", ".hlsli"}:
            continue
        if source.is_symlink() or not source.resolve().is_relative_to(path.resolve()):
            continue
        for n, line in enumerate(source.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
            for category, pattern in MATCHERS:
                if pattern.search(line):
                    yield category, name, n, line.strip()[:200]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true", help="clone or complete missing submodules on a clean checkout")
    args = parser.parse_args()
    pinned = json.loads(LOCK.read_text(encoding="utf-8")) if LOCK.exists() else None
    if args.fetch:
        acquire(pinned)
    state = inventory(SRC)
    if pinned and state != pinned:
        raise ValueError("本地提交与项目锁文件不同，已停止，未覆盖现有版本。")
    print("主仓库", state["commit"])
    for module in state["submodules"]:
        print(module["path"], module["commit"])
    rows = list(hits(SRC))
    if not any(row[0] == "dispatch" for row in rows):
        raise ValueError("未定位 DispatchRays，请人工确认源码入口，未写入锁文件。")
    if not pinned:
        with LOCK.open("x", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
            f.write("\n")
    report = ROOT / "reports" / ("source-" + state["commit"][:12] + ".csv")
    report.parent.mkdir(exist_ok=True)
    with report.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["category", "file", "line", "candidate"])
        writer.writerows(rows)
    print(f"{state['commit']}   {len(rows)} 处候选位置，需逐项复核。{report}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(f"Git 失败（退出码 {error.returncode}）。检查上方错误；网络恢复后可重新执行 make fetch。")
    except (ValueError, OSError) as error:
        sys.exit(str(error))
