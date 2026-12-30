# 第三方依赖与分发边界声明

[项目首页（EN）](README.md) · [项目首页（中文）](README_CN.md) · [构建指南](START-HERE.md) · [发布流程](docs/publishing.md) · [开源许可](LICENSE)

本仓库仅包含双 GPU 调度与渲染适配代码、补丁脚本、构建与验证工具、版本锁文件及实测报告，**不随仓库分发任何上游源码副本、编译产物、第三方二进制或受版权保护的游戏数据**。

本仓库中的原创适配代码、着色器、测试与文档采用 [GNU GPL v3.0 许可证](LICENSE) 开源；各上游项目与第三方工具链的许可协议及使用条款仍以对应锁定版本随附的许可证文件为准。如进行二次分发，请遵守对应上游许可证与第三方声明要求。

---

## 锁定依赖清单

| 组件 | 锁定版本 / 来源 | 获取与校验方式 | 本机用途 |
| --- | --- | --- | --- |
| **SM64RT Legacy Renderer (RT64)** | [`47d6033ce6a8`](https://github.com/DarioSamo/sm64rt-legacy-renderer/tree/47d6033ce6a89bcd45391242cee0367ce8c0bdf3)（含 DLSS / NVIDIA Image Scaling / XeSS 子模块） | 锁定于 [renderer.lock.json](docs/renderer.lock.json)，由 [source.py](tools/phase0/source.py) 拉取校验 | 编译 RT64 Sample 与实验版双卡渲染 DLL |
| **SM64RT** | [`20e618b75ae4`](https://github.com/DarioSamo/sm64rt/tree/20e618b75ae4a6810bd92ac6a937cb167517aac5) | 锁定于 [setup.py](tools/host/setup.py) 内的 `REVISION` 常量 | 构建原版、探针与双卡实验游戏宿主 |
| **MSYS2 / MinGW UCRT64 工具链** | 固定包名与 SHA-256 清单 | 由 [setup.py](tools/host/setup.py) 按 [packages.json](tools/host/packages.json) 校验下载 | 本机编译 SM64RT 宿主程序 |
| **SDL2** | `2.30.11` | 由 [setup.py](tools/host/setup.py) 按内置文件名与 SHA-256 校验下载 | 游戏宿主窗口与输入处理 |
| **本机基础环境** | Git、Python、curl、Visual Studio (MSVC x64)、Windows SDK | 用户本机安装，详见 [START-HERE.md](START-HERE.md) | 源码生成、编译与自动化验证 |

---

## 严禁提交或分发的本地文件

构建游戏宿主需要用户在本机自行提供合法持有的美版 ROM 输入。以下文件均已通过 `.gitignore` 和发布白名单排除，**请勿**在提交记录、Issue、PR、构建日志或附件中上传：

- 任天堂 ROM 文件（`*.z64`、`*.n64`、`*.v64`、`*.rom`）及解包后的游戏贴图、模型、音频资源；
- 游戏存档与运行截图（`*.sav`、`*.srm`、`*.eep`、`*.fla`、`*.ppm`、`*.rgba16f`）；
- 上游源码检出目录（`src/sm64rt-legacy-renderer/`）、离线依赖包及任何编译生成的二进制文件（`build/`、`runs/`、`*.exe`、`*.dll`、`*.pdb`）。
