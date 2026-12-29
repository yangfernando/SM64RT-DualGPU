# SM64RT 双卡路径追踪（Dual-GPU Path Tracing）算法原型验证项目计划

## 1. 项目背景与工程切入点

本原型旨在利用轻量级、源码透明的经典路径追踪渲染器，验证\*\*“单进程双独立 `ID3D12Device5` 显式多卡分块追踪 + PCIe 异步合流 + 单卡统一降噪与输出”\*\*的算法可行性、算力扩展率与端到端延迟开销，为后续向现代重编译项目（如 `Ninja Blade Enhanced Edition Recomp`）移植沉淀可复用的底层多卡核心模块。

* **工程捷径**：无需修改 MinGW 编译的 `DarioSamo/sm64rt` 游戏本体，所有改造均集中在独立的渲染器仓库 **`DarioSamo/sm64rt-legacy-renderer`**（即 `rt64lib.dll`）。
* **技术栈**：纯 MSVC + D3D12 + DXR（MIT 协议），自带脱离游戏独立运行的 Sample 测试工程；编译产物 `rt64lib.dll` 可直接替换进 `sm64rt` 或 `Render96ex` 进行实机验收。
* **架构优势**：legacy RT64 将管线拆分为 `Primary`（产出 G-Buffer）+ 多个独立光线追踪 Pass（`Direct` / `Indirect` / `Reflection` / `Refraction`）+ `Denoiser` / `Upscaler` / `Compose`，非常适合验证“仅拆分重度光照追踪、免传输完整 G-Buffer”的低带宽双卡方案。

---

## 2. 原型架构设计

在 `rt64lib.dll` 内部采用**单进程、双独立 `ID3D12Device5` 显式多卡架构**（不依赖 `VK_KHR_device_group` / DX12 Multi-Node LDA 限制，兼容异构及同型号消费级双卡）：

```text
[sm64rt / RT64 Sample (CPU 场景提交层)]
       │  ① 场景镜像广播（静态网格/贴图双端上传，动态矩阵/光源每帧双发）
       ├──────────────────────────────────────────────┐
       ▼                                              ▼
[GPU A · Worker (无头副卡)]                    [GPU B · Master (接主显示器)]
  · 本地更新动态 BLAS / TLAS                     · 本地更新动态 BLAS / TLAS
  · DispatchRays 追踪上半屏 [0, splitY)          · DispatchRays 追踪下半屏 [splitY, H)
  · CopyTextureRegion 写入 Cross-Adapter 共享堆  │
       │                                              │
       └───② PCIe Async COPY DMA (仅传半屏未降噪缓冲)───►│ ③ Timeline Fence 同步并拷回本地纹理
                                                      ▼
                                               · 拼接完整全屏 Radiance + G-Buffer
                                               · 全屏统一降噪（Denoiser）+ DLSS/FSR/XeSS
                                               · SwapChain Present 直出主显示器
```

### 核心设计原则

1. **双卡角色与防撞车**：依据主显示器输出锁定 **Master（GPU B）**，排除 Master 的 Adapter LUID 后锁定 **Worker（GPU A）**，避免双同型号旗舰卡绑定冲突。
2. **坚决不跨卡传 BVH**：`sm64rt` 单帧几何与贴图体量极小，两张卡各自持有完整场景副本；每帧仅从 CPU 双发轻量级 Instance 矩阵、动态顶点与球形光源数组，各自本地重建/Refit BLAS 与 TLAS，将 PCIe 带宽全部留给光照结果合流。
3. **合并后再统一降噪**：时序积累与空间滤波强依赖像素邻域与历史帧连续性，两张卡各自降噪必然在接缝处产生亮度与噪点断层，因此必须在未降噪的原始 Radiance 阶段完成合流。

---

## 3. 分阶段实施路线图（预计 3–4 周）

| 阶段 | 核心目标 | 关键交付物 | 预计周期 |
| :--- | :--- | :--- | :---: |
| **Phase 0** | 编译链路打通与纯 GPU 压测基线 | 可编译的 `rt64lib.dll`、压测配置、GPU Timestamp CSV 打点 | 2–3 天 |
| **Phase 1** | 双 `ID3D12Device` 初始化与跨卡 DMA 裸通路 | 双卡同步框架、3-Slot 共享堆、半屏拼接测试图、裸拷贝耗时数据 | 3–5 天 |
| **Phase 2** | 场景资源镜像与双卡独立 BVH 构建 | 双端资源广播层、双卡独立出图一致性比对（零几何/光照偏差） | 5–7 天 |
| **Phase 3** | 分屏路径追踪改造与合流统一降噪 | 空间分屏（Top/Bottom）+ 样本并行（Sample-Split）双模式原型 | 5–7 天 |
| **Phase 4** | 动态负载均衡控制器与带宽压榨 | 自适应分割线算法、像素格式压缩、`COPY` 与 `DIRECT` 队列重叠 | 4–6 天 |
| **Phase 5** | `sm64rt` 实机验收与模块抽离 | 多关卡基准报告、可复用的独立 `mgpu_pt_core` C++ 模块 | 3–5 天 |

### Phase 0：编译环境与单卡压测基线

1. 递归克隆 `DarioSamo/sm64rt-legacy-renderer`（拉全 DLSS / XeSS 等 submodules），使用 Visual Studio 2019/2022 + Windows SDK（10.0.19041.0+）编译 `src/RT64.sln`，跑通自带 Sample 与 `sm64rt`（`RENDER_API=RT64 EXTERNAL_DATA=1`）。
2. **微秒级打点**：在单卡管线中插入 `ID3D12QueryHeap`（`D3D12_QUERY_TYPE_TIMESTAMP`），将每帧耗时拆为 `BVH Update`、`RayGen Trace`、`Denoise + Upscale`、`Present` 四段并导出 CSV。
3. **构造纯 GPU 瓶颈压测档**：放开着色器/配置中的分辨率、每像素样本数（2–8 SPP）与最大弹射次数（4–8 Bounces）上限，确保现代旗舰单卡在 4K 下的 `RayGen Trace` 耗时稳定落在 **15–35 ms** 区间，避免受限于 CPU 或帧率上限。

### Phase 1：双 Device 初始化与跨卡 DMA 裸通路

1. 封装 `DualDeviceContext`：枚举 `IDXGIAdapter1`，自动绑定 Master / Worker，分别创建 `ID3D12Device5` 及各自的 `DIRECT` 与 `COPY` 命令队列。
2. 建立跨卡通信原语：
   * 在 Master 端创建 **3-Slot Ring** 线性共享堆（`D3D12_HEAP_FLAG_SHARED_CROSS_ADAPTER` + `D3D12_RESOURCE_DIMENSION_BUFFER`），通过 `CreateSharedHandle` / `OpenSharedHandle` 映射至 Worker。
   * 创建跨卡共享 `ID3D12Fence`（`D3D12_FENCE_FLAG_SHARED | D3D12_FENCE_FLAG_SHARED_CROSS_ADAPTER`）实现无 CPU 轮询的 GPU-to-GPU 同步。
3. **空载链路验证**：Worker 用 Compute Shader 往上半屏写入动态测试条纹，经 Async COPY 写入共享 Buffer，Master 收到 Fence 信号后拷回本地纹理并与下半屏拼接输出；实测 16 MB / 32 MB / 64 MB 的纯 PCIe 搬运耗时。

### Phase 2：场景镜像与双卡独立 BVH

1. 在 `rt64lib` 内部实现 **Resource Mirroring**（保持 `public/rt64.h` ABI 不变）：
   * **静态资源**（关卡网格、贴图、法线贴图、材质）：创建时双端各传一份，各自维护独立 Descriptor Heap。
   * **动态资源**（马里奥及 NPC 变形顶点、Instance 变换、球形光源、相机矩阵）：每帧从 CPU 同步广播至双端 Upload Heap，并发重建/Refit 各自 BLAS 与 TLAS。
2. **一致性回归测试**：关闭随机抖动或固定种子，让 Master 与 Worker 各自独立渲染全屏，在 CPU 端回读比对两张原始输出图，确保几何、UV、贴图与光照 100% 一致。

### Phase 3：路径追踪拆分与合流统一降噪

在 RayGen 常量缓冲中注入 `dispatchOffset`、`fullResolution`、`rngSeedOffset` 与 `splitMode`，实现两种模式供运行时热切换对比：

* **模式 A：空间分屏（Top/Bottom Spatial Split）**
  * Worker 派发 $W \times \text{splitY}$（偏移 $(0, 0)$），Master 派发 $W \times (H - \text{splitY})$（偏移 $(0, \text{splitY})$）。
  * **优先路线**：双端各自跑极轻量的全屏 Primary Pass 拿本地 G-Buffer，仅拆分重负载次级光照 Pass，Worker 仅回传上半屏未降噪光照结果，大幅节省 PCIe 带宽；对照组再测试连同 Primary 一起拆分并回传半屏 G-Buffer。
* **模式 B：样本并行（Sample-Split / SPP Split，对照实验）**
  * 适用于 $\ge 2$ SPP 场景：两张卡同时渲染全屏，各打一半样本（使用正交 RNG 种子偏移），Worker 回传全屏半采样 Radiance，Master 通过轻量 Compute Shader 加权平均后送入降噪器。

### Phase 4：动态负载均衡与流水线重叠

1. **自适应分割线控制器**：每帧读取上一帧 GPU Timestamp 测得的 Master 总耗时（含 `Trace_M + Denoise + Upscale`）与 Worker 耗时（含 `Trace_W + CopyOut`），按阻尼比例平滑更新分割比例 $\alpha = \text{splitY} / H$：

   $$
   \alpha_{t+1} = \text{clamp}\left(\alpha_t + k \cdot \frac{T_{\text{master}} - T_{\text{worker}}}{T_{\text{master}} + T_{\text{worker}}},\ 0.15,\ 0.85\right)
   $$

   阻尼系数取 $k \approx 0.25$，并限制单帧最大步长不超过 $\pm 2\%$，防止分割线抖动，使双卡几乎同时到达合流 Fence。
2. **带宽压缩**：测试将未降噪 Radiance 从 `RGBA16F`（8 Bpp）压缩为 `R11G11B10_FLOAT`（4 Bpp），将每帧 PCIe 拷贝量直接减半。
3. **异步重叠优化**：在 Master 端将 `CopyFromSharedBuffer` 放入独立 `COPY` 队列，与 Master 自己的下半屏 `DispatchRays` 重叠执行（或分 2–4 个 Sub-Strip 流水线回传）。

### Phase 5：实机验收与模块抽离

1. 替换 `sm64rt` 的 `rt64lib.dll`，在三个代表性关卡进行 30 分钟长稳与基准测试：
   * **Bob-omb Battlefield（室外大景深）**：验证天空盒占比大时动态分割线的收敛速度；
   * **Jolly Roger Bay（大面积水体折射与反射）**：测试高弹射重负载下的双卡算力扩展极限；
   * **Peach's Castle Lobby（室内多光源与漫反射弹射）**：检验分屏线处降噪与时序累加是否存在接缝或闪烁。
2. 抽离 `DualDeviceContext`、3-Slot 共享堆、Timeline Fence 与动态负载均衡器为独立 C++ 模块 `mgpu_pt_core`，为后续移植至其他 D3D12 + DXR 重编译项目做准备。

---

## 4. 算法方案对比与量化验收标准（KPI）

### 算法模式取舍对比

| 维度 | 静态 50/50 空间分屏 | 动态负载均衡空间分屏 | 样本并行（Sample-Split） |
| :--- | :--- | :--- | :--- |
| **算力扩展上限** | 低–中（易受天空/地面不均拖累） | **高（预期 $1.65\times$–$1.85\times$）** | **极高（天然 50/50 绝对均匀）** |
| **每帧 PCIe 拷贝量** | 半屏缓冲（约 16–32 MB @ 4K） | 约半屏缓冲（随 $\alpha$ 浮动） | 全屏 Radiance（约 32–64 MB @ 4K） |
| **适用 SPP 范围** | **1 SPP 至任意高 SPP** | **1 SPP 至任意高 SPP** | 仅 $\ge 2$ SPP（1 SPP 无法拆分） |
| **接缝 / 降噪风险** | 中（需严格对齐全局坐标与 RNG） | 中（需防分割线移动带出历史残影） | **极低（无空间边界接缝）** |

### 原型验收硬指标

* **算力扩展率**：4K 高负载压测档（单卡纯 Trace $\ge 20\text{ ms}$）下，动态负载均衡双卡帧率相对单卡基准达到 **$\ge 1.65\times$**（理想目标 **$1.75\times$–$1.85\times$**）。
* **画质一致性**：静止视角下双卡合并图与单卡参考图 **$\text{SSIM} \ge 0.995$**；动态转动视角时分割线附近肉眼无可见亮度断层、噪点阶跃或 1px 错位。
* **额外延迟开销**：跨卡同步与合流带来的端到端额外延迟控制在 **$\le 3$–$5\text{ ms}$**。
* **稳定性**：连续运行 30 分钟 + 多次热切窗口分辨率/全屏 + 频繁切换拆分模式，零 TDR、零死锁、零显存泄漏。

---

## 5. 源码插桩清单（`src/rt64lib/`）

### 5.1 C++ 入口文件

| 模块层级 | 典型文件位置（`src/rt64lib/`） | 双卡原型插桩要点 |
| :--- | :--- | :--- |
| **C API 边界** | `public/rt64.h`<br>`private/rt64_lib.cpp` | 保持 ABI 不变，在资源创建/销毁与每帧提交入口拦截并转发至双端镜像层 |
| **设备与队列** | `private/rt64_device.h/.cpp` | 植入 `DualDeviceContext`：LUID 选卡、双 `ID3D12Device5`、双端 `DIRECT`/`COPY` 队列、3-Slot 共享堆与共享 Fence |
| **资源与场景镜像** | `private/rt64_scene.h/.cpp`<br>`private/rt64_mesh.h/.cpp`<br>`private/rt64_texture.h/.cpp`<br>`private/rt64_instance.h/.cpp` | 将单卡资源对象改为双槽位包装（Master + Worker）；静态资源双端上传，每帧动态顶点/矩阵/光源双发，双端并发更新 BLAS/TLAS |
| **帧管线与调度中枢** | `private/rt64_view.h/.cpp` | **核心改造文件**：注入分屏 CB 字段、插入 Timestamp Query、双端分屏 `DispatchRays`、Worker 写入共享 Buffer + Signal Fence、Master Wait Fence + 拼接全屏后走原降噪/超分 |
| **管线状态与 SBT** | `private/rt64_shader.h/.cpp`<br>`private/rt64_pso.*` / `rt64_sbt.*` | 双端各自创建并持有一份相同的 RTPSO 与 SBT（不可跨 `ID3D12Device` 共享） |
| **降噪 / 超分 / 合成** | `private/rt64_dlss.*`、`rt64_fsr.*`、`rt64_xess.*` 等 | **仅在 Master 端初始化与执行，Worker 端跳过** |

### 5.2 HLSL 着色器改造点（`src/rt64lib/shaders/`）

1. **扩展帧级常量缓冲**（`GlobalParams.hlsli` / `ViewParams.hlsli`）：

```hlsl
uint2 dispatchOffset;   // Worker: (0, 0), Master: (0, splitY)
uint2 fullResolution;   // 完整渲染分辨率 (W, H)
uint  rngSeedOffset;    // Sample-Split 模式正交随机种子偏移（空间分屏为 0）
uint  splitMode;        // 0 = SingleGPU, 1 = SpatialSplit, 2 = SampleSplit
uint2 _mgpuPad;
```

2. **全局化像素坐标与分辨率**（所有 RayGen 着色器）：

```hlsl
// 必须将 DispatchRaysDimensions().xy 替换为 fullResolution，防止投影拉伸错位
uint2 globalPixel = DispatchRaysIndex().xy + dispatchOffset;
float2 uv = (float2(globalPixel) + 0.5f) / float2(fullResolution);
```

3. **全局化 RNG 与 Blue Noise 种子**：使用 `globalPixel` 与 `fullResolution.x` 初始化随机种子（Mode B 额外混入 `rngSeedOffset`），确保同像素无论归属哪张卡，物理采样与噪点频谱完全一致。
4. **UAV 读写策略**：原型期 Worker 端按完整 `fullResolution` 分配输出 `RWTexture2D`，直接写 `gOutput[globalPixel]`，`CopyTextureRegion` 时仅框选 `[0, splitY)` 拷入共享 Buffer，彻底避免局部索引越界。
5. **新增着色器**：`MgpuSampleMerge.hlsl`（仅 Mode B 用，对双卡全屏半采样缓冲做 `0.5 * (master + worker)` 合并）。

### 5.3 Clone 后快速定位锚点（`rg`）

```powershell
# 1. 设备、队列与 SwapChain 初始化入口
rg -n "D3D12CreateDevice|CreateSwapChainForHwnd|EnumAdapters" src/rt64lib/

# 2. 所有 DXR 光线追踪派发点与 Pass 顺序
rg -n "DispatchRays\(" src/rt64lib/

# 3. BLAS/TLAS 构建与每帧更新入口
rg -n "BuildRaytracingAccelerationStructure" src/rt64lib/

# 4. 所有需要替换为 globalPixel / fullResolution 的 HLSL 危险点
rg -n "DispatchRaysIndex|DispatchRaysDimensions" src/rt64lib/

# 5. RNG 种子初始化与弹射/采样数循环
rg -n "initRand|random|bounces|samples" src/rt64lib/shaders/
```

---

## 6. 高危避坑指南

1. **严禁在 RayGen 中直接使用 `DispatchRaysDimensions().xy`**：分屏派发时该函数返回的是局部高度（如 `splitY` 或 `H - splitY`），不替换为 `fullResolution` 会导致上下半屏视野拉伸错位。
2. **动态分割线必须对历史帧透明**：动态调整 `splitY` 时，必须保证每个像素的着色公式与 RNG 序列仅由 `globalPixel` 决定，不随归属卡改变，避免破坏 Master 端时序重投影（Temporal Reprojection）。
3. **跨卡共享堆一律使用线性 Buffer**：避免使用 `ROW_MAJOR` 跨卡 `Texture2D`（驱动兼容性极差），统一走 `Texture → Cross-Adapter Linear Buffer → 本地 DEFAULT Texture` 的 `CopyTextureRegion` 路径。
4. **窗口 Resize / 全屏切换时严格双端 Flush**：必须在两个 `ID3D12Device` 上分别插入 Fence 并 `WaitForSingleObject` 彻底排空 `DIRECT` 与 `COPY` 队列后，再释放并重建共享堆与 Render Target，防止跨卡句柄悬空引发 TDR 黑屏。