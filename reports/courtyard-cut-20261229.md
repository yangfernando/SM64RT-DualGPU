# 后院切镜与快照替换

4K 原生分辨率，GI 8，最多 8 次弹射，五轮空间滤波，主卡在合流后处理历史。渲染器 f4976f4b30d7ea5f，实验宿主 d37c4b10ff69。两张 RTX 5090 的 PCI 地址分别为 01:00.0 和 03:00.0。以下采图都用隔离存档，等待每次绘制和文件写入完成，不用于计时。

## 进关和转向

`night-yard-a-s` 使用单卡，`night-yard-a-f` 使用 01→03，`night-yard-a-r` 使用 03→01。两次双卡运行分别启动进程，在启动前指定角色。三组各有 462 帧有效绘制，采集第 656～661 次更新。

| 更新 | 事件 | 正向分界行 | 反向分界行 | 每组复用历史的像素 |
| ---: | --- | ---: | ---: | ---: |
| 656 | 进后院 | 1620 | 1620 | 0 |
| 657 | 镜头转向 | 1620 | 1620 | 0 |
| 658 | 恢复重投影 | 1284 | 1291 | 6,388,278 |
| 659 | 继续积累 | 1241 | 1248 | 6,388,278 |
| 660 | 继续积累 | 1217 | 1217 | 6,388,278 |
| 661 | 继续积累 | 1217 | 1215 | 6,388,278 |

- 正反两组分别与单卡比对 6 帧原始 GI、降噪后 GI 和最终 RGB，36 对文件 SHA-256 相同。两次双卡之间另比对 4 帧的当帧 GI、上一帧缓存与运动向量，12 对文件 SHA-256 相同。所有 RGB 的 SSIM 均为 1。
- 两帧重置分别有 8,294,400 和 6,388,278 个命中像素。每张图逐像素检查四通道有限，历史权重只能为 0 或 8。重置帧没有历史输入文件。
- 从 657→658 起每组检查四次相邻帧变化，全图和新旧分界附近的 RGB、GI 时间残差均为零。正反向分别检查副卡回传的 18,282,240 和 18,236,160 个像素，合流前后逐字节一致。第 658 次更新正向分区变化 336 行，移交的 1,290,240 个像素全部复用历史。
- 两次更新的视线点积为 −0.921203。通过 `camera.py --cut` 核对同一构建的实时组 `night-entry-4k-b`，进关和转向时的相机、投影和场景计数均与锁步正向组一致，均在第 658 次更新启用重投影。实时恢复帧允许插值，未与锁步图像逐像素比较。

## 快照替换

`night-yard-gap-s` 和 `night-yard-gap-f` 从第 661 次更新开始采集。逻辑更新全部执行，渲染线程不领取 664 和 665。共 671 次更新、669 次绘制，得到 9 对采图。双卡保留负载估计，分界由 1217 调至 1214。第 666 次更新的重置帧无历史复用。第 667 次更新场景实例数从 54 增至 78，6,200,379 个命中像素中有 6,118,122 个复用了历史。

9 对图像的原始 GI、历史权重、降噪后 GI 和最终 RGB 都一致。跨越缺口的两帧不计算时间残差，缺口前后共检查 7 个相邻帧对，GI 全图和分界处的时间残差均为零。合流检查覆盖 30,731,520 个回传像素。人为制造的两次快照替换不能代表长时间游玩的替换频率。

## 复测命令

先在 VS x64 环境运行 `tools\dev\test.cmd` 重建 CPU 比较工具。以下 PowerShell 命令使用新运行号，在两卡空闲时逐条执行。每组结束后再启动下一组。

```powershell
$base = '--width','3840','--ticks','661','--capture','1','--capture-start','656','--gi','8','--bounces','8','--audit-filter'
$dual = '--probe-worker','--audit-devices','--audit-resources','--audit-camera','--audit-textures','--audit-history','--audit-import'
python -B tools/host/live.py --test yard-s @base --single
python -B tools/host/live.py --test yard-f @base @dual
python -B tools/host/live.py --test yard-r @base @dual --reverse-pair
python -B tools/host/check_reverse.py --courtyard-cut runs/yard-s runs/yard-f runs/yard-r
python -B tools/host/check_live.py runs/yard-f --reference runs/yard-s --exact --max-gi-temporal-rmse 0 --max-gi-seam-temporal-rmse 0
```

快照替换对照只需要单卡和正向双卡。另取运行号，将 `--ticks` 改为 671，`--capture-start` 改为 661，增加 `--snapshot-gap 664`，使用上面的 `check_live.py` 检查这两个目录。

实时对照使用相同构建、路线、分辨率和 GI 参数，另取运行号，去掉所有采图、导入、历史、设备、资源及滤波读回选项，保留双卡探测和相机、纹理检查，增加 `--realtime --audit-health`，执行 690 次更新。用 `python -B tools/host/camera.py --cut runs/yard-live runs/yard-f` 核对两个完整姿态和恢复时刻。
