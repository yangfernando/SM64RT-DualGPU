# 离线验证工具

从项目根目录运行 `python3 -m tools.validation`。工具只使用 Python 3.10+ 标准库，读取已有采集并输出 JSON。性能和图像可分别采集。`kind` 记录采集来源，只有实机采集使用 `measured`。测试夹具使用 `synthetic`，Phase 1 预测会标记为 `fixture-only`。

## 性能和版本回归

对 `--sweep` 或 `--swing` 完整周期回放，可按[开发指南](dev.md)运行 `tools.validation.sweep_plot` 生成 SVG。含 `pose-stream` 时以 `adaptive-wide` 为对照，显示副卡 GI 结束至主卡导入完成的时间、两卡就绪时差和帧时间。否则以 `bottom25fast` 为对照，第一项显示副卡分区占比。每个数据点取各轮相同周期位置的中位数。切镜恢复统计仍按实际各次事件计算，不能用折叠图估算尾延迟。

各模式的 `stability` 附加严格判据。每轮单独选该轮吞吐更高的单卡，再用双卡 FPS 除以它。将三轮等帧数的全部时长相加，选总耗时较短的单卡作为合并基线。`all_rounds_and_pooled_gt_1_8` 要求每一轮及合并加速均严格大于 1.8。完整的运动回放另从计时起点按 250 帧或 200 帧切成不重叠周期，每个周期单独选更快单卡，报告 `cycle_speedups_vs_cycle_fastest` 和 `cycles_gt_1_8`。这些统计不替代原有的项目中位数判据。

分项 CSV 中 `horizon`、`predicted_horizon` 为本帧投影地平线和上帧速度外推值，按画面高度归一化。`pose_rows` 为反馈之外的预调行数，`pose_cut` 为突变判定，`tail_rows` 为第二批 GI 行数。校准到同一帧起点后，`worker_ready_ms − worker_gi_end_ms` 是 GI 派发结束后到导入结束的剩余时间，含同步开销。它和主卡剩余计算可能重叠。`early_export_ms` 和 `early_import_ms` 分别统计两条 COPY 队列在副卡 GI 结束前已执行的活跃时间，不把队列之间重叠的时间相加。

沿用 [Phase 0 基线清单](../tests/fixture.json)的字段和帧 CSV。每个设备或运行模式的三个文件按轮次一一配对。下例文件名供采集端使用，填写同一次实验的实际构建标识、设备 LUID、回放和画质配置标识。

```json
{
  "kind": "measured",
  "revision": "build-revision",
  "scene": "Bob-omb Battlefield",
  "replay": "replay-content-id",
  "settings": "quality-and-present-settings-id",
  "width": 3840,
  "height": 2160,
  "warmup": 300,
  "frames": 1000,
  "display": "00000000-00000001",
  "timestamp_basis": "calibrated-qpc-frame-start",
  "adapters": {
    "00000000-00000001": ["master1.csv", "master2.csv", "master3.csv"],
    "00000000-00000002": ["worker1.csv", "worker2.csv", "worker3.csv"]
  },
  "modes": {
    "fixed50": ["fixed50-1.csv", "fixed50-2.csv", "fixed50-3.csv"],
    "dynamic": ["dynamic1.csv", "dynamic2.csv", "dynamic3.csv"]
  }
}
```

`settings` 应标识相同回放的内部及输出分辨率、总采样预算、弹射、种子、曝光、降噪、超分、呈现配置和在途帧数。切换显卡或分屏模式时沿用同一采集窗口。多场景汇总允许各场景使用不同回放，并要求构建、画质档、设备、模式和采集帧数相同。版本回归允许改变 `revision`，要求其他对照条件相同。

`master1.csv` 的帧号从零连续递增，总行数为 `warmup + frames`。`frame_ms` 使用主机 QPC 的相邻主卡 GPU 完成间隔，FPS 按采集帧总数除以该时间之和。可在同目录附带 `master1.passes.csv`。其帧号必须与主表相同，列如下，多余列可忽略。

```text
frame,blas_ms,tlas_ms,primary_ms,di_ms,gi_ms,refraction_ms,reflection_ms,merge_ms,post_ms,present_ms,wait_ms,split_y,worker_rows,master_ready_ms,worker_ready_ms
```

`split_y` 是内部渲染分割线，`worker_rows` 是该帧副卡处理行数，不适用时留空。时间戳使用同一帧起点的校准 QPC 毫秒值，声明 `timestamp_basis` 后填入。主卡记录合流前 DIRECT 完成，副卡分支记录已导入主卡的 COPY 完成。缺失时留空。仅有成对戳的同帧用于就绪差和新增关键路径 `max(0, T_W − T_M) + merge_ms`，报告同时列出有效帧数。`premerge_di_efficiency` 用每毫秒完成的帧工作量除以两卡全屏 DI 速率之和，要求本轮每帧都有成对时间戳。

```bash
python3 -m tools.validation performance runs/sky/manifest.json runs/water/manifest.json runs/lobby/manifest.json
python3 -m tools.validation regression runs/reference/manifest.json runs/candidate/manifest.json \
  --max-fps-loss 0.05 --max-p95-growth 0.05
```

性能报告包含三轮 FPS 及波动范围、帧时间 P50/P95/P99、各 Pass 分布、两张单卡的 DI 占比。每个模式分别相对较快单卡和显示主卡计算三轮配对加速并取中位数，多场景报告列出每个模式相对两张基线各自的最差场景。版本回归报告每轮 FPS 和帧时间百分位变化及 Pass 平均时间差，按三轮中位数检查容限。

每轮 `passes.balance` 记录就绪时差绝对值、相对时差 `abs(M-W)/max(M,W)`、相对时差不超过 5% 的帧占比和相邻帧分区变化行数。没有可用时间对时为 null。`sample-v1-sweep250` 在 125 帧的正整数倍切镜，`sample-v1-swing200` 在 100 帧的正整数倍切镜。从切换帧起，首次连续三帧相对时差不超过 5% 时，将第一帧与切换帧的帧号差记为 `recovery_frames`。缺测会打断连续计数，到下次切镜或记录结束仍未恢复则为 null。这个诊断指标与 1.80× 的整帧吞吐目标分开判断。

单独运行 `python -B -m tools.validation.cut_windows runs/swing-perf/manifest.json runs/swing-perf/cut-windows.json` 查看每次切镜当帧和从该帧起连续 10 帧的整帧加速比。按回放帧号选择计时区间内的完整窗口，不依赖控制器是否识别到切镜。每个窗口取相同轮次、相同帧号范围内耗时较短的单卡作为基线，合并时重新按所有窗口总耗时选一次单卡。文件记录各窗口起点、耗时、过线个数和最慢窗口，没有完整窗口时为 null。

## Phase 1 预测

清单的 `split_pass` 指定所拆通道，旧清单默认 di。选 gi 时模型按每卡的 `gi_ms` 分摊 GI，把 DI 留在主卡。分项汇总同时记录 `worker_gi_ms`、`worker_di_ms` 和两段 COPY 时间。模型只按行数估算工作量，无法反映天空与地面成本的差异。相同行数的顶部和底部区域可能有相同的预测和截然不同的实测。条带的有效行数须匹配实际载荷，不能直接套用固定半屏的传输时长。

```bash
python3 -m tools.validation predict runs/sky/manifest.json runs/transport/verify.csv \
  runs/transport/perf-idle.csv runs/transport/perf-both.csv \
  --ratios .25 .5 .75 --merge-ms 0.30 --resource-path ready
```

所需输入是两个单卡的三轮分项 CSV、通信微基准的原始 CSV、内部尺寸和合流耗时假设。上例的 `--merge-ms 0.30` 仅演示参数，使用实际测得或注明估算来源的耗时。预测匹配同尺寸、设备方向、上部行数和一段 RGBA16F 有效载荷。副卡行数按最接近整数取整，正好半行时向上取整。可加 `load=master` 的同档数据排查单卡计算争用。默认使用 `source=gpu`，可用 `--timing-source host` 单独分析主机计时。每档校验默认需要从帧号 4 起的 12 个成功帧及故意延时证据，按实际校验帧数设置 `--verify-frames`。

预测保留两端全屏 Primary，主卡保留 GI、折射、反射及其他固定工作。用单卡 DI 时长和像素占比分配 DI，副卡准备包括 BLAS、TLAS 和 Primary。乐观取空载 P50 与双卡计算 P50 的较小测值，典型取双卡计算 P50，保守取双卡计算 P95。`transfer_ms` 已包含到主卡可读取为止的回传时间，只进入副卡分支一次。合流、后处理和 Present 在分支最大值之后计算。帧时间基线含未另列的主卡固定工作。可用 `--master-extra-ms` 和 `--worker-extra-ms` 加入采集之外的排队、镜像准备或其他开销。此模型使用每轮帧时间与 Pass 均值，假设主要工作串行且每行 DI 成本相近，实测按墙钟 FPS 验证。

`--resource-path ready` 表示所需资源可正确传输或重建，历史依赖已解决。默认 `unresolved`，已判定路径不可用时传 `unavailable`。报告给出继续、调整、暂停或证据不足的状态及理由。若同份性能清单已有匹配的固定分屏实测，可加 `--actual fixed50=.5` 检查逐轮预测误差、MAE 和 RMSE。

## 同帧图像和动态接缝

```json
{
  "kind": "measured",
  "revision": "build-revision",
  "replay": "replay-content-id",
  "settings": "quality-exposure-and-color-space-id",
  "format": "ppm",
  "width": 1920,
  "height": 1080,
  "frames": [
    {
      "split_y": 540,
      "reference": {"file": "ref-123.ppm", "frame": 123, "input_id": "snapshot-123"},
      "candidate": {"file": "test-123.ppm", "frame": 123, "input_id": "snapshot-123"}
    }
  ]
}
```

每个采集文件需位于清单目录内，`frame` 和 `input_id` 从各端实际输入快照记录，建议用确定性快照摘要。两端标识必须匹配，帧号递增。逐帧设置 `split_y`，单位为该图像的行，全屏对照可省略。P6 PPM 要求 RGB8、`maxval=255`。降噪前线性光照使用 `"format": "rgba16f"`，指定共同的线性 PSNR 峰值 `"peak": 1.0` 或相应满量程。原始文件按行存储小端 FP16 RGBA，从左到右、从上到下，紧密排列。保留负值和高光，遇到 NaN 或无穷报告像素坐标。

```bash
python3 -m tools.validation images runs/sky/final-images.json --diff-dir runs/sky/diffs --diff-gain 4
python3 -m tools.validation images runs/sky/linear-di.json --max-seam-rmse 0.002
```

RGB RMSE、PSNR、分通道误差和亮度偏差采用捕获数据的数值单位，PPM 的满量程为 255，完全匹配的 PSNR 写为 `null`。最终图 SSIM 使用相同色域的亮度及 8×8 局部窗口，边缘窗口按有效像素数加权，PPM 默认门槛 0.995。Alpha 单独记录误差，也显示在差异图中。接缝报告覆盖分割线两侧各 16 行，并给出上下侧分别的误差。对有连续帧的回放，报告相邻帧 `candidate − reference` 残差的变化量，从完整画面和前后分割线附近定位闪烁或跳变。使用 `tools/dev/run.py --capture-every 1` 采集连续帧。在实机单卡重复基线确定容限后，可加 `--max-rmse`、`--max-seam-rmse`、`--max-temporal-rmse` 等参数。上例数值只演示用法。

`regression` 和 `images` 在门槛未通过时仍输出报告，退出码为 1。输入无效的退出码为 2。单元测试使用 `make test` 或在已构建 `build/frame_fixture` 时运行 `TMPDIR="$PWD/build" python3 -m unittest discover -s tests`。
