# SM64RT Dual-GPU (Windows / DXR Multi-GPU Path Tracing)

**English** | [简体中文](README_CN.md)

[Build & Quick Start (CN)](START-HERE.md) · [Host Manual (CN)](docs/host.md) · [Path GI & Material PT (CN)](docs/path-gi.md) · [Roadmap (CN)](docs/roadmap.md) · [Release Notes (CN)](RELEASE_NOTES.md) · [Third-Party Notices (CN)](THIRD_PARTY.md) · [License](LICENSE)

A **Windows / DirectX 12 (DXR) dual-GPU split-frame ray tracing and path tracing renderer** built on top of [SM64RT](https://github.com/DarioSamo/sm64rt) and [RT64](https://github.com/DarioSamo/sm64rt-legacy-renderer).

No SLI or NVLink bridge is required. Within a single process, two independent DXR GPUs collaborate on **the same frame**: the worker GPU traces its dynamically assigned screen region and streams the result back over a cross-adapter shared heap, while the display (master) GPU handles full-frame merging, temporal reprojection, spatial denoising, and presentation. Fully integrated into the *Super Mario 64* game loop with free play, level transitions, and decoupled 30 Hz gameplay logic.

---

## Key Features

- **Same-Frame Adaptive Dual-GPU Parallelism**: Splits Global Illumination (GI) and local primary ray workloads horizontally across two GPUs. An adaptive scheduler dynamically shifts the split line using calibrated GPU timestamps and camera pitch prediction, while the worker streams RGBA16F results back in **4 asynchronous copy segments** to overlap PCIe transfer with ongoing ray tracing.
- **Master-Only Temporal History & Denoising**: Temporal reprojection and 5-pass 3×3 spatial filtering run exclusively on the master GPU after full-frame merge. Even when the split line moves every frame, no history buffers ever cross the PCIe bus.
- **Three Ray Tracing Modes**:
  1. **Stock RT64 Single-Bounce GI** (default): Preserves RT64's original direct lighting and single-bounce GI for maximum frame rate.
  2. **Multi-Bounce Path-Traced GI** (`--bounces 1..8`): Iterative diffuse path integrator using NEE, MIS, and Russian Roulette, with optional experimental Phong glossy bounces (`--glossy`).
  3. **Unified Material Path Tracing (Experimental)** (`--material-pt`): Traces unified paths starting from camera primary hits with Lambert + GGX (VNDF), mirrors, dielectric refraction and Beer-Lambert absorption, open water surfaces, multi-layer transparency, emissive triangle importance sampling, and approximate refractive caustics.
- **Playable Game Host Integration**:
  - `--realtime` decouples the 30 Hz game simulation from rendering so heavy path-tracing loads never slow down gameplay physics;
  - Supports native 4K internal rendering inside a scaled window (`--window-width`, press `F8` to toggle 720p / 1080p) and borderless fullscreen (`Alt+Enter`);
  - Startup 4-frame cross-adapter transfer probe (`--probe-worker`), automatic single-GPU fallback in free play, and explicit heterogeneous worker selection via `--worker-pci` (heterogeneous GPUs not yet hardware-benchmarked).
- **Bit-Exact Cross-Level Verification**: Across 4K Castle Lobby, BOB, and JRB runs comparing single-GPU, forward dual-GPU, and swapped-role dual-GPU setups, 96 pairs of raw GI, filtered GI, and final RGB captures matched **byte-for-byte** ([report](reports/host-reverse-20261229.md)).

---

## Rendering Architecture

Both GPUs maintain mirrored scene geometry and acceleration structures (BVH) in the same process. Per-frame execution and cross-adapter synchronization flow as follows:

```mermaid
flowchart LR
    subgraph Master["Master GPU (Display · Rows [0, splitY))"]
        M1["Full-Screen Primary + Direct Lighting (DI)"] --> M2["Upper Region GI / Material PT"]
    end

    subgraph Worker["Worker GPU (Compute · Rows [splitY, H))"]
        W1["Local Primary"] --> W2["Lower Region GI / Material PT"]
        W2 --> W3["COPY Queue · 4-Segment Export<br/>Cross-Adapter Shared Heap (RGBA16F)"]
    end

    W3 -- "Cross-Adapter Fence" --> M3["Master COPY Import Texture"]
    M2 --> M4["Full-Frame Merge"]
    M3 --> M4
    M4 --> M5["Full-Screen GI Temporal Reprojection"]
    M5 --> M6["5-Pass 3x3 Spatial Denoising"]
    M6 --> M7["Composite & Present"]
```

- **Adaptive Load Balancing**: Adjusts `splitY` each frame from the calibrated delta between master ready time and worker compute-plus-import time, combined with camera horizon prediction ([algorithms.md](docs/algorithms.md)).
- **Zero-Race Cross-Adapter Transport**: Uses a 3-slot cross-adapter `DEFAULT` heap, linear buffers, and bidirectional cross-adapter `ID3D12Fence` signaling across dedicated `DIRECT` and `COPY` queues ([transport.md](docs/transport.md)).

---

## Benchmarks (Dual RTX 5090 · Native 4K)

> **Testbed**: Windows 11, Dual NVIDIA RTX 5090 (PCIe 5.0 ×8 + ×8, driver 621.47), native 3840×2160 (100% render scale), GI temporal reprojection and 5-pass denoising enabled. Single-GPU baselines use the exact same binary and DLL via `--single`. Reported FPS counts active ray-traced gameplay frames (including level-entry first frames, excluding menus).

### 1. Real-Time Gameplay (`--realtime`, 30 Hz Logic Clock)

In `--realtime` mode, gameplay logic stays locked at 30 Hz while the render thread consumes the latest snapshot when behind. *(Because single- and dual-GPU runs may draw different snapshot subsets, real-time FPS reflects playability rather than equal-work speedup.)*

| Rendering Mode | Recommended Flags | Single-GPU FPS | Dual-GPU FPS | Castle Lobby (1× → 2×) | Notes & Report |
| --- | --- | ---: | ---: | ---: | --- |
| **Multi-Bounce GI (Daily Pick)** | `--gi 4 --bounces 4 --realtime` | 36.01 | **64.27** | 18.56 → **36.48 FPS** | Best 4K playability · [report](reports/health-20261229.md) |
| **Multi-Bounce GI (Deep)** | `--gi 4 --bounces 8 --realtime` | 34.39 | **59.62** | 14.52 → **27.85 FPS** | Deeper indirect bounces · [report](reports/health-20261229.md) |
| **Multi-Bounce GI (Heavy)** | `--gi 8 --bounces 8 --realtime` | 20.29 | **36.34** | ~15 FPS (dual) | High-sample exploration · [report](reports/validation-v1-20261229.md) |
| **Unified Material PT (Exp.)** | `--gi 4 --bounces 4 --material-pt --realtime` | 14.18 | **26.53** | 9.93 → **18.81 FPS** | Unified BSDF / water / caustics · [report](reports/material-pt-20261229.md) |
| **Unified Material PT (Deep)** | `--gi 4 --bounces 8 --material-pt --realtime` | 12.90 | **24.04** | 8.14 → **15.90 FPS** | Deeper refraction/reflection · [report](reports/material-pt-20261229.md) |
| **Unified Material PT (Max)** | `--gi 8 --bounces 8 --material-pt --realtime` | 6.51 | **12.61** | 3.92 → **8.41 FPS** | High-quality reference · [report](reports/material-pt-20261229.md) |

### 2. Real-Time Software Latency (Native 4K)

In-app latency from logic update to primary GPU completion after Present (excludes controller & display scanout; [full breakdown](reports/health-20261229.md#帧时间和延迟)):

| GI / Bounces | GPUs | FPS | P50 (ms) | P95 (ms) | P99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| **4 / 4** | 2 | 65.03 | **32.36** | **54.93** | 60.54 |
| **4 / 8** | 1 → 2 | 34.39 → 59.62 | 39.79 → **32.63** | 93.65 → **61.29** | 100.81 → 68.33 |
| **8 / 8** | 1 → 2 | 20.31 → 36.54 | 49.98 → **39.48** | 146.10 → **92.18** | 154.22 → 96.20 |

Same-frame dual-GPU rendering cuts P95 latency by **32.36 ms** at GI 4/8 and **53.92 ms** at GI 8/8.

### 3. Fixed-Work & Uncapped Benchmarks (Paired Speedup)

| Benchmark | Settings | Single-GPU FPS | Dual-GPU FPS | Paired Speedup | Notes & Data |
| --- | --- | ---: | ---: | ---: | --- |
| **Multi-Bounce GI · Fixed Work (3-run median)** | GI 8 / 8 bounces, 501 identical frames | 13.33 | **25.22** | **1.895×** | Runs: 1.892× / 1.898× / 1.895×; Courtyard 1.690×–1.704× · [report](reports/upload-20261229.md) |
| **Stock RT64 Single-Bounce GI (3-run pooled)** | DI 1 / GI 8 / 2 reflections | 48.77 | **78.61** | **1.61×** | P99 frame time 29.45 ms → **19.62 ms**; Lobby 1.76× · [report](reports/uncapped-20261228.md) / [data](reports/data/uncapped-4k-gi8.json) |
| **Standalone RT64 Sample (Motion Trajectories)** | DI 8 / GI 32, no history/denoise | — | — | **1.83×–1.85×** | Pose prediction + streamed copy · [report](reports/pose-stream-20261228.md) |

---

## Rendering Modes Overview

| Mode | Flags | Primary DI / Reflections / Refractions | Indirect & Material Model | Best For |
| --- | --- | --- | --- | --- |
| **Stock Single-Bounce GI** | Default (omit `--bounces`) | Original RT64 split passes | Single-bounce GI, highest FPS | 60–90+ FPS smooth play |
| **Multi-Bounce GI** | `--bounces 1..8` (optional `--glossy`) | Original RT64 split passes | Diffuse path tracing (NEE + MIS + RR), optional Phong glossy | Best 4K quality/FPS balance |
| **Unified Material PT (Exp.)** | `--bounces 1..8 --material-pt` | Unified in path tracer | Lambert + GGX, dielectric absorption, open water, multi-layer alpha, emissive triangles, approx. caustics | Cutting-edge path tracing (mutually exclusive with `--glossy`) |

---

## Quick Start

> **Important**: This repository contains only our source code, patches, build scripts, and validation tools. It **does not** include any Nintendo ROMs, extracted game assets, upstream binaries, or generated build trees. Building the game host requires your own legally obtained US *Super Mario 64* ROM.

### Prerequisites

- **OS & Hardware**: Windows 10/11 64-bit, two discrete GPUs supporting DirectX 12 Feature Level 12_1 and DXR 1.0+ (single-GPU execution is supported via `--single`).
- **Toolchain**: Visual Studio with MSVC x64 C++ tools (verified with VS 2026 `v145`; specify `/p:PlatformToolset=` as needed), Windows SDK, Git for Windows, Python 3.10+ (**64-bit Python 3.14** and `curl` required for building the SM64RT host).

For full step-by-step build instructions, offline self-checks, and troubleshooting, see [START-HERE.md](START-HERE.md).

### Common Launch Commands

After building, run from the repository root:

```bat
rem 1. Daily recommendation: 4K / Multi-Bounce GI 4 / 4 bounces + 30 Hz realtime + startup probe
tools\host\play-dual.cmd --width 3840 --gi 4 --bounces 4 --realtime --probe-worker

rem 2. Experimental unified material path tracing: 4K / GI 4 / 4 bounces (strict dual-GPU)
tools\host\play-dual.cmd --width 3840 --gi 4 --bounces 4 --material-pt --realtime --require-dual

rem 3. Heavy multi-bounce preset: 4K / GI 8 / 8 bounces + 30 Hz realtime
tools\host\play-dual.cmd --gi 8 --bounces 8 --realtime

rem 4. Native 4K internal render in a smaller window (press F8 in-game to toggle 720p / 1080p)
tools\host\play-dual.cmd --width 3840 --window-width 1280 --gi 4 --bounces 4 --realtime

rem 5. Lightweight 1080p dual-GPU play
tools\host\play-dual.cmd --width 1920 --gi 4 --bounces 4 --realtime

rem 6. Same-build single-GPU baseline (shares experimental save slot)
tools\host\play-dual.cmd --single

rem 7. Stock single-GPU SM64RT (isolated save slot)
tools\host\play.cmd
```

**Runtime Tips**:
- In free play, if no unique compatible worker GPU is found or `--probe-worker` fails, the launcher automatically falls back to single-GPU mode. Add `--require-dual` to enforce dual-GPU startup.
- When internal resolution matches the primary monitor, press `Alt+Enter` (or pass `--borderless`) to toggle borderless fullscreen.
- To explicitly target a different-model worker GPU, pass `--worker-pci <PCI_ADDR>` (see [docs/host.md](docs/host.md)).

---

## Known Limitations

This project is an experimental prototype validated on short-duration dual RTX 5090 workloads (full tracking in [docs/roadmap.md](docs/roadmap.md)):

- **Level-Entry Hitching**: First frames upon entering a level still show long frame intervals even after warmup (e.g., 126.48 ms max frame interval entering Courtyard at 4K GI 8).
- **Short-Window Variance**: While 4K GI 8 / 8-bounce fixed-work median speedup reaches **1.895×**, 19 of 45 short windows fall below 1.8× (notably in Courtyard).
- **No Runtime Hot-Swapping**: Internal resolution and GPU roles are fixed at launch; dynamic internal resolution changes, hot switching between single/dual GPU, and device-lost (TDR) auto-recovery are not yet implemented.
- **Hardware & Soak Coverage**: All gameplay benchmarks so far come from dual RTX 5090 systems; heterogeneous GPU combinations (`--worker-pci`) and 30-minute per-level soak tests remain pending.
- **Legacy GI History Order**: When omitting `--bounces`, stock single-GPU blends history per sample whereas dual-GPU blends per batch, producing minor differences (resolved in multi-bounce GI and `--material-pt`, both byte-exact).

---

## Repository Layout

```text
sm64rt-mgpu/
├── src/
│   ├── mgpu_pt_core/          # Generic FramePartitioner, GI scheduler, cross-adapter transfer & timing
│   └── renderer/              # RT64 pipeline patches, dual-GPU headers, and HLSL shaders
│       └── shaders/
│           ├── path_gi.hlsli      # Multi-bounce diffuse path integrator (NEE / MIS / RR / Phong)
│           └── material_pt.hlsli  # Experimental unified material path tracer (GGX / media / water / caustics)
├── tools/
│   ├── host/                  # SM64RT host build, 30 Hz pacing, launchers, benchmarks & image diff tools
│   ├── dev/                   # Source patching (prepare.py), MSBuild wrapper, Sample runner & release packager
│   ├── phase0/                # Pinned upstream fetcher & DXR physical adapter inventory
│   ├── phase1/                # Cross-adapter transfer microbenchmark & standalone D3D12 verifier
│   └── validation/            # Offline performance regression, Phase 1 predictor & seam/SSIM validator
├── tests/                     # Automated C++ and Python unit test suite (360+ tests)
├── docs/                      # Architecture, host manual, transport protocol & validation guides (CN)
└── reports/                   # Dual RTX 5090 benchmark reports, SVG charts & JSON datasets (CN)
```

> **Development Note**: When modifying the renderer or shaders, edit the headers and patch scripts under `src/mgpu_pt_core/` and `src/renderer/`, then regenerate the workspace via `tools/dev/prepare.py` or `tools/dev/build.cmd`. Manual edits inside `build/` will be overwritten.

---

## License & Legal Notice

Original code, patch scripts, shaders, tests, and documentation in this repository are licensed under the **[GNU General Public License v3.0](LICENSE)**.

Pinned upstream projects ([RT64](https://github.com/DarioSamo/sm64rt-legacy-renderer), [SM64RT](https://github.com/DarioSamo/sm64rt), SDL2, and optional vendor SDK submodules such as DLSS, NIS, and XeSS) remain subject to their respective licenses — see [THIRD_PARTY.md](THIRD_PARTY.md). *Super Mario 64* is a trademark of Nintendo; no copyrighted game files are included or distributed here.

---

## Development Credits

The code and documentation in this repository were written by **Astra 6.3** and **Neon**.
