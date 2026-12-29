# 游戏宿主跨关卡换卡检查

构建 `3ed3c620dd93eb3e`，游戏宿主脚本路线，3840×2160 原生，GI 8，最多 8 次弹射，开启历史重投影和五次滤波。每次独立启动，使用隔离存档。正向由显示卡 01:00.0 负责主渲染，03:00.0 负责副卡 GI。反向互换两张 5090 的角色。每次双卡启动都先探测四帧实际传输，再按每个有效 DXR 帧核对设备 LUID、场景和绑定表。没有运行中切换显卡。

锁步采图保证相同的游戏更新序号。读回时间计入运行耗时，本轮不测实时帧率和加速比。

## 三路对照

运行名为 `night-swap-{hall,bob,jrb}-a-{s,fwd,rev}`。每条路线都从城堡外进入目标地图。两种双卡方向分别与同一单卡基准比较。

| 路线 | 每次有效 DXR 帧 | 实际采集的逻辑更新序号 | 入关首帧 | 双卡与单卡匹配的文件对 |
|---|---:|---|---:|---:|
| 大厅 | 234 | 420、421、425–430 | 425 | 48 |
| BOB | 166 | 295、419、450、481 | 419 | 24 |
| JRB | 166 | 295、419、450、481 | 419 | 24 |

16 个有效时刻共 96 对文件，原始 GI、滤波后 GI 和 RGB 的 SHA-256 均相同。图像比较器检查线性 GI、RGB 和历史长度，误差为零。大厅 422–424 以及另两条路线采样点 326、357、388 在加载期间没有有效 DXR 输出，已排除。

## 连续四帧

另跑 `night-swap-{hall,bob,jrb}-deep-{fwd,rev}`，从入关首帧起连续四帧。额外保留副卡导入值、当前采样、上一帧 GI 和运动向量。合流前后共检查 60,910,080 个副卡像素。每组首帧均重置且历史复用为零，之后三帧均通过历史检查。两个方向的采样、上一帧 GI 和运动向量逐字节相同。

| 路线 | 进关后第二帧复用像素 | 正向核对像素 | 反向核对像素 |
|---|---:|---:|---:|
| 大厅 | 8,076,940 | 13,144,320 | 13,198,080 |
| BOB | 7,027,936 | 8,528,640 | 10,824,960 |
| JRB | 67,091 | 4,024,320 | 11,189,760 |

大厅四帧均有单卡对照。BOB 与 JRB 的单卡基准在此窗口只有第 419 帧。420–422 直接比较正反向双卡，不能据此判定这三帧与单卡相同。JRB 第 420 帧只有 111,963 个表面命中，第 450 帧回升到 8,149,830 个，两个方向一致。尚未定位入关初期低覆盖的原因。

后续用 `night-swap-bob-deep-s` 和 `night-swap-jrb-deep-s` 补齐单卡采集。三关共 12 个连续采样时刻，正反向与单卡的 72 对文件全部一致。复测时在 `--entry-history` 后面加 `--require-single`，第一项传入包含每个时刻的单卡目录。该选项会拒绝缺少单卡对照的时刻。低覆盖调查见[相机报告](camera-20261229.md)。

## 复核方法

从项目根目录执行。以下命令使用本轮已有的本机数据。报告输出至标准输出，退出码 0 为通过，1 为结果不一致，2 为输入或证据错误。

~~~powershell
python -B tools/host/check_reverse.py runs/night-swap-bob-a-s runs/night-swap-bob-a-fwd runs/night-swap-bob-a-rev
python -B tools/host/check_reverse.py --entry-history runs/night-swap-bob-a-s runs/night-swap-bob-deep-fwd runs/night-swap-bob-deep-rev
~~~

重测使用未占用的编号，通过 `tools/host/live.py` 运行。共用 `--width 3840 --gi 8 --bounces 8 --audit-filter`。单卡加 `--single`。正向双卡加 `--probe-worker --audit-resources --audit-devices`，反向再加 `--reverse-pair`。连续采集的双卡另加 `--audit-history --audit-import`。

| 路线 | 三路对照参数 | 连续采集参数 |
|---|---|---|
| 大厅 | `--ticks 430 --capture 1 --capture-start 420` | `--ticks 428 --capture 1 --capture-start 425` |
| BOB / JRB | `--scene bob --ticks 481 --capture 31 --capture-start 295` | `--scene bob --ticks 422 --capture 1 --capture-start 419` |

JRB 使用 `--scene jrb`。保留上游已知的纹理跳过日志。本轮未改动上游代码、原版游戏或常用存档。
