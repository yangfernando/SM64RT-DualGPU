# Phase 0 启动记录与复现指南

[路线图](../README.md) · [验收清单](../docs/验收清单.md)

**状态为开发中。** Ubuntu 本机已完成合成帧计时、数据校验与源码锁定流程的离线测试。没有采集真实显卡数据，不作双卡加速判断。所有命令均从项目根目录执行。

新增的实验版本、测试覆盖及实机入口见[开发记录](../docs/dev.md)。下列内容保留首次 Phase 0 记录。

## 当前进展

| 工作 | 已完成 | 仍需验证 |
|---|---|---|
| 设备清单 | 编写 Windows DXGI/D3D12 枚举工具，输出 LUID、显存、已连接桌面输出数、Device8 与功能级别 12_1 组合、DXR 等级及 COPY 队列时间戳能力 | Windows 编译与实机执行，另补驱动版本、PCIe 协商速率和实际显示器归属 |
| 源码审计 | [锁定主仓库和三个子模块](../docs/renderer.lock.json)，完成[首轮逐 Pass 审计](renderer-47d6033ce6a8.md)，复跑得到相同的 1,946 条候选记录 | Windows 运行时捕获与源码判断交叉验证 |
| 基线计时 | C++17 时间戳换算、CSV 写入与 Python 汇总已联调 | DXR 队列查询、每帧回读、真实回放与两张卡单独测试 |
| 验收 | 合成数据贯通两套设备标识、每套三轮、每轮 300 帧预热加 1,000 帧采集 | 所有正式验收项仍需实测证据 |

## 1. Ubuntu 离线复现

运行 `make test` 编译 C++ 测试程序并执行单元测试。运行 `make demo` 在 `runs/synthetic/` 重新生成六份合成 CSV、一份清单和 `report.json`。两条命令不需要额外 Python 包、网络或显卡。

本次运行使用 GCC 15.2 和 Python 3.14，七组测试通过。另有本地 Git 集成用例验证首次克隆、补齐未初始化子模块、重复执行和保留本地修改。包含异常时钟、预热剔除、FPS 和百分位计算、重复输入、缺失帧、非有限值、源码变化及锁文件保护。测试仓库中的提交仅用于测试，不会写入项目的上游锁文件。

## 2. 获取并锁定渲染器

上游 [构建说明](https://github.com/DarioSamo/sm64rt-legacy-renderer) 指定 Visual Studio 2019 16.9 或更新版本、Windows SDK 10.0.19041.0 或更新版本，使用递归子模块与 `src/RT64.sln`。在可访问上游的项目副本执行以下任一方式。

- 首次获取或子模块下载中断后，运行 `make fetch`，等价于 `python3 tools/phase0/source.py --fetch`。只要主库完整、版本一致、没有已跟踪的修改，脚本会复用主库并补齐缺失的子模块。如果依赖已经齐全，可离线重复执行，不会自动拉取最新提交。
- [上游子模块声明](https://github.com/DarioSamo/sm64rt-legacy-renderer/blob/main/.gitmodules)列出 NVIDIA DLSS 和 Intel XeSS。下载时依照父仓库记录的提交检出，不跟踪依赖的最新分支。若上一次手动克隆仍在运行，请等待它结束再执行。
- 如果 Git 返回 `Could not resolve host: github.com`，先确定运行命令的环境可访问 GitHub。若 Codex 当前会话禁用网络，在有权限的 Ubuntu 终端运行 `make -C ~/sm64rt-mgpu fetch` 即可。无需修改 Git 全局设置或关闭 TLS 校验。
- 已准备完整 Git 工作副本时，放在 `src/sm64rt-legacy-renderer/` 并运行 `make audit`。首次审计前检查来源、提交和子模块。Windows 可用 `python -B tools\phase0\source.py`。

首次成功后保留 `docs/renderer.lock.json`，其他开发机同步同一锁文件。脚本检查主仓库提交、递归子模块与已跟踪文件的修改。开始修改上游之前保留干净的基线，后续开发版本另行标识。候选表 `reports/source-<提交前12位>.csv` 按文件和行号记录匹配位置，可能包含注释，不能据此判定运行时顺序。人工确认读写方、纹理格式、分辨率、跨帧依赖与分屏可行性，再填写验收清单。

## 3. Windows 本机采集与构建入口

在 Windows x64 开发者命令提示符执行 `tools\phase0\inventory.cmd`，此工具独立于渲染器。结果保存到 `runs\adapters.csv`，重复运行前按运行编号归档。返回码 0 表示至少检测到两张满足 Device8、功能级别 12_1 和 DXR 1.0 要求的硬件适配器，2 表示不足两张，1 表示构建或枚举失败。设备枚举不能证明跨卡共享可用。

源码锁定后可运行 `tools\phase0\build-renderer.cmd`。脚本先核对锁文件再调用 MSBuild，默认尝试 Release 与 x64，可用两个位置参数指定实际解决方案配置与平台。日志位于 `build/renderer.binlog`。已核实解决方案存在 Release|x64，项目使用 v142。尚未在 Windows 编译。禁止将原始构建日志作为公开报告，它可能包含本机环境信息。

## 4. 真实采集接口

在同一队列的查询完成后，将开始值、结束值及该队列频率交给 `src/mgpu_pt_core/frame_metrics.h` 的 `mgpu::elapsed_ms`。按帧号关联回读数据并交给 `mgpu::CsvWriter`。不可跨设备直接相减。建议采集时先存内存，结束后按顺序写出，避免同步磁盘开销干扰计时。

每组相同的场景、画质、回放、构建对应一个 `runs/<run-id>/`，保留独立文件。CSV 列为 `frame,frame_ms,bvh_ms,primary_ms,trace_ms,post_ms`，从第 0 帧连续编号，包含预热。frame_ms 是相邻帧完成的墙钟间隔，单位为毫秒。每轮吞吐量按有效帧数除以总时长计算，百分位采用最近秩法。统计按三轮 FPS 中位数选较快单卡，并保留显示主卡结果。

复制 `tests/fixture.json` 的结构，替换为真实构建提交、回放编号、完整画质配置标识、两个设备 LUID、显示主卡 LUID 及各自三份采集文件名。只有实机采集可标记为 `measured`。运行 `python3 tools/phase0/baseline.py runs/<run-id>/manifest.json` 输出 JSON。报告中的 `trace_ge_20ms` 仅检查追踪耗时，仍须独立确认 4K 原生分辨率与 GPU 瓶颈。

下一项集成工作是在独立开发副本加入 LUID 选卡、固定回放和逐 Pass 时间戳，保留干净上游基线。通过单卡基线复核后再进入跨卡通信实验。
