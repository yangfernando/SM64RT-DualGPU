# 实时进关相机与 GI 历史

在两张 RTX 5090 上，实时宿主会把加载画面当作新关卡首帧的插值起点。问题在主副卡分工之前就出现了，两张卡记录的错误姿态完全相同。JRB 第 419 次更新的插值权重只有 0.024558，视点约为 (36, 173, 59)，锁步参考却是 (-7122, 1351, 1482)。

## 修复与验证

无帧率上限的宿主在新关卡或区域的第一次更新直接使用当前快照。后续更新继续插值，游戏逻辑时钟保持 30 Hz。新运行在 plan.json 中记录 entry_snapshot，检查器会拒绝在进关时使用不完整插值、残留历史或多次提交。旧日志可按原条件复查。

构建 bce1a5b2ef8e7a97，host_route.exe 摘要前缀 4e82a4b21a83，主副卡 PCI 地址 01:00.0 和 03:00.0。运行编号为 `night-rtcam-{jrb,bob,lobby}-{b,c,ref}`。b 为旧宿主，c 为修复后实时测试，ref 为同一新构建的锁步采图。另有未启用相机记录的旧基线 night-rtcam-jrb-a。

| 关卡 | 进关逻辑帧 | 修复前俯仰 | 修复后和锁步参考 | 全程双卡相机对数 | 关内重投影帧 / 渲染帧 | 关内未渲染的更新 | 关内 FPS |
|---|---:|---:|---:|---:|---:|---:|---:|
| JRB | 419 | +0.03° | +61.875° | 407 | 236 / 237 | 2 | 49.87 |
| BOB | 419 | −0.21° | −9.053° | 495 | 325 / 326 | 0 | 69.00 |
| 大厅 | 300 | −0.34° | −15.557° | 307 | 136 / 139 | 122 | 15.91 |

三组 c 各执行 560 次更新，时钟均在 29.9998–30.0001 Hz。双卡逐帧对齐使用宿主提交编号，保留逻辑帧和子帧编号。三关进关时的视点、视线、垂直视场角、场景计数和天空绑定状态都与 ref 一致。相机记录无法证明最终颜色逐像素相同。重投影帧数按 temporal 标志统计，未测每个像素的历史命中率。实时时间包含诊断开销，不能计算等量吞吐加速比。

## 切镜与未通过项

沿用两卡就绪时间相对差小于 5% 且连续 3 帧的确认条件。JRB 和 BOB 从进入目标关卡起分别过了 18 和 6 个渲染帧才确认收敛。JRB 第 491–494 次更新的四个切镜窗口都只有一帧，第 496 次更新后再过 4 帧才确认收敛。BOB 原先第 420 次更新的切镜标记消失。

大厅第 303 和 306 次更新时，快照间隔均为 3，渲染器清空 GI 历史但保留了动态分区。第 308 和 310 次更新的切镜窗口太短，第 312 次更新后过 5 帧确认收敛。大厅 139 帧中有 129 帧就绪时间差小于 5%，仍无法每次逻辑更新都出图。没有调整调度算法。三次 c 均有 22 条纹理预缓存跳过记录，尚未逐项定位。未做长稳。

## 复现

运行前构建渲染器及 `python -B tools/host/build.py --live`，检查两卡空闲。以下为 JRB，BOB 使用相同帧号，大厅将采图起点改为 300、结束改为 303。各次使用独立运行编号。

```powershell
python -B tools/host/live.py --test entry-jrb-live --width 3840 --scene jrb --gi 8 --bounces 8 --ticks 560 --realtime --audit-health --audit-camera
python -B tools/host/live.py --test entry-jrb-ref --width 3840 --scene jrb --gi 8 --bounces 8 --ticks 422 --capture 16 --capture-start 419 --audit-resources --audit-devices --audit-camera --probe-worker
python -B tools/host/check_live.py runs/entry-jrb-live
python -B tools/host/check_live.py runs/entry-jrb-ref
python -B tools/host/camera.py --entry runs/entry-jrb-live runs/entry-jrb-ref
```
