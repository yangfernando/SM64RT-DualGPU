# RT64 Sample 双卡实验版

游戏宿主使用独立[启动与构建流程](host.md)。下文的默认参数和回放命令适用于 Sample。

[路线](../README.md) · [算法](algorithms.md) · [通信](transport.md) · [验证](validation.md) · [验收](验收清单.md)

实验使用上游自带的球体和地面场景。[Windows 首次实测](../reports/windows-20261228.md)已覆盖单卡回放和跨卡数据校验。默认仅测两张卡各自的单卡基线。双卡渲染需显式选择。Phase 1 的 1.20× 决策点仍有效。

## 逐行复核双卡 GI

采集时可用 `--capture-splits` 回放分区，也可以保留动态调度。加上 `--audit-rows` 会额外保存两端 Primary、副卡回传前的 GI 和主卡收到的 GI。读回会影响调度和帧时间，仅供画质诊断。复现命令和退出码见[分区回放与传输检查](../reports/rows-20261229.md)。

Sample 可用 `--split-pass gi --gi 8 --bounces 8` 做多弹射验证。弹射上限为 1 到 8，省略后使用旧版 GI。需要对比世界坐标时，在逐帧采集命令中添加 `--audit-rows --audit-positions`。同构建重复和主副卡互换的命令见[多弹射与换卡检查](../reports/precision-20261229.md)。

## 未修改的上游 Sample

在 VS x64 开发环境中执行以下命令。准备好锁定的源码和三个子模块，保持两张卡空闲。每个新构建和每次窗口检查分别使用新编号。

~~~bat
python -B tools/dev/stock_sample.py original-1 --toolset v145
cl /nologo /std:c++17 /EHsc /utf-8 /O2 /W4 /Fobuild\stock_window.obj /Febuild\stock_window.exe tools\dev\stock_window.cpp
python -B tools/dev/stock_sample.py original-1 --test original-window-1
~~~

第一步将锁定的上游文件逐字节复制到 `build/stock-original-1`，在副本编译 Release x64，编译前后复核文件，不切换实验构建。最后一步只处理本次进程的启动提示和窗口。需要支持 Windows Graphics Capture 的交互式桌面和 Windows SDK。窗口检查保存一张 PNG 和采样统计到 `runs/original-window-1`。捕获尺寸包含系统缩放和边框，客户区单独检查。窗口采样数不能换算游戏 FPS。

## 跨版本回放

在 VS x64 开发环境中运行。需要本机已保存的旧版计时运行及对应生成树。以下以 `ps-swing-perf-a` 为旧版，`ps-swing-img-a` 为同版采图。将 M、W 设为两张卡的 LUID。新运行编号不能复用。

~~~bat
python -B tools/dev/check_abi.py abi-check-1 --reference-run ps-swing-perf-a
set "SCENE=--master %M% --worker %W% --split-pass gi --present tearing --width 3840 --height 2160 --di 8 --gi 32 --reflections 8 --swing"
python -B tools/dev/run.py client-1 %SCENE% --modes pose-stream adaptive-wide --warmup 99 --frames 3 --capture-every 1 --client-run ps-swing-perf-a
python -B tools/dev/check_replay.py runs/ps-swing-img-a runs/client-1
python -B tools/dev/run.py old-1 %SCENE% --modes pose-stream --warmup 100 --frames 200 --reference-run ps-swing-perf-a
python -B tools/dev/run.py new-1 %SCENE% --modes pose-stream --warmup 100 --frames 200
python -B -m tools.validation regression runs/old-1/manifest.json runs/new-1/manifest.json --max-fps-loss 0.05 --max-p95-growth 0.05
~~~

`--reference-run` 校验生成树、EXE 和 DLL 后运行历史构建。`--client-run` 仅用于采图，它把历史 EXE 与当前 DLL 放到独立临时目录。两者都不切换默认构建。检查工具分别输出公开接口的布局与导出项，以及每个采图文件的 SHA-256。跨版本检查只接受相同采图计划。实测数据见[跨版本记录](../reports/abi-20261229.md)。

## Windows 首次运行

从 Git 或源码 ZIP 开始时，先完成[源码版上手](../START-HERE.md)中的渲染器准备步骤，再执行下方短测试。使用已验证的 VS 2026 时可运行 `tools\dev\smoke.cmd /p:PlatformToolset=v145`。以下 windows-kit.zip 说明仅适用于另备的旧版离线测试包。

将 build/windows-kit.zip 解压到短路径，例如 C:\rt64test。目录名避免空格和非 ASCII 字符。压缩包包含已生成的源码、随附依赖和原许可证，供自用测试机离线构建。保留上游 README 和各依赖使用条款。未包含本机 Codex 配置、Git 元数据、测试机地址、日志或历史采集。

在已登录的交互桌面打开 Visual Studio x64 Developer Command Prompt。准备 Python 3.10+、C++ 桌面工具、v142 工具集和支持 ID3D12Device8 的 Windows SDK。目标为 Release x64。

~~~bat
cd /d C:\rt64test
tools\dev\smoke.cmd
~~~

脚本编译 Sample、实验 DLL、通信程序和设备枚举工具。自动选择主显示器所在的 DXR 设备和唯一一张同型号、渲染 PCI 地址不同的副卡。每张卡单独运行三轮 720p 短回放，每轮预热 4 帧、记录 12 帧，最后验证半屏通信 12 帧。检查退出码、build/dev.binlog 和 runs/smoke-*/ 下的日志、适配器清单与 verify.csv。短测试只检查能否运行和通信。只有 v143 时可尝试附加 /p:PlatformToolset=v143，尚未验证该组合。

单独执行 `tools/dev/run.py` 实测前先编译 `tools/phase0/inventory.cmd`。启动器每次重新枚举，将同次的 adapters.csv、plan.json 和 PCI 映射保存在运行目录。离线 `--dry-run` 不枚举设备。重新命名或移动结果时一起保留这两个文件。旧记录按原始证据分级，详见[物理设备核查](../reports/devices-20261229.md)。

若有核显或虚拟显示设备，先执行 `tools\phase0\inventory.cmd`，核对 `runs/adapters.csv` 中的输出数、显卡型号与 `render_pci`。不同 LUID 可能使用相同的物理渲染设备。选择主屏所在显卡和另一张实体卡，重启或切换驱动后重新核对。以下环境变量只需在当前 x64 开发者命令提示符设置，示例 LUID 需替换。仅安装 VS 2026 v145 时可按下例构建。

~~~bat
set "SM64RT_SMOKE_MASTER=00000000-00000001"
set "SM64RT_SMOKE_WORKER=00000000-00000002"
tools\dev\smoke.cmd /p:PlatformToolset=v145
~~~

如果构建和盘点已成功，仅在自动选卡时停止，可直接运行 `python -B tools\dev\smoke.py --master 00000000-00000001 --worker 00000000-00000002`。显式选择仍会检查主显示器、DXR 支持及已知的重复渲染地址。

手动流程可分别执行以下命令。盘点命令会更新 runs/adapters.csv，保留已有采集时先归档。渲染器通过 LUID 选卡，通信程序通过同一次枚举的 index 选卡。示例 LUID 仅为占位值。

~~~bat
tools\dev\build.cmd
tools\phase1\build.cmd
tools\phase0\inventory.cmd
build\transfer_bench.exe --list
set M=00000000-00000001
set W=00000000-00000002
python -B tools\dev\run.py baseline --master %M% --worker %W%
python -B -m tools.validation performance runs\baseline\manifest.json > runs\baseline\report.json
~~~

默认原生 1920×1080，DI 4、GI 2、反射上限 2，静止相机，关闭 GI 降噪，Present 间隔 0。每个条件预热 300 帧，记录 1,000 帧，三轮配对，第二轮调换单卡顺序。每个进程超时默认 1,800 秒。每次使用新的运行编号。可用 --width、--height、--di、--gi、--reflections、--motion、--denoise 调整。先确认显存余量，再提高至原生 4K。--dry-run 在 Ubuntu 也可运行，只打印计划。

按[通信说明](transport.md)完整校验各载荷并采集空载和计算并发的 CSV。用[预测命令](validation.md)评估固定分区。合流开销须提供估计依据，不能将示例参数当作测量。检查每轮适配器、方向、画质和计时来源。

## 同帧图像和实验对照

~~~bat
python -B tools\dev\run.py pair --master %M% --worker %W% --warmup 8 --frames 3 --capture-every 1
python -B -m tools.validation images runs\pair\repeat-ppm.json
python -B -m tools.validation images runs\pair\other-rgba16f.json
~~~

图像模式只跑一轮，包括显示卡、同卡重复、另一张卡及显式指定的实验项。两次同卡先确定噪声底线。预热后每 N 帧保存最终 RGB8 PPM 和合流后、过滤前的原始 DI 或 GI RGBA16F。动态相邻帧要使用 N=1。RGBA16F 的 PSNR 参考峰值按 1.0 记录，不对 HDR 数据截断。估算磁盘用量为每像素 11 字节乘像素总数、采集帧数和运行项数。图像回读不生成性能清单。图像的 input_id 按回放名和帧号生成，未对 GPU 端完整场景快照做哈希。

通信和独立输出通过后，先对比固定分屏。默认拆 DI，指定 `--split-pass gi` 则只拆间接光。两种模式都保留独立单卡对照，原始 RGBA16F 保存所选光照通道。分屏目标与呈现方式写入每轮计划和清单。

~~~bat
python -B tools\dev\run.py seam --master %M% --worker %W% --modes fixed50 --motion --warmup 8 --frames 4 --capture-every 1
python -B -m tools.validation images runs\seam\fixed50-ppm.json --diff-dir runs\seam\diff
python -B -m tools.validation images runs\seam\fixed50-rgba16f.json
python -B tools\dev\run.py split --master %M% --worker %W% --modes fixed50 fixed25 fixed75
python -B -m tools.validation performance runs\split\manifest.json > runs\split\report.json
~~~

| 选项 | 实验含义 |
|---|---|
| fixed25、fixed50、fixed75 等 | 副卡计算顶部相应比例的行，主卡计算剩余行 |
| bottom15、bottom20、bottom25、bottom30、bottom35、bottom40、bottom50 | 副卡计算底部指定比例，连续回传到主卡的底部。split_y 为上方主卡的行数 |
| dynamic | 根据两支完成时刻的指数移动平均调整行数。缺少校准时保持原比例，采集器拒绝将此轮计为动态结果 |
| adaptive | GI 底部动态分区，副卡按分区计算 Primary，四段回传。默认从底部 25% 开始 |
| adaptive-wide | GI 底部动态分区，5% 至 95% 行数范围。两卡就绪时间相差超过较慢分支的 20% 时，单帧最多调整 16% 的行数 |
| pose | 读取当前视图矩阵，按投影地平线的变化预测 GI 分区，再用上帧就绪时差反馈修正 |
| stream | 保留 adaptive-wide 的分区方法，副卡将 GI 分成两批，在后一批追踪期间回传前一批 |
| pose-stream | 同时启用姿态预测和分批回传。与上述两种模式一样，仅支持无历史 GI、局部 Primary 和四段无压缩回传 |
| adaptive-full | 与 adaptive 使用相同控制器，保留副卡全屏 Primary 和单段回传 |
| bottom25fast | 固定底部 25%，副卡局部 Primary 和四段回传。与 adaptive 对照可单独测量控制器收益 |
| segments2、segments3、segments4 | 固定半屏，分段回传，独立共享资源 |
| packed50 | 固定半屏，非负 RGB 打包到 R11G11B10_FLOAT，根据主卡首次命中恢复 Alpha。存在截断和精度风险 |
| stripe64、stripe128 | 交错条带，副卡有效行连续回传，按多段区域恢复 |
| sample | 按奇偶编号划分 DI 阴影查询，保留两端完整光照采样，按各端样本数加权，DI 至少为 2 |

### GI 实验与呈现诊断

GI 分屏要求 `--gi` 大于零，禁止 `--denoise`、`sample`、`packed50`。主卡执行全屏 Primary、DI、折射和反射。副卡按全局行读取材质和蓝噪声，用本地派发坐标索引命中暂存区。主卡在 GI 过滤之前合流 RGBA16F。上帧历史未跨卡镜像，禁止重投影。参见[固定分区实测](../reports/gi-20261228.md)。

在已设置正确 M 和 W 的 x64 命令提示符中使用新运行编号。先采集画面，确认同卡重复、另一张卡和分屏输出，再单独计时。

~~~bat
set "OPTS=--master %M% --worker %W% --split-pass gi --present tearing --width 3840 --height 2160 --di 8 --gi 8 --reflections 8"
python -B tools\dev\run.py gi-pair %OPTS% --warmup 8 --frames 1 --capture-every 1 --modes fixed50 stripe64 bottom25
python -B -m tools.validation images runs\gi-pair\bottom25-ppm.json
python -B -m tools.validation images runs\gi-pair\bottom25-rgba16f.json
python -B tools\dev\run.py gi-perf %OPTS% --modes fixed50 stripe64 bottom25
python -B -m tools.validation performance runs\gi-perf\manifest.json > runs\gi-perf\report.json
~~~

复测本机高负载档时，将 OPTS 里的 `--gi 8` 改为 `--gi 32`，仅保留 `--modes bottom25`，并为采图和计时分别换新运行编号。复测 1080p 时使用 `--width 1920 --height 1080 --di 4 --gi 2 --reflections 2`。排查呈现时省略 `--modes`，分别运行三种呈现方式，保持其他参数相同。见[本机实测](../reports/gi-20261228.md)。

`--present default` 保持原有 Present(0, 0)。`--present tearing` 检查 DXGI 支持，并在交换链创建、调整大小、呈现时配套启用允许撕裂的标志，可能出现画面撕裂。`--present off` 仅省去 Present，仍绘制到后缓冲并等待帧尾 Fence，用于排查限帧。不同呈现方式须分开报告。设备移除时可在图像回放中附加 `--dred` 采集进程内诊断，禁止用于计时。

## 4K 高负载动态 GI

见[本机动态 GI 报告](../reports/adaptive-gi-20261228.md)和[切镜曲线](../reports/gi-sweep-20261228.svg)。

在当前 x64 开发者命令提示符设置 M 和 W。以下命令使用新的运行号。先对照切换前后一共四帧，再分别计时。屏幕可能撕裂，测量期间保持两卡没有其他 3D 负载。

~~~bat
set "GI32=--master %M% --worker %W% --split-pass gi --width 3840 --height 2160 --di 8 --gi 32 --reflections 8 --present tearing"
python -B tools\dev\run.py sweep-check %GI32% --sweep --warmup 124 --frames 4 --capture-every 1 --modes adaptive-wide bottom25fast
python -B -m tools.validation images runs\sweep-check\adaptive-wide-ppm.json --max-rmse 0 --max-seam-rmse 0 --max-temporal-rmse 0
python -B -m tools.validation images runs\sweep-check\adaptive-wide-rgba16f.json --max-rmse 0 --max-seam-rmse 0 --max-temporal-rmse 0
python -B tools\dev\run.py still-run %GI32% --modes adaptive-wide
python -B -m tools.validation performance runs\still-run\manifest.json > runs\still-run\report.json
python -B tools\dev\run.py sweep-run %GI32% --sweep --modes adaptive-wide bottom25fast
python -B -m tools.validation performance runs\sweep-run\manifest.json > runs\sweep-run\report.json
python -B -m tools.validation.sweep_plot runs\sweep-run\manifest.json runs\sweep-run\balance.svg
~~~

`--sweep` 与 `--motion` 互斥。原有 motion 为 240 帧水平平移。sweep 为 250 帧周期的横移与俯仰，俯仰幅度约 ±8.6°，每 125 帧切换一次。两端都按帧号更新，控制器本身不读取这些参数。默认计时区间为第 300 到 1299 帧，包含四个周期和八次切镜。对照模式只比较同一回放内的数据。

## 相机预测、跨卡重叠和稳定性

沿用上文的 M、W、GI32 环境变量，每次换新运行号。先确认单卡画面与所有双卡模式一致。复测时可将第一组采图的预热改为 249 帧检查相反方向的切镜。采集只用于图像验证，独立计时不读回图像。

~~~bat
python -B tools\dev\run.py camera-check %GI32% --sweep --warmup 124 --frames 3 --capture-every 1 --modes pose-stream pose stream adaptive-wide
python -B -m tools.validation images runs\camera-check\pose-stream-ppm.json --max-rmse 0 --max-seam-rmse 0 --max-temporal-rmse 0
python -B -m tools.validation images runs\camera-check\pose-stream-rgba16f.json --max-rmse 0 --max-seam-rmse 0 --max-temporal-rmse 0
python -B tools\dev\run.py camera-perf %GI32% --sweep --modes pose-stream adaptive-wide pose stream
python -B -m tools.validation performance runs\camera-perf\manifest.json > runs\camera-perf\report.json
python -B -m tools.validation.sweep_plot runs\camera-perf\manifest.json runs\camera-perf\compare.svg
python -B tools\dev\run.py swing-check %GI32% --swing --warmup 99 --frames 3 --capture-every 1 --modes pose-stream adaptive-wide
python -B tools\dev\run.py swing-perf %GI32% --swing --modes pose-stream adaptive-wide
python -B -m tools.validation performance runs\swing-perf\manifest.json > runs\swing-perf\report.json
python -B -m tools.validation.sweep_plot runs\swing-perf\manifest.json runs\swing-perf\compare.svg
python -B -m tools.validation.cut_windows runs\swing-perf\manifest.json runs\swing-perf\cut-windows.json
~~~

`--swing` 使用另一条 200 帧周期回放，水平平移幅度为 2，俯仰角从 −0.095 到 0.15 弧度，每 100 帧切换一次。第 300 帧本身是切镜帧，正式计时覆盖每轮 10 次切换。三种运动选项互斥。详见[算法](algorithms.md)和[统计口径](validation.md)。

## 本机复现和实现范围

~~~bash
make audit
make test
make demo
make sanitize
make kit
make verify
(cd build && sha256sum -c windows-kit.sha256)
~~~

- prepare.py 从锁定的 Git 主仓库和三个子模块中只复制受跟踪的源码、依赖和许可说明。补丁只对独立副本应用。build/dev-path.txt 指向按内容摘要命名的目录，build-info.json 列出每个文件的 SHA-256。原版 DLL 和公共 C 头无需替换。恢复单卡基线时省略 --modes，恢复原版时使用独立原版构建。
- Linux 本机通过 22 项 Python 测试、C++17 分区和传输测试、10,000 步调度压力测试、HLSL 标量表达式回归、合成图像与三轮性能清单联调。另用 RT64 公共头和 Win32 声明替身做 Sample 语法检查。ASan 和 UBSan 覆盖便携 C++ 部分，环境限制下关闭 LeakSanitizer。合成时长只验证数据通路。
- 两个 Sample 状态在同一线程用相同参数初始化，分别创建场景、设备、加速结构和描述符。副卡仅用隐藏窗口取得尺寸，跳过交换链和屏幕目标。每帧先发副卡，再在主卡独立工作提交后插入导入等待，统一合流和显示。副卡只做 Primary 和分配的 DI 或 GI。进程切换模式，分辨率固定，出错立即停止该轮，避免混入单卡数据。
- 帧时间按主机相邻完成点计算。*.passes.csv 给出两卡分项、每帧分割行、可用时的两段 COPY 活跃时间和相对同一帧起点的就绪时刻。空计时表示不可用。Present、帧尾 CPU 等待与 GPU 时间可重叠。保留上游帧尾同步，三槽复用不等于三帧同时在途。未测输入到屏幕延迟。
- Windows 已跑通 MSVC、DXC 和单卡回放。游戏宿主已在首段内置演示验证单卡与 GI 分屏。D3D12 调试层、任意动态资源镜像、深度法线和逻辑 ID 对比、运行中热切换与设备故障恢复、三场景长稳均未验收。

## 接入 GI 调度器

[gi_scheduler.h](../src/mgpu_pt_core/gi_scheduler.h) 只依赖标准 C++17 和分区头文件。每个独立视图维护一个 `mgpu::GIScheduler`。构造参数为是否允许大步调整、是否预测相机、弹射上限和每像素路径数。首次接入可参考 [CPU 参考渲染器](../tests/reference_renderer.cpp)，用 `tools\dev\test.cmd` 或 `make portable` 做逐像素对照。

1. 进关或更换视图时调用 `resetCamera()`。连续没有光追任务的画面每帧调用一次 `idle()`，以便下一次任务先测回传带宽。
2. 每个有效帧只调用一次 `begin(height, sinPitch, cosPitch, fov)`，垂直视角以弧度表示。两个设备共用返回的分区。着色时用 `global_y(localY, isWorker)` 得到全屏行号，光线方向和随机数种子都要用全屏坐标。
3. 副卡逐段按 `worker_spans` 回传。每段从 packed_y 复制 rows 行到主图像 global_y。合并完成后在主卡做历史重投影和降噪。
4. 同一帧的测量全部收齐后调用一次 `finish(master, worker, masterGI, workerGI, copyOut, transferredBytes)`。前两项是从同一帧起点到两端就绪的耗时，后面三段时间分别为主卡 GI、副卡 GI 和导出。时间统一用毫秒。回传量填实际字节数。跨卡就绪时间需要先校准到同一时钟。

调度器不负责资源所有权、命令队列或跨设备同步。CPU 参考渲染器的两段绘制在同一个线程顺序执行，只验证坐标和合并，不能用来预测两张卡的加速比。

### 独立 D3D12 验证

在 VS x64 命令提示符执行 `tools\phase1\build.cmd`，再用 `build\transfer_bench.exe --list` 与 `build\dxr_inventory.exe` 按 LUID 匹配适配器。选取两张不同渲染 PCI 地址的显卡，执行 `build\renderer_check.exe 主卡索引 副卡索引`。输出 CSV 到标准输出，错误和选中的设备写入标准错误。不要把本机的索引顺序套用到其他机器。

验证程序在两个设备上独立创建计算管线和 RGBA16F 输出。主卡直接写入全局行，副卡按全局坐标着色后把分配到的行紧密排列，经四段跨卡复制导入主卡。主卡按每段的起始位置和有效高度将这些行写回本地纹理，提交合流命令后才允许复用导入槽位。校验程序再整图读回，与主卡额外渲染的完整图像比较 RGB，同时检查每个像素的帧标签与设备归属。包含奇数尺寸和相机姿态突变。额外的全帧渲染和读回仅用于校验，此处的计时不能计算双卡加速比。

建议用 `python -B tools/phase1/check_renderer.py verify-pair-01 0 2` 验收。末尾两个数字是上一步查到的适配器索引。脚本会再次核对物理 PCI 地址，按两个方向串行运行，保存每个方向的程序摘要、设备、帧数据、日志和退出码。两轮都通过后生成 `runs/verify-pair-01/report.json`。每轮应有三种尺寸，每组 48 帧，仅第 25 帧出现姿态突变，并且分区确实移动过。该验收还要求两个设备支持复制队列时间戳。

在检查命令后加 `--mode all` 可依次验证十一种分区。`--mode fixed` 只检查底部 25%、50%、75% 三种比例。单独检查时，用 `--mode` 指定其中一种。

- 空间分区支持 `adaptive`、`stripe64`、`stripe128`、`bottom12`、`bottom25`、`bottom50`、`bottom75`、`bottom87`。每像素四个样本，逐行检查整图覆盖、重叠和尾条带越界。主卡将帧号写入 Alpha，副卡写入其负值。合流后按行号独立推算归属，逐像素检查符号与帧号，并要求 RGB 与整图参考逐位相同。自适应模式还需观察到边界移动。固定模式按帧核对副卡行数和像素总数。
- 样本分区支持 `sample2`、`sample3`、`sample8`。两卡均渲染整幅图，主卡取从零开始的奇数样本，副卡取偶数样本。主卡计算着色器按各自的样本数加权，三样本时权重分别为 1/3 和 2/3。两端的帧标签必须匹配。分组平均值写入 RGBA16F 会引入舍入误差，对这个场景的线性 RGB 逐帧要求最大绝对误差不超过 1/1024，均方根误差不超过 1/2048。任意非有限值都会导致校验失败。

全模式双向共 22 轮、3168 帧，全部通过才写入汇总文件。独立程序用解析球体和天空验证着色、传输和合流，游戏的 GI 及历史重投影另用宿主测试。

加 `--direct-copy` 可复用两卡原有的 DIRECT 渲染队列执行复制，默认仍用独立 COPY 队列。测试会逐一核对三种尺寸实际选择的队列。两个例子需要不同的运行名，按顺序执行。

~~~
python -B tools/phase1/check_renderer.py queue-test-direct 0 2 --mode all --direct-copy
python -B tools/phase1/check_renderer.py queue-test-copy 0 2 --mode all
~~~
