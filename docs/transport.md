# Phase 1 双卡传输与延迟微基准

[项目计划](../README.md) · [传输接口](../src/mgpu_pt_core/transfer.h) · [微基准](../tools/phase1/transfer_bench.cpp) · [预测工具](validation.md)

**验证状态**　[Windows 双 RTX 5090 实测](../reports/windows-20261228.md)已验证三槽共享堆和 18 档数据回传。调试层检查仍待完成。通信微基准不能直接代表双卡渲染加速比。

## 在 Windows 运行

在项目根目录的 Visual Studio x64 Developer Command Prompt 中执行。需要 C++17、支持 ID3D12Device8 的 Windows SDK，以及两张满足 FL12_1 和 DXR 1.0 的独立硬件适配器。调试层需要 Windows 图形工具。

```bat
call tools\phase1\build.cmd
build\transfer_bench.exe --list
```

`--list` 中的 index 对应 DXGI EnumAdapters1 原始序号，可能不连续。用 LUID 和 render_pci 对照 [Phase 0 设备清单](../tools/phase0/dxr_inventory.cpp)。自动选卡要求另一张卡的厂商和设备 ID 与主屏卡相同，渲染 PCI 地址不同，且候选唯一。显式指定允许异构卡和反向传输。未知或重复地址会在创建队列前报错。下例的 0、1 是占位序号，本机双 5090 实测为 0、2，请按当次枚举结果替换。

硬件 CSV 末尾附带 master_pci 和 worker_pci。预测脚本检查每行方向和地址是否一致。旧版无 PCI 列的数据可独立读取，不能与新表混用或作为带 PCI 记录的基线的传输输入。见[物理设备核查](../reports/devices-20261229.md)。

```bat
mkdir runs\transport
build\transfer_bench.exe --master 0 --worker 1 --debug --mode verify --case odd --segments 3 > runs\transport\debug.csv 2> runs\transport\debug.log
build\transfer_bench.exe --master 0 --worker 1 --mode verify --frames 12 --delay-ms 25 > runs\transport\verify.csv 2> runs\transport\verify.log
build\transfer_bench.exe --master 0 --worker 1 --mode perf --warmup 300 --frames 1000 --load all > runs\transport\perf.csv 2> runs\transport\perf.log
```

先确认校验进程返回 0、各档行数完整、`verified=1`，再采集性能。开启调试层后，每档检查设备消息队列，警告写到 stderr，错误或损坏级别消息使进程失败。错误写入 stderr 且返回非零，CSV 可能只写到失败处。正式测量关闭调试层，重复三轮并保留不同文件名。单独验证其他格式或分段数时，校验和性能命令使用相同参数，并在独立目录存放结果。

| 参数 | 默认值与含义 |
|---|---|
| `--case` | `all`。可指定 `16MB`、`32MB`、`64MB`、`128MB`，按十进制 MB 计算有效载荷，宽 2000 且底部额外留一行 |
| 真实图像尺寸 | `720p`、`1080p`、`1440p`、`4k` 分别取 1280×720、1920×1080、2560×1440、3840×2160 的上半屏。各名追加 `25` 或 `75` 改为对应百分比，如 `1080p25`、`4k75` |
| 边界档 | `odd` 为 1921×1081 的前 541 行，`4kfull` 为完整 3840×2160 |
| `--format` | `rgba16f`，每像素 8 字节。可改 `r11g11b10`，每像素 4 字节。微基准只测位模式传输，颜色编码、负值截断、Alpha 恢复和误差见渲染器实验 |
| `--segments` | 1，可选 1 至 4。每段各用一对提交和独立的共享缓冲，避免两个队列同时访问同一个缓冲的不同区域 |
| `--mode verify` | 默认模式。每档 `--frames 12`，最少 4 帧。首个消费额外等待 `--delay-ms 25`，可设为 0 关闭，只运行 idle |
| `--mode perf` | 每档 `--warmup 10 --frames 100`。可设 `--load idle`、`master`、`both` 或默认的 `all` |

### 验证延迟与覆盖

先用帧号 1 至 3 将三张主卡导入纹理填为保护值。帧号 4 起，副卡在完整源图写入每行的 64 位帧号、槽号、行号、静态交替条纹和随坐标变化的其余数据。COPY 只回传前 `rows` 行。主卡整图回读，逐个 32 位字核对有效区，并核对其余行的保护值，读完后重置保护值。首个错误会输出帧、槽、行、字索引及期望值和实值。

启用延迟时，主 DIRECT 在帧 4 消费前被 CPU 控制的本地 Fence 挡住。帧 7 的回传已经排队准备复用同槽后，CPU 再睡眠设定毫秒数并放行。四份独立回读资源允许连续提交这四帧。此时主 COPY 必须等上一轮 DIRECT 消费再改写导入纹理。该压力测试会分配整图大小的读回和上传资源，128 MB 档还需预算三槽共享堆和两端纹理，不能用其墙钟时长评估性能。

### 解释计时

perf 模式预先上传静态源纹理，每帧只等待本次回传和计时查询。此模式逐帧测延迟，连续帧吞吐请用渲染器整帧测试。master 在主 DIRECT 提交一组独立计算，both 还在副卡独立 COMPUTE 队列提交相同计算。固定着色器每组 64 线程，派发 4096 组，各执行 512 次迭代，结果写入独立 UAV。这是资源争用测试，不能作为实际 DI 耗时。stderr 输出有效计算样本数、平均耗时及与回传区间的平均重叠时长，样本数为零时无法判断重叠。

- `frame` 是各档从 1 起的内部传输编号，`slot=(frame-1)%3`。verify 略过三帧预填充，perf 略过预热帧。`payload_bytes` 只含有效像素，`slot_bytes` 是按最大高度、行距、分段和放置对齐分配的单槽容量，三槽共占其三倍。
- `source=gpu` 时各队列分别使用自己的频率和 GetClockCalibration 映射到 QPC。`transfer_ms` 从副卡 DIRECT 的完成标记到主 COPY 最后一段复制结束，包含期间的排队、交接和复制。`copy_out_ms`、`copy_in_ms` 是各自队列上每段复制区间之和，分段间可重叠。`wait_ms` 是主 DIRECT 在计算之后、跨队列等待前后打点的间隔，含发信号和队列切换开销。预测只把 `transfer_ms` 加入副卡分支一次。
- `source=host` 表示某队列时间戳、校准或区间不可用。`transfer_ms` 改用主机提交到 CPU 观察到主 COPY 导入 Fence 的时间，包含提交和唤醒延迟。两段复制和 GPU 等待列留空，按计时来源分组分析。
- `host_ms` 是从主机提交到观察到主 DIRECT 完成的时长，包含主卡模拟负载。`gbps` 是每秒有效 GB 数，等于 `payload_bytes / (transfer_ms × 10⁶)`，不能代替物理链路带宽。verify 留空计时列，perf 留空 `verified`。

## 接入渲染器

`mgpu::Transfer(master, worker, width, height, format, segments)` 的后两项默认为 RGBA16F 和 1。两个设备必须有不同 LUID，且在对象存续期间每端绑定同一条 DIRECT 队列。使用单个提交线程，帧号取正且严格递增，允许跳号，保留 UINT64_MAX 作为设备移除哨兵。各帧的 receive 和 release 都按 send 顺序调用。

1. 副卡在自己的全尺寸、单采样、单 mip 的纹理前部连续放置有效行，转入 COMMON 并提交 DIRECT。调用 `send(workerDirect, workerTexture, serial, rows)`，其中 `1 ≤ rows ≤ height`。内部两条 COPY 队列立即排队，副卡 DIRECT 追加等待源数据导出完成，因此后续命令可以安全覆盖同一源纹理。
2. 主卡提交本地独立工作后调用 `receive(masterDirect, serial)`。它向主 DIRECT 排入导入完成依赖，返回此槽的借用纹理指针。只读前 `rows` 行，可作为 SRV 或 COPY 源，消费结束转回 COMMON。条带的原屏幕位置由调用方映射。
3. 合流命令提交后调用 `release(masterDirect, serial)`，使导入纹理可在消费者完成后复用。主卡帧 Fence 完成后、同槽下一次 send 前调用 `ready_qpc(serial)` 读取主 COPY 完成的绝对 QPC tick。未就绪、过期或无有效主 COPY 时间戳时返回 0，控制器应跳过更新。`await_import` 仅供串行微基准使用。
4. 改尺寸或格式前停止提交，完成所有消费，调用 `drain()` 后销毁并重建。CPU 等待每次上限 30 秒，超时、设备移除和 D3D12 错误以异常报告，出错后放弃本轮，停止复用该实例。析构只能尽力排空，显式 drain 可将错误传给调用方。宿主负责单卡回退。

共享堆同时设置 SHARED 和 SHARED_CROSS_ADAPTER，放置的线性 Buffer 设置 ALLOW_CROSS_ADAPTER。两端分别查询 GetCopyableFootprints 和 GetResourceAllocationInfo，核对行距，使用兼容两端的偏移与容量。跨卡的 Ready 和 Consumed Fence 都带共享及跨适配器标志，分别由副 COPY 和主 COPY 单向递增。副 COPY 在槽复用前等待 Consumed，主 COPY 另外等待同槽上次 release。COPY 列表依赖 COMMON 隐式提升和提交结束后的状态衰减，DIRECT 合流显式恢复 COMMON。复用分配器前 CPU 会确认同槽两端 COPY 都已完成。

## 本机复现可移植测试

```sh
mkdir -p build
export TMPDIR="$PWD/build"
g++ -std=c++17 -Wall -Wextra -Wpedantic -Werror -I src/mgpu_pt_core tests/transfer_test.cpp -o build/transfer_test
build/transfer_test
```

测试枚举实际图像尺寸的行数及分段边界，检查错帧和提前复用被拒绝，另用 CPU 模型覆盖填充字节和下部保护区。测试中的合成耗时只用于检查 CSV 字段。该路径不调用 Windows API。

## 复用渲染队列

默认的 `Transfer` 在两个设备各建一条独立 COPY 队列。对照模式传入已有的两条 DIRECT 队列，核对所属设备，按实际队列类型创建分配器、命令列表和时间戳查询堆。不能只传一条渲染队列，也不能在这条路径上启用 GI 分批提前回传。两种路径保持共享缓冲区、槽位轮换、分段数、提交顺序和跨设备围栏不变。

DIRECT 队列上，普通纹理作为复制目标写入后，需要显式恢复 COMMON。主卡在第一段之前将导入纹理从 COMMON 切到 COPY_DEST，最后一段之后切回 COMMON。分段之间保持 COPY_DEST。副卡源纹理只读，跨卡资源均为缓冲区。各段的复制时间戳只包围 `CopyTextureRegion`，整帧间隔还包括状态转换和同步。

## GI 数值范围

运行 `tools\dev\test.cmd` 会编译 CPU 工具 `build\gi_range.exe`。输入宽、高及一个或多个紧密排列的 RGBA16F 文件。以下示例用 PowerShell 按目录读取 4K 采图。

~~~powershell
$captures = (Get-ChildItem runs/night-gap-4k-a-d -Filter 'gpu-*.rgba16f').FullName
build\gi_range.exe 3840 2160 $captures
~~~

工具输出 RGB 各通道范围、负值和超过 1 的像素数、Alpha 的非零像素数及不同取值数。再用 DirectXMath 的 XMFLOAT3PK 模拟 R11G11B10_FLOAT 往返，按所有有限 RGB 分量计算 RMSE。输入长度不符返回 1，遇到非有限值仍输出统计并返回 2。该工具不测带宽。游戏当前捕获点在主卡合流和历史处理之后、降噪之前，采到的 Alpha 含历史权重。判断副卡输出能否省略 Alpha 需要额外检查合流前的缓冲区。
