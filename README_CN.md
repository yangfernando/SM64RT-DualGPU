# SM64RT 双 GPU 渲染器（Windows / DXR 双显卡并行路径追踪）

[English](README.md) | **简体中文**

[快速上手与构建](START-HERE.md) · [游戏宿主手册](docs/host.md) · [多弹射 GI 与材质路径追踪](docs/path-gi.md) · [开发路线](docs/roadmap.md) · [变更记录](RELEASE_NOTES.md) · [第三方依赖](THIRD_PARTY.md) · [开源许可](LICENSE)

基于 [SM64RT](https://github.com/DarioSamo/sm64rt) 与 [RT64](https://github.com/DarioSamo/sm64rt-legacy-renderer) 的 **Windows / DirectX 12（DXR）双 GPU 同帧并行路径追踪渲染器**。

无需 SLI 或 NVLink，程序在单进程内直接调度两张独立 DXR 显卡协作渲染**同一帧**的光线追踪负载：副卡通过跨适配器共享堆异步计算并回传分担的屏幕区域，主卡负责全屏合流、时序重投影、空间降噪与最终呈现。项目已完整接入 *Super Mario 64* 游戏主循环，支持原生 4K 自由游玩、关卡切换与实时逻辑解耦。

---

## 核心特性

- **同帧自适应双卡并行**：按屏幕行动态切分全局光照（GI）与局部主射线负载，调度器结合双卡 GPU 时间戳与相机俯仰变化实时调整分界线；副卡采用 **4 段异步回传（RGBA16F）**，使 PCIe 跨卡传输与后续光追计算重叠。
- **主卡集中式时序历史与降噪**：历史重投影与五轮 3×3 空间滤波仅在主卡合流后按全屏坐标统一执行。即使分界线每帧动态移动，也无需在双卡间搬运历史缓冲，天然避免跨卡历史错位。
- **三种光追渲染模式**：
  1. **RT64 原版单弹射 GI**（默认）：保留 RT64 原有直接光与单次弹射 GI，兼顾高帧率与经典观感。
  2. **多次弹射路径追踪 GI**（`--bounces 1..8`）：基于 NEE、MIS 与俄罗斯轮盘赌的多弹射漫反射路径追踪，可选实验性 Phong 光泽反射（`--glossy`）。
  3. **统一材质路径追踪（实验）**（`--material-pt`）：从相机首击起统一采样漫反射、GGX、镜面与电介质折射，支持介质吸收、开放水面、多层透明、发光三角形重要性采样与近似折射焦散。
- **完整的游戏宿主体验**：
  - `--realtime` 模式将 30 Hz 游戏逻辑与渲染线程解耦，重负载下不再拖慢游戏时钟；
  - 支持 4K 内部渲染配小窗口显示（`--window-width` / `F8` 切换 720p 与 1080p）、无边框全屏（`Alt+Enter`）；
  - 支持启动前跨卡传输预检（`--probe-worker`）、自由游玩单卡自动回退，以及用 `--worker-pci` 显式指定异构副卡（异构硬件尚待实测）。
- **严格的画质一致性验证**：在 4K 跨关卡（城堡大厅、BOB、JRB）单卡、正向双卡与反向双卡对照中，96 对原始 GI、滤波结果与最终 RGB 图像**逐字节一致**（[验证报告](reports/host-reverse-20261229.md)）。

---

## 渲染管线架构

两张显卡在同一进程内维护镜像化的场景与加速结构（BVH），每一帧的执行与同步流程如下：

```mermaid
flowchart LR
    subgraph Master["主卡（显示卡 · 负责 [0, splitY)）"]
        M1["全屏 Primary + 直接光照 DI"] --> M2["上部区域 GI / 材质路径追踪"]
    end

    subgraph Worker["副卡（计算卡 · 负责 [splitY, H)）"]
        W1["局部 Primary"] --> W2["下部区域 GI / 材质路径追踪"]
        W2 --> W3["COPY 队列 · 4 段异步导出<br/>跨适配器共享堆 RGBA16F"]
    end

    W3 -- "跨卡 Fence 同步" --> M3["主卡 COPY 导入独立纹理"]
    M2 --> M4["全屏合流 Merge"]
    M3 --> M4
    M4 --> M5["全屏 GI 历史重投影"]
    M5 --> M6["五轮 3×3 空间降噪滤波"]
    M6 --> M7["最终合成与窗口呈现"]
```

- **动态负载均衡**：每帧依据主卡就绪时间与副卡“计算 + 导入完成”时间差，结合相机俯仰预测调整下一帧分界线 `splitY`（详见 [algorithms.md](docs/algorithms.md)）。
- **低开销跨卡通信**：使用三槽跨适配器 `DEFAULT` 共享堆、线性缓冲与双向跨适配器 `ID3D12Fence`，确保两卡 `DIRECT` 与 `COPY` 队列无竞态流水并行（详见 [transport.md](docs/transport.md)）。

---

## 实测性能总览（双 RTX 5090 · 原生 4K）

> **测试环境**：Windows 11、双 RTX 5090（PCIe 5.0 ×8 + ×8，驱动 621.47）、原生 3840×2160（100% 渲染比例），开启 GI 历史重投影与五轮空间降噪。所有对比均使用同一可执行文件与 DLL，单卡通过 `--single` 运行。FPS 仅统计有效光追场景帧（包含进关首帧，排除菜单）。

### 1. 推荐配置 · 实时游玩（30 Hz 游戏逻辑）

实时游玩开启 `--realtime`：当单帧渲染超过 33.3 ms 时，游戏逻辑仍严格按 30 Hz 推进，渲染线程自动取最新快照。*（注：两端绘制的帧快照集合可能不同，实时帧率比仅反映游玩流畅度，不作等量吞吐加速比。）*

| 渲染模式 | 推荐参数 | 单卡 FPS | 双卡 FPS | 大厅场景（单 → 双） | 适用场景与报告 |
| --- | --- | ---: | ---: | ---: | --- |
| **多弹射 GI（日常首选）** | `--gi 4 --bounces 4 --realtime` | 36.01 | **64.27** | 18.56 → **36.48 FPS** | 日常 4K 流畅游玩 · [报告](reports/health-20261229.md) |
| **多弹射 GI（高弹射）** | `--gi 4 --bounces 8 --realtime` | 34.39 | **59.62** | 14.52 → **27.85 FPS** | 更多间接光弹射 · [报告](reports/health-20261229.md) |
| **多弹射 GI（重负载）** | `--gi 8 --bounces 8 --realtime` | 20.29 | **36.34** | ~15 FPS（双卡） | 高采样画质探索 · [首版归档](reports/validation-v1-20261229.md) |
| **统一材质路径（实验）** | `--gi 4 --bounces 4 --material-pt --realtime` | 14.18 | **26.53** | 9.93 → **18.81 FPS** | 统一 BSDF/水面/焦散 · [报告](reports/material-pt-20261229.md) |
| **统一材质路径（高弹射）** | `--gi 4 --bounces 8 --material-pt --realtime` | 12.90 | **24.04** | 8.14 → **15.90 FPS** | 更高反射/折射深度 · [报告](reports/material-pt-20261229.md) |
| **统一材质路径（极限）** | `--gi 8 --bounces 8 --material-pt --realtime` | 6.51 | **12.61** | 3.92 → **8.41 FPS** | 单帧画质对比 · [报告](reports/material-pt-20261229.md) |

### 2. 4K 实时游戏软件延迟

统计从逻辑更新到主卡 Present 后 GPU 完成的应用内延迟（不含外设与显示器扫描，详见[分项报告](reports/health-20261229.md#帧时间和延迟)）：

| GI / 弹射 | 显卡 | 同次 FPS | P50 (ms) | P95 (ms) | P99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| **4 / 4** | 双卡 | 65.03 | **32.36** | **54.93** | 60.54 |
| **4 / 8** | 单 → 双 | 34.39 → 59.62 | 39.79 → **32.63** | 93.65 → **61.29** | 100.81 → 68.33 |
| **8 / 8** | 单 → 双 | 20.31 → 36.54 | 49.98 → **39.48** | 146.10 → **92.18** | 154.22 → 96.20 |

同帧双卡并行将 GI 4/8 与 GI 8/8 的 P95 软件延迟分别直接降低了 **32.36 ms** 与 **53.92 ms**。

### 3. 等量工作量与解限基准（严格配对加速比）

| 基准项目 | 配置 | 单卡 FPS | 双卡 FPS | 配对加速比 | 关键备注与数据 |
| --- | --- | ---: | ---: | ---: | --- |
| **多弹射 GI · 固定工作量（三轮中位数）** | GI 8 / 8 弹射，501 相同有效帧 | 13.33 | **25.22** | **1.895×** | 三轮 1.892× / 1.898× / 1.895×；庭院 1.690×～1.704× · [报告](reports/upload-20261229.md) |
| **RT64 原版单弹射 GI（三轮合并）** | DI 1 / GI 8 / 2 次反射 | 48.77 | **78.61** | **1.61×** | P99 帧间隔 29.45 ms → **19.62 ms**；大厅 1.76× · [报告](reports/uncapped-20261228.md) / [数据](reports/data/uncapped-4k-gi8.json) |
| **RT64 Sample 运动轨迹（独立渲染器）** | DI 8 / GI 32，关闭历史与降噪 | — | — | **1.83×～1.85×** | 相机预测与分段回传测试 · [报告](reports/pose-stream-20261228.md) |

---

## 渲染模式速查

| 模式 | 开启参数 | 首击直接光 / 反射折射 | 间接光与材质特性 | 推荐用途 |
| --- | --- | --- | --- | --- |
| **原版单弹射 GI** | 默认（省略 `--bounces`） | RT64 原生分离管线 | 单次弹射 GI，最高帧率 | 追求 60–90+ FPS 畅玩 |
| **多次弹射 GI** | `--bounces 1..8`（可选 `--glossy`） | RT64 原生分离管线 | 多弹射漫反射路径追踪（NEE + MIS + RR），可选 Phong 高光 | 4K 画质与流畅度最佳平衡 |
| **统一材质路径（实验）** | `--bounces 1..8 --material-pt` | 统一纳入路径追踪 | GGX + Lambert、电介质折射与吸收、开放水面、多层透明、发光面采样、近似焦散 | 前沿路径追踪实验（与 `--glossy` 互斥） |

---

## 快速开始

> 本仓库仅包含本项目源码、补丁、构建脚本与验证工具，**不包含**游戏 ROM、游戏素材、上游二进制或已生成的源码树。构建游戏宿主需由用户在本机自行提供合法持有的美版 ROM。

### 前置条件

- **系统与硬件**：Windows 10/11 64 位，两张支持 DirectX 12 Feature Level 12_1 与 DXR 1.0+ 的独立 GPU（单卡也可运行对照模式）。
- **构建环境**：Visual Studio（MSVC x64 C++ 工具集，已实测 VS 2026 `v145`，支持通过 `/p:PlatformToolset=` 指定版本）、Windows SDK、Git for Windows、Python 3.10+（构建宿主需 64 位 Python 3.14 与 `curl`）。

完整步骤、离线自检与故障排查请参阅 [上手与构建指南（START-HERE.md）](START-HERE.md)。

### 常用启动命令

编译完成后，在仓库根目录运行：

```bat
rem 1. 日常推荐：4K / 多弹射 GI 4 / 4 弹射 + 实时 30 Hz 逻辑 + 启动传输预检
tools\host\play-dual.cmd --width 3840 --gi 4 --bounces 4 --realtime --probe-worker

rem 2. 实验性统一材质路径追踪：4K / GI 4 / 4 弹射（强制双卡）
tools\host\play-dual.cmd --width 3840 --gi 4 --bounces 4 --material-pt --realtime --require-dual

rem 3. 高负载多弹射体验：4K / GI 8 / 8 弹射 + 实时 30 Hz 逻辑
tools\host\play-dual.cmd --gi 8 --bounces 8 --realtime

rem 4. 4K 内部渲染 + 缩小窗口显示（游玩中按 F8 在 720p / 1080p 窗口间切换）
tools\host\play-dual.cmd --width 3840 --window-width 1280 --gi 4 --bounces 4 --realtime

rem 5. 1080p 轻量双卡游玩
tools\host\play-dual.cmd --width 1920 --gi 4 --bounces 4 --realtime

rem 6. 同版本单卡对照（用于对比性能或无副卡时运行）
tools\host\play-dual.cmd --single

rem 7. 原版 SM64RT 单卡入口（使用独立存档，不与实验版混用）
tools\host\play.cmd
```

**常用运行行为提示**：
- 自由游玩时，若未检测到唯一兼容副卡或 `--probe-worker` 预检失败，启动器会自动回退单卡；需强制双卡请附加 `--require-dual`。
- 原生窗口与主屏分辨率一致时，可按 `Alt+Enter` 切换无边框全屏（也可启动时加 `--borderless`）。
- 如需指定不同型号的副卡，请使用 `--worker-pci <PCI地址>`（详见 [宿主手册](docs/host.md)）。

---

## 已知限制与当前边界

项目当前定位为**已通过短时验收的双卡原型**，以下边界仍在持续迭代中（完整跟踪见 [roadmap.md](docs/roadmap.md) 与 [验收清单](docs/验收清单.md)）：

- **进关首帧长帧**：预热后首次进入关卡仍有瞬时卡顿（如 GI 8 双卡进庭院实测最长帧间隔 126.48 ms）。
- **短窗口稳定性**：4K GI 8 / 8 弹射固定工作量虽然整段中位数达 **1.895×**，但 45 个短窗口中有 19 个未达到 1.8×（尤其是庭院场景）。
- **运行时热切换**：目前仅支持启动时确定渲染分辨率与显卡组合，暂不支持运行中修改内部渲染分辨率、热切换单/双卡或设备移除（TDR）后自动恢复。
- **验证覆盖范围**：当前所有游戏实测均来自双 RTX 5090；异构双卡（`--worker-pci`）及三关各 30 分钟的长稳测试尚待完成。
- **旧版 GI 历史差异**：省略 `--bounces` 使用旧版 GI 时，单卡逐样本混合与双卡按批次混合存在细微历史顺序差异（新多弹射积分器与 `--material-pt` 无此问题，单双卡逐字节一致）。

---

## 仓库结构与文档导航

```text
sm64rt-mgpu/
├── src/
│   ├── mgpu_pt_core/          # 通用双卡调度器、通用帧分区接口、跨卡共享堆传输与 GPU 计时
│   └── renderer/              # RT64 渲染管线补丁、双卡适配头文件及着色器
│       └── shaders/
│           ├── path_gi.hlsli      # 多次弹射漫反射路径积分（NEE / MIS / RR / Phong）
│           └── material_pt.hlsli  # 实验性统一材质路径追踪积分器（GGX / 介质 / 水面 / 焦散）
├── tools/
│   ├── host/                  # SM64RT 游戏宿主构建、30 Hz 时钟、启动脚本、基准测试与画质比对
│   ├── dev/                   # 源码生成（prepare.py）、构建入口、Sample 回放与洁净发布打包
│   ├── phase0/                # 上游源码锁拉取与 DXR 物理设备盘点
│   ├── phase1/                # 跨卡传输微基准（transfer_bench）与独立 D3D12 验证后端
│   └── validation/            # 性能统计、回归检测、图像 SSIM/RMSE 与接缝分析
├── tests/                     # C++ 与 Python 自动化单元测试（360+ 用例）
├── docs/                      # 技术专题文档与架构设计
└── reports/                   # 双 RTX 5090 实测数据、画质比对与性能报告
```

### 专题文档索引

| 文档 | 内容说明 |
| --- | --- |
| [START-HERE.md](START-HERE.md) | Windows 完整构建、依赖准备与首次运行步骤 |
| [docs/host.md](docs/host.md) | 游戏宿主启动参数、窗口控制、选卡预检、跑图计时与高级诊断 |
| [docs/path-gi.md](docs/path-gi.md) | 多弹射 GI、统一材质路径追踪（`--material-pt`）与分区对照详解 |
| [docs/algorithms.md](docs/algorithms.md) | 通用帧分区接口 `FramePartitioner`、动态负载均衡与相机姿态预测 |
| [docs/transport.md](docs/transport.md) | D3D12 跨适配器共享堆、三槽同步协议与 `transfer_bench` 微基准 |
| [docs/dev.md](docs/dev.md) | 独立 RT64 Sample 实验、逐行审计与跨版本回放指南 |
| [docs/validation.md](docs/validation.md) | 离线性能回归、Phase 1 预测模型与同帧图像/接缝验证规范 |
| [docs/publishing.md](docs/publishing.md) | 洁净源码快照打包与推送到 GitHub 的标准流程 |
| [THIRD_PARTY.md](THIRD_PARTY.md) | 上游锁定版本、外部工具依赖与版权合规边界 |

> **二次开发提示**：修改渲染器或着色器时，请直接编辑 `src/mgpu_pt_core/` 与 `src/renderer/` 下的头文件和补丁脚本，再通过 `tools/dev/prepare.py` 或 `tools/dev/build.cmd` 重新生成工作树。请勿直接手改 `build/` 下的生成源码，以免下次构建时被覆盖。

---

## 开源许可与法律声明

本仓库中的原创代码、补丁脚本、着色器、测试与文档均采用 **[GNU GPL v3.0 许可证](LICENSE)** 开源。

锁定引用的上游项目（RT64、SM64RT、SDL2 以及可选的 DLSS / NIS / XeSS 子模块等）继续受各自原有许可证约束，详见 [THIRD_PARTY.md](THIRD_PARTY.md)。*Super Mario 64* 为任天堂（Nintendo）注册商标，本仓库不包含亦不分发任何受版权保护的游戏文件。

---

## 开发说明

本项目代码与文档由 **Astra 6.3** 和 **Neon** 编写。
