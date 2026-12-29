# Windows 构建与上手指南

[项目首页](README.md) · [宿主参数手册](docs/host.md) · [多弹射与材质路径](docs/path-gi.md) · [第三方依赖](THIRD_PARTY.md)

本指南说明如何在 Windows 上从零完成离线检查、拉取锁定版上游源码、编译双卡 RT64 渲染器与 SM64RT 游戏宿主，并启动游戏。

---

## 1. 环境与硬件准备

请将本仓库放在**无空格、无非 ASCII 字符的短路径**下（例如 `C:\sm64rt-mgpu`），并在 **Visual Studio x64 开发者命令提示符（x64 Native Tools Command Prompt）** 中执行所有命令。

| 项目 | 要求与说明 |
| --- | --- |
| **操作系统** | Windows 10 / 11 64 位（已登录的交互式桌面） |
| **显卡** | 单卡可做对照与开发；双卡需两张支持 D3D12 FL12_1 + DXR 1.0+ 的独立显卡 |
| **C++ 工具链** | Visual Studio + C++ 桌面工具 + Windows SDK（已实测 VS 2026 `v145`；上游默认 `v142`，仅装 `v143` 时可尝试传 `/p:PlatformToolset=v143`） |
| **基础工具** | Git for Windows、64 位 Python（渲染器脚本需 3.10+；构建游戏宿主需 **64 位 Python 3.14** 与 `curl`） |
| **网络与 ROM** | 首次拉取上游源码与 MSYS2/SDL2 工具链需联网；构建游戏宿主需**本机自备匹配的美版 ROM** |

---

## 2. 离线自检（无需显卡与 ROM）

首次检出源码后，建议先运行发布清单检查与离线单元测试，确认本机编译和 Python 环境正常：

```bat
python -B tools\dev\release.py --check
tools\dev\test.cmd
```

- 第一条命令核对发布文件白名单、格式规范与文档相对链接。
- 第二条命令用 MSVC 编译 C++ 核心单元测试并运行全部 Python 单元测试（尚未拉取上游源码时，依赖上游源码的集成测试会自动跳过）。

---

## 3. 拉取上游并构建双卡渲染器

在仓库根目录依次执行，并确认每一步均返回成功：

```bat
rem 1. 按锁文件拉取上游 RT64 渲染器与子模块（保存在 src/sm64rt-legacy-renderer，请保持该目录干净）
python -B tools\phase0\source.py --fetch

rem 2. 应用双卡补丁并生成隔离构建树，随后校验完整性
python -B tools\dev\prepare.py
python -B tools\dev\prepare.py --verify

rem 3. 补跑包含渲染器集成测试的完整测试套件
tools\dev\test.cmd

rem 4. 编译 DXR 物理设备盘点工具与跨卡传输微基准
tools\phase0\inventory.cmd
tools\phase1\build.cmd

rem 5. 编译 RT64 实验版 DLL 与 Sample（按本机安装的 VS 工具集调整 PlatformToolset）
tools\dev\build.cmd /p:PlatformToolset=v145
```

- 上游源码锁定信息见 [renderer.lock.json](docs/renderer.lock.json)。
- 执行 `tools\phase0\inventory.cmd` 后，请查看 `runs/adapters.csv`，确认主显示器归属与两张显卡的物理 PCI 地址（`render_pci`）。
- 如果只需要运行独立的 RT64 Sample 测试而不需要接入游戏，可以直接跳到 [开发指南（docs/dev.md）](docs/dev.md)。

### 可选：构建实验性统一材质路径版本（`--material-pt`）

若希望保留默认构建不变，同时单独编译支持 `--material-pt` 的隔离渲染器 DLL，可执行：

```bat
python -B tools\dev\prepare.py --material-slot || exit /b 1
set /p tree=<build\material-dev-path.txt
msbuild.exe "%tree%\src\RT64.sln" /m /t:Build /p:Configuration=Release /p:Platform=x64 /p:PlatformToolset=v145 || exit /b 1
python -B tools\dev\prepare.py --material-slot --verify
```

---

## 4. 构建 SM64RT 游戏宿主

将下方示例路径替换为你本机合法持有的美版 SM64 ROM 路径。先构建原版宿主，再构建双卡实验宿主：

```bat
if not exist build\tmp mkdir build\tmp
python -B tools\host\setup.py "D:\input\baserom.us.z64"
python -B tools\host\build.py
python -B tools\host\build.py --live
```

- `setup.py` 会按 [packages.json](tools/host/packages.json) 中的固定 SHA-256 下载并校验 MSYS2 / MinGW UCRT64 / SDL2 依赖，解压至 `build/host-sdk`（仅影响构建子进程，不污染系统 `PATH`）。
- 首次构建会先串行编译上游辅助工具，完成后生成原版目录与实验版目录（`build/host-live`）。

---

## 5. 启动与游玩

| 入口命令 | 说明 |
| --- | --- |
| `tools\host\play-dual.cmd --width 3840 --gi 4 --bounces 4 --realtime --probe-worker` | **推荐日常游玩**：原生 4K、多弹射 GI 4/4、30 Hz 实时逻辑、启动前传输预检 |
| `tools\host\play-dual.cmd` | 实验版双卡默认启动（原生 4K、RT64 原版单弹射 GI 8、解除渲染限帧） |
| `tools\host\play-dual.cmd --single` | 实验版单卡启动（与实验双卡共用同一份存档，便于对照） |
| `tools\host\play-dual.cmd --width 3840 --gi 4 --bounces 4 --material-pt --realtime --require-dual` | 实验性统一材质路径追踪模式（需先完成第 3 节的材质槽位构建） |
| `tools\host\play.cmd` | 原版 SM64RT 单卡启动（使用独立存档 `runs/host-play`） |

**首次启动注意事项**：
- 启动时会编译 DXR 着色器并执行两帧预热，短暂黑屏期间请耐心等待，不要重复启动多个实例。
- 性能计时与锁步画质采集必须串行、分开进行；完整参数、缩放窗口、异构选卡与基准测试命令请见 [游戏宿主手册（docs/host.md）](docs/host.md)。

---

## 6. 附：旧版离线迁移包说明

只有当你另备了包含 `build/offline/manifest.json` 的离线迁移包时，才需要执行根目录的 `START-WINDOWS.cmd` 进行离线还原，随后使用 `python -B tools\dev\prepare.py --verify` 核对。

通过 Git 仓库或源码 ZIP 获取的标准发布包均不含离线依赖包与构建目录；请勿将 `build/`、`runs/`、离线迁移包或游戏 ROM 提交到版本库。
