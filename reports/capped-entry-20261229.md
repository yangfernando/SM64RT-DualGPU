# 限帧模式进关检查

旧版 `night-cap-jrb-60-a` 的庭院和 JRB 首次更新都只提交了子帧 0，插值权重为 0.5。现在新关卡或区域的第一次更新直接取当前快照，所有子帧的权重均为 1，下一次更新恢复原计划。保留显式限帧时的跳帧策略，默认无上限模式不受此处插值改动影响。

## 双卡相机对照

渲染器 a3f0c97b38399eb8，宿主 f7387e3f9cac。两张 RTX 5090，4K，GI 8，最多 8 次弹射。运行编号 `night-cap-jrb-{30,60,120,240}-b` 和 `night-cap-jrb-ref-b`。以本次进关第一次更新对齐，检查所有实际绘制的进关子帧。帧号允许随旧版跳帧漂移。四档的进关视点、视线、垂直视场角、场景计数和天空绑定状态都与锁步参考一致。BOB 的 60 档 `night-cap-bob-60-b` 和 `night-cap-bob-ref-b` 也通过了相同检查。

| 目标 FPS | JRB 有绘制记录的更新 | 未观察到的更新 | 已绘制帧 | 已观察更新内省略的子帧 |
|---:|---:|---:|---:|---:|
| 30 | 25 | 2 | 25 | 0 |
| 60 | 27 | 0 | 43 | 10 |
| 120 | 27 | 0 | 77 | 28 |
| 240 | 26 | 1 | 84 | 117 |

表内只统计 JRB 第 419 至 445 次更新。未观察到的更新由关卡内计数推得，不能据此认定逻辑未执行。最后一次更新在子帧 0 关闭记录，未计入省略的子帧。所有运行均带诊断，不能作为等量吞吐加速数据。

720p 的 `night-cap-jrb-240-small` 也通过同尺寸参考对照。另用 `night-cap-cycle-120-small` 连续切换场景，GI 2，最多 2 次弹射。3,058 帧双卡相机均配对。第 194、425、656、887 次更新分别绘制了 1、2、3、4 个进关子帧，各组内姿态一致。后院第 656 次更新的子帧 0、2、3 都重置了历史，未启用重投影，原因仍需单独排查。

## 关闭窗口

`night-cap-lobby-60-b` 未通过。第 326 次更新关闭记录后，GPU 还绘制了第 328 次更新，超出检查器允许范围。已修改实验宿主，在测试记录关闭后继续释放队列槽位，停止提交额外绘制。未放宽原先的关闭检查。

宿主 63c80569dbfe 的 `night-cap-lobby-60-c` 与 `night-cap-lobby-ref-c` 复查通过。限帧组 116 帧配对，关闭后额外绘制为零，进关姿态与同构建锁步参考一致。关闭逻辑修改后仅复测了大厅。

## 复现

先运行 `python -B tools/host/build.py --live`，然后用新编号串行运行。

```powershell
python -B tools/host/live.py --test cap-jrb-60 --width 3840 --scene jrb --gi 8 --bounces 8 --target 60 --ticks 445 --audit-camera --audit-textures
python -B tools/host/live.py --test cap-jrb-ref --width 3840 --scene jrb --gi 8 --bounces 8 --ticks 422 --probe-worker --capture 16 --capture-start 419 --audit-camera --audit-textures --audit-devices --audit-resources
python -B tools/host/check_live.py runs/cap-jrb-60
python -B tools/host/camera.py --entry runs/cap-jrb-60 runs/cap-jrb-ref
```
