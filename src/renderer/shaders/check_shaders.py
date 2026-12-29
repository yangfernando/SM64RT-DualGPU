"""Offline regression of the injected expressions. This does not compile DXIL."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from patch_shaders import apply

PROJECT = Path(__file__).resolve().parents[3]
SOURCE = PROJECT / "src/sm64rt-legacy-renderer/src/rt64lib"
CXX = os.environ.get("CXX", "g++")


def preprocess(root, name):
    # Strict C mode makes the skipped C++ raw strings in RT64's shared
    # headers behave as in HLSL. Suppress the unmatched-quote warnings.
    return subprocess.check_output(
        [CXX, "-E", "-P", "-w", "-x", "c", "-std=c11", root / "shaders" / name],
        text=True,
    )


def section(text, start, end):
    first = text.index(start)
    return text[first:text.index(end, first)]


def check(tmp):
    lib = tmp / "rt64lib"
    shutil.copytree(SOURCE / "shaders", lib / "shaders")
    (lib / "private").mkdir()
    for name in ("rt64_view.h", "rt64_shader.cpp", "rt64_shader_hlsli.h"):
        shutil.copyfile(SOURCE / "private" / name, lib / "private" / name)
    apply(tmp)

    for name in ("Primary", "Indirect", "Reflection", "Refraction"):
        shader = name + "RayGen.hlsl"
        before = preprocess(SOURCE, shader)
        after = preprocess(lib, shader)
        if section(before, "float3 ComputeLight(", "float3 ComputeLightsRandom(") != section(
                after, "float3 ComputeLight(", "float3 ComputeLightsRandom("):
            raise RuntimeError(f"unintended sample scheduling change in {shader}")

    primary = preprocess(lib, "PrimaryRayGen.hlsl")
    if ("mgpuGlobalRow(localIndex.y, DispatchRaysDimensions().y)" not in primary
            or "getHitBufferIndex(hit, localIndex, DispatchRaysDimensions().xy)" not in primary
            or "uint2 launchDims = (uint2)resolution.xy;" not in primary):
        raise RuntimeError("incorrect cropped Primary projection or scratch indexing")
    shader = preprocess(lib, "DirectRayGen.hlsl")
    if shader.count("gDirectLightAccum[outputIndex]") != 2 or "gInstanceId[launchIndex]" not in shader:
        raise RuntimeError("incorrect DI pixel indexing")
    hit = (lib / "private/rt64_shader.cpp").read_text(encoding="utf-8")
    surface, shadow = hit.split("void RT64::Shader::generateShadowHitGroup(")
    if surface.count("mgpuGlobalRow(") != 1 or shadow.count("mgpuGlobalRow(") != 1:
        raise RuntimeError("unexpected any-hit remapping")
    gi = preprocess(lib, "IndirectRayGen.hlsl")
    if (gi.count("gIndirectLightAccum[outputIndex]") != 3 or
            "getHitBufferIndex(hit, localIndex, launchDims)" not in gi or
            "getCosHemisphereSampleBlueNoise(launchIndex," not in gi):
        raise RuntimeError("incorrect GI pixel or scratch indexing")

    # The row and sample scheduling expressions use only scalar operations
    # common to C++ and HLSL. Compile those exact fragments into a CPU test.
    fragments = {
        "row.inc": section(shader, "uint mgpuGlobalRow(", "\n}") + "\n}",
        "counts.inc": section(shader, "const bool splitShadow", "float lLambertFactor"),
        "owner.inc": section(shader, "const bool takeShadow", "if (checkShadows"),
        "visibility.inc": section(shader, "if (takeShadow)", "samples--;"),
    }
    for name, text in fragments.items():
        (tmp / name).write_text(text, encoding="utf-8")

    binary = tmp / "partition-shaders"
    subprocess.run([CXX, "-std=c++17", "-Wall", "-Wextra", "-Wpedantic", "-Werror",
                    "-I", PROJECT / "src/mgpu_pt_core", "-I", lib, "-I", tmp,
                    PROJECT / "tests/partition_shaders.cpp", "-o", binary], check=True)
    subprocess.run([binary], check=True)


if __name__ == "__main__":
    build = PROJECT / "build"
    build.mkdir(exist_ok=True)
    os.environ["TMPDIR"] = str(build)
    with tempfile.TemporaryDirectory(dir=build) as temp:
        check(Path(temp))
