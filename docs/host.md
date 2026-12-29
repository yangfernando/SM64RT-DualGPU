# Windows 游戏宿主使用与测试手册

[项目首页](../README.md) · [构建指南](../START-HERE.md) · [多弹射与材质路径](path-gi.md) · [验收清单](验收清单.md)

本手册涵盖 SM64RT 游戏宿主（[上游版本 `20e618b7`](https://github.com/DarioSamo/sm64rt/tree/20e618b75ae4a6810bd92ac6a937cb167517aac5)，启用 `EXTERNAL_DATA` 与 RT64 后端）的完整构建、日常游玩参数、多卡/异构选卡、窗口控制，以及自动化基准测试与底层画质诊断命令。

> **安全边界**：构建目录（`build/`）包含本机游戏数据与编译环境，严禁提交到版本库或打包进发布快照。请仅在本机使用自己合法持有的美版 ROM 输入。

---

## 1. 快速游玩入口

### 原版单卡入口

直接双击或运行 [play.cmd](../tools/host/play.cmd)（执行 `build/host-src/build/us_pc/sm64.us.f3dex2e.exe` 与原配 `rt64lib.dll`）：
- 首次默认 1920×1080、60 FPS 目标、开启垂直同步、球形灯、GI 与降噪、关闭超分；
- 配置与玩家存档独立保存在 `runs/host-play`，不与双卡实验版混用，且不会被启动脚本覆盖。

### 实验版双卡 / 单卡入口

通过 [play-dual.cmd](../tools/host/play-dual.cmd) 启动（程序部署于 `build/host-live`，`--material-pt` 部署于 `build/host-live-material`；玩家存档与首次生成的配置保存在 `runs/host-live-play`）：

```bat
rem 日常推荐（双 RTX 5090）：4K、多弹射 GI 4 / 4 弹射、30 Hz 实时逻辑、启动传输预检
tools\host\play-dual.cmd --width 3840 --gi 4 --bounces 4 --realtime --probe-worker

rem 重负载体验：4K、GI 8 / 8 弹射、保持 30 Hz 游戏逻辑
tools\host\play-dual.cmd --gi 8 --bounces 8 --realtime

rem 实验性统一材质路径追踪（强制双卡，需先构建材质槽位 DLL）
tools\host\play-dual.cmd --width 3840 --gi 4 --bounces 4 --material-pt --realtime --require-dual

rem 默认实验版双卡（原生 4K、RT64 原版单弹射 GI 8、解除渲染限帧）
tools\host\play-dual.cmd

rem 1080p 内部渲染
tools\host\play-dual.cmd --width 1920

rem 4K 内部渲染 + 720p 小窗口显示（游玩中按 F8 在 720p / 1080p 间切换）
tools\host\play-dual.cmd --width 3840 --window-width 1280 --gi 4 --bounces 4 --realtime

rem 同版本单卡对照（保留同一份实验存档）
tools\host\play-dual.cmd --single
```

**默认游玩行为说明**：
- 默认 3840×2160 原生渲染（100% 比例）、DI 1、GI 8、最多 2 次反射、开启 GI 历史重投影与五轮空间降噪、关闭垂直同步并解除渲染帧率上限（`--target 0`），游戏逻辑保持 30 Hz，解除上限时 `F4` 不会加速模拟。
- 启动时会编译 DXR 着色器并绘制 2 帧预热，短暂黑屏期间请勿重复启动第二个实验进程。
- 菜单及无光追实例帧由主卡显示，进入关卡后自动启用双卡。正常键鼠、手柄、选档和暂停均保留，按 `Alt+F4` 或关闭窗口退出。
- 实验版固定启动时的渲染分辨率，运行中不提供任意窗口拉伸或 `F1` 检查器；已有的 `host.txt` 按键与音量设置会保留，仅显式传 `--target` 时才覆盖保存的目标帧率。

---

## 2. 核心启动参数速查

| 参数 | 说明 | 约束与备注 |
| --- | --- | --- |
| `--width <px>` | 内部渲染宽度（如 `1920`、`3840`），默认 `3840` | 按 16:9 计算高度，启动后固定 |
| `--window-width <px>` | 显示窗口宽度（如 `1280`），保留高分辨率内部渲染 | DXGI 缩放呈现；游戏中按 `F8` 切换 720p / 1080p；不能与 `--borderless` 或固定工作量测试同用 |
| `--borderless` | 以无边框全屏启动 | 需主屏分辨率与内部渲染尺寸一致；游戏中可用 `Alt+Enter` 切换窗口/无边框（缩放窗口禁用） |
| `--gi <1..32>` | 每有效像素的 GI 路径样本数 | 默认 `8`；推荐日常 `4` |
| `--bounces <1..8>` | 启用多次弹射路径追踪并指定最大弹射深度 | 省略时沿用 RT64 原版单弹射 GI |
| `--glossy` | 在 `--bounces` 模式下启用实验性间接 Phong 高光 | 与 `--material-pt` 互斥 |
| `--material-pt` | 启用实验性统一材质路径追踪（含首击、水面、透明、焦散） | 必须同时指定 `--bounces 1..8`，与 `--glossy` 互斥；优先读取 `build/material-dev-path.txt` |
| `--realtime` | 30 Hz 逻辑与渲染解耦；渲染忙时替换尚未绘制的旧快照 | 与 `--fixed-work`、`--capture` 及正值 `--target` 互斥；不用于计算等量加速比 |
| `--target <0\|30\|60\|120\|240>` | 渲染帧率上限；默认 `0`（解限并忽略旧配置中的 VSync） | 正值恢复旧版插值步进与跳帧策略；`--capture` 强制 30 Hz 锁步 |
| `--single` | 同版本仅主卡运行 | 与 `--worker-pci`、`--require-dual` 互斥 |
| `--probe-worker` | 启动前执行 4 帧跨卡传输预检（含首次三槽回绕） | 默认关闭，会略微增加启动耗时；结果记入 `plan.json` 的 `worker_probe` |
| `--require-dual` | 强制双卡启动，禁止选卡或预检失败后回退单卡 | 脚本测试（`--test`）默认强制双卡 |
| `--worker-pci <addr>` | 显式指定不同型号的副卡物理 PCI 地址（如 `03:00.0`） | 自动启用 `--require-dual --probe-worker`；异构硬件尚待实测 |
| `--partition <mode>` | 双卡分区模式：`adaptive`（默认）、`bottom`、`stripe64`、`stripe128`、`sample` | `bottom` 可配 `--worker-percent`（默认 50）；`sample` 需多弹射且 `--gi >= 2` |

---

## 3. 设备选择、启动预检与异构副卡

### 自动选卡与回退机制

实验启动器在启动时调用 `build/dxr_inventory.exe` 与 `build/transfer_bench.exe` 实时枚举硬件：
- **主卡**：主显示器所在的 DXR 显卡（主卡不明确时中止）。
- **副卡（自动模式）**：选择与主卡**同型号**、且**渲染物理 PCI 地址（`render_pci`）不同**的唯一兼容显卡（同一物理卡的多个 LUID 不会被误判为双卡）。
- **回退策略**：自由游玩时，若找不到唯一兼容副卡或 `--probe-worker` 预检失败，会自动回退至主卡单卡启动（`plan.json` 的 `fallback` 字段会记录）。携带 `--require-dual` 或 `--test` 时则直接报错退出。预检仅覆盖启动前故障，无法恢复运行中的驱动/设备丢失。

### 显式指定不同型号的副卡（`--worker-pci`）

先枚举本机所有适配器，找出 `device8_fl12_1_dxr=1` 且与主屏卡 `render_pci` 不同的副卡地址（将下例的 `03:00.0` 替换为实际地址）：

```bat
build\transfer_bench.exe --list
tools\host\play-dual.cmd --worker-pci 03:00.0 --width 1920
```

如需运行带资源与设备审计的隔离验证：

```bat
python -B tools/host/live.py --test mixed-gpu-01 --worker-pci 03:00.0 --width 1280 --ticks 240 --capture 1 --capture-start 235 --audit-resources --audit-devices
python -B tools/host/check_live.py runs/mixed-gpu-01
```

- `--worker-pci` 自动开启 `--require-dual --probe-worker`；地址不存在、候选不唯一、与主卡共用物理地址或预检失败均会中止。
- 在脚本采图中配合 `--reverse-pair` 交换主副角色时，仍传入同一个 PCI 地址，交换后该地址对应本轮主卡。

---

## 4. 从本地 ROM 构建游戏宿主

需 64 位 Python 3.14、Git、curl 以及无空格短路径（首次拉取 MSYS2 / MinGW UCRT64 / SDL2 依赖需联网，所有包均按 [packages.json](../tools/host/packages.json) 与脚本内固定 SHA-256 校验，解压到 `build/host-sdk`，仅在构建子进程配置 `PATH`）：

```bat
python -B tools\host\setup.py "D:\input\baserom.us.z64"
python -B tools\host\build.py
python -B tools\host\build.py --live
```

- 首次构建先串行编译上游 `tools`（规避 `tabledesign` 与 `libaudiofile` 并行依赖问题），使用 GCC 16.2（`gnu11` / `gnu++17`）。
- 如需原版探针或早期桥接实验可执行文件，可额外运行 `python -B tools\host\build.py --probe`、`--bridge` 或 `--capture`。

---

## 5. 自动化基准测试与画质锁步验证

### 标准重建与成对复测流程

在 VS x64 开发者命令提示符执行（每次测试使用全新的运行号，单卡与双卡串行运行，计时与采图严格分开）：

```bat
rem 1. 重建工具与实验宿主
tools\phase0\inventory.cmd
tools\phase1\build.cmd
tools\dev\build.cmd /p:PlatformToolset=v145
python -B tools\host\build.py --live
cl /nologo /std:c++17 /EHsc /O2 /W4 /Fobuild\compare.obj /Febuild\compare.exe tools\host\compare.cpp

rem 2. 锁步画质对照（强制 30 Hz，每 60 逻辑帧抓取一次原始 GI 与最终 PPM）
python -B tools\host\live.py --test new-img-dual --ticks 1080 --capture 60
python -B tools\host\live.py --test new-img-single --ticks 1080 --capture 60 --single
python -B tools\host\check_live.py runs\new-img-dual --reference runs\new-img-single

rem 3. 解限/固定工作量性能对照（不含 --capture）
python -B tools\host\live.py --test new-time-dual --ticks 1120
python -B tools\host\live.py --test new-time-single --ticks 1120 --single
python -B tools\host\benchmark.py --pair runs\new-time-single runs\new-time-dual --out runs\new-time-dual\pair.json
```

**测试宿主与路线说明**：
- 正常游玩运行 `host_live.exe`；带 `--test` 默认运行独立链接的 `host_route.exe`（共用渲染对象文件，在隔离存档内静音模拟手柄跳转，跳过开场并在庭院、大厅、后院间循环，不向桌面注入按键）。
- 可通过 `--scene bob` / `jrb` / `lobby` 指定单关卡环视路线，`--natural` 运行无脚本待机演示，`--no-warmup` 测量无预热开销。

### 统计口径与门槛

- **吞吐与加速比（`benchmark.py`）**：可重复传入 `--pair <单卡> <双卡>`。统计区间为 `active`（逐帧核验 GI 与降噪提交，包含进关首帧，排除菜单与空场景）。常规解限对照要求逻辑平均频率 `30 ± 0.03 Hz` 且 `missing_updates == 0`；`--fixed-work` 要求每次更新恰好画 1 帧；`--realtime` 仅能用 `check_live.py` 单独分析（在 `clock.snapshot_gaps` 查看替换事件与最长连续替换段）。
- **分关卡短窗口（`windows.by_level`）**：每次进关从第 6 次关内更新起，取最多 7 个互不重叠的 30 次更新窗口，`above_1_8` 统计严格大于 1.8× 的窗口数。
- **锁步画质（`--capture N`）**：每对 4K 单双卡快照约占 182 MB。`--reference` 默认要求每帧 SSIM ≥ 0.995，同时统计整幅及动态分界线上下各 16 行接缝误差；`--exact` 要求最终 RGB、原始 GI 与历史长度逐字节一致。连续采图（`--capture 1 --capture-start <tick>`，每次最多 24 帧）还会计算相邻未重置帧的 `temporal_rmse` 与 `gi_temporal_rmse`：

```bat
python -B tools\host\live.py --test trace-d --width 1920 --gi 3 --bounces 4 --ticks 271 --capture 1 --capture-start 260
python -B tools\host\live.py --test trace-s --width 1920 --gi 3 --bounces 4 --ticks 271 --capture 1 --capture-start 260 --single
python -B tools\host\check_live.py runs\trace-d --reference runs\trace-s --exact --max-gi-rmse 0 --max-gi-temporal-rmse 0 --max-gi-seam-temporal-rmse 0
```

- **同预算分区汇总（`partition_report.py`）**：在相同 `--fixed-work` 参数下分别跑单卡及各分区策略后，可用以下命令汇总对比（不修改输入目录）：

```bat
python -B tools/host/partition_report.py --reference runs/ref-s runs/ref-adaptive runs/ref-stripe64 runs/ref-stripe128 runs/ref-bottom runs/ref-sample
```

---

## 6. 高级诊断、审计开关与长稳测试

> 以下开关仅用于 `--test` 隔离实验与排障（不用于性能计时或自由游玩）。编译所需 C++ 辅助工具前请先执行 `tools\dev\test.cmd`。

### 6.1 传输与分区消融开关（须配合 `--fixed-work` 或 `--capture`）

| 选项 | 适用分区 | 作用与说明 |
| --- | --- | --- |
| `--full-primary` | `bottom` | 副卡切换为全屏 Primary（GI 仍只算底部区域） |
| `--copy-segments <1\|4>` | `bottom` | 固定 Primary，仅切换复制分段数 |
| `--direct-copy` | `bottom` | 在两端 DIRECT 队列而非独立 COPY 队列提交跨卡复制 |
| `--no-stream` | `adaptive` | 保留姿态预测与 4 段复制，但等副卡全部 GI 完成后再开始导出 |
| `--fast-rebalance` | `adaptive` | 副卡吞吐恢复时将单帧反馈步长上限从 16% 放宽至 36%（需 GI ≥ 4、弹射 ≥ 2，与 `--no-stream` 互斥） |
| `--packed-gi` / `--round-gi` | `bottom`、`stripe64`、`stripe128` | 多弹射测试中改用 R11G11B10_FLOAT 回传（有损，负值截断为零，按命中 ID 恢复 Alpha）；`--round-gi` 启用就近偶数舍入 |

日志中的 `pipeline` 与 `transport` 会记录 `prior_gap_ms`、`submit_ms`、`present_ms`、`drain_ms`、`render_ms`、两端 CPU 细项（`setup` / `update` / `record` / `execute`、`rtpso_ms`、TLAS/实例/堆/SBT 更新）以及 `early_export_fraction`、`early_import_fraction`、`post_gi_wait` 等指标。

### 6.2 专项审计开关速查

| 审计目标 | 启用开关 / 工具 | 核验内容与参考报告 |
| --- | --- | --- |
| **宿主资源与 DXR 槽位** | `--audit-resources --audit-devices --audit-bindings` | 核对场景/视图/纹理/网格/实例生命周期（`resources.csv`）、SceneBVH/TLAS/SBT 一致性（`gpu.devices.csv`）及逐槽实例映射（`gpu.slots.csv`） · [bindings](../reports/bindings-20261229.md) / [dxr-slots](../reports/dxr-slots-20261229.md) |
| **主射线与导入 Alpha** | `--audit-primary --audit-import` | 逐位比对两端实例 ID、投影深度、着色法线（`primary_diff.exe`）及合流前导入纹理 Alpha（`gi_range.exe`） |
| **动态分区与 GI 历史** | `--audit-history`（配 `--audit-primary --audit-import`） | 读回当前批次、上帧历史与运动向量（每 4K 帧约 165.9 MB），用 `history_diff.exe` 逐位核对重投影与合流 · [history](../reports/history-20261229.md) |
| **五轮滤波与本地归档** | `--audit-filter` / `archive_validation.py` | 检查 SRV/UAV/计算表绑定并抓取滤波结果（`gpu-N-filtered.rgba16f`）；`archive_validation.py` 可将 6 组同版运行归档至 `build/` · [validation-v1](../reports/validation-v1-20261229.md) |
| **相机姿态与天空贴图** | `--audit-camera`、`--audit-entry-history`、`--audit-textures`、`--level-camera` | 核对限帧/无上限进关及切镜插值与子帧历史复用、天空贴图双卡绑定（配合 `camera.py --entry` / `--cut`） · [camera](../reports/camera-20261229.md) / [textures](../reports/textures-20261229.md) |
| **主副卡互换验证** | `--reverse-pair` + `check_reverse.py` | 交换两张卡的主副角色并验证 4 帧预检，对照单卡、正向双卡与反向双卡（`--courtyard-cut` 查后院切镜） · [host-reverse](../reports/host-reverse-20261229.md) |
| **实时延迟与显存健康** | `--realtime --audit-health` | 逐帧记录 `gpu.health.csv`（DXGI 进程显存预算/用量、逻辑到呈现延迟与 `gap_resets`） · [health](../reports/health-20261229.md) |
| **快照替换复现** | `--snapshot-gap N` | 在第 `N`、`N+1` 次更新故意跳过领取并于第 `N+2` 次覆盖，确定性复现实时模式的历史重置与分区保留 |
| **周期暗点与旧版批次历史** | `periodic_dots.py --sequence` / `--batch-history` | 检测 64×64 网格周期暗点峰值；旧版 GI 单卡加 `--batch-history` 对齐双卡批次混合顺序 · [lighting](../reports/lighting-20261229.md) |
| **无边框切换与回退演练** | `--cycle-borderless` / `check_fallback.py` | 第 245/300 次更新自动切换窗口与无边框；`check_fallback.py` 模拟预检失败验证自由游玩单卡回退 |
| **切镜均衡收敛分析** | `convergence.py` | 分析姿态突变与历史重置后恢复至相对时差 `< 5%` 连续 3 帧所需的帧数 |

### 6.3 关卡长稳测试（`soak.py`）

```bat
rem 默认：双卡 4K、GI 2、4 次弹射，依次在 bob / jrb / lobby 各持续运行 1800 秒
python -B tools/host/soak.py local-soak-01

rem 短测示例（仅 jrb，10 秒）
python -B tools/host/soak.py local-soak-short --scenes jrb --seconds 10

rem 运行中只读查询状态或 60 秒滑窗审计
python -B tools/host/soak.py local-soak-01 --status
python -B tools/host/soak.py local-soak-01 --audit
```

- 依赖 `nvidia-smi`，每 15 秒记录 GPU 利用率、显存与温度；每关使用独立存档。
- 如需安全中止，在 `runs/<批次名>/` 下创建空文件 `STOP`，宿主每 30 帧检查一次并正常退出（被取消的批次不计入正式长稳通过结论）。

---

## 7. 附：原配单卡复核与早期演示协议（`tools/host/run.py`）

### 原配 DLL 隔离复核

关闭手动游戏后，可通过独立探针 `host_probe.exe` 核对原版 EXE、资源包与原配 `rt64lib.dll` 完整性并采集原生开场演示单卡计时（仅统计关卡第 60～300 次逻辑更新，目标 120 FPS）：

```bat
python -B tools/host/run.py stock-check-1 --mode stock --width 3840 --target 120
```

### 早期桥接演示协议（`host_bridge.exe` / `host_capture.exe`）

`tools/host/run.py` 保留了早期开场演示的双卡接入协议（部署在 `build/host-lab`，固定 DI 1、无历史 GI、无降噪、允许撕裂；**不可**直接与 `live.py` 或原版单卡的帧率混算）：

```bat
python -B tools\host\build.py --bridge
python -B tools\host\build.py --capture
set "M=00000000-000161A5"
set "W=00000000-0001977E"
python -B tools\host\run.py ref-1 --mode single --master %M% --worker %W% --width 1280 --target 30 --capture
python -B tools\host\run.py pose-1 --mode adaptive --master %M% --worker %W% --width 1280 --target 30 --capture
python -B tools\host\compare.py runs\ref-1 runs\pose-1
```
