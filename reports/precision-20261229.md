# Sample 多弹射与换卡检查

本轮只验证渲染输出。RT64 Sample 采用原生 3840×2160、DI 8、反射 8、关闭降噪，主副卡为两张 RTX 5090。采集有额外读回，不用于估算游戏帧率。

## 复核旧版 GI

[分区回放](rows-20261229.md)遗留的 37 个差异像素中，28 个在流式复制前段，9 个在尾段。两帧尾段都从第 2083 行开始。差异处 Alpha 均为 32。三个相关构建（0d5b153c49f947fe、fea370effa1df833、223b7b3f5bd45701）中检查的 45 份着色器源码及生成文件逐字节相同。未核对驱动内部编译结果。

- `night-fp-old-a/b` 从 `smoke-20261229-043910` 选取原构建。EXE 和 DLL 哈希均与 `night-pci-sample-a` 一致。相同参数、不加诊断读回，两次的 20 个输出文件完全相同。分界行分别为 1597/1594 和 1596/1596。与最初记录比较仍有两份 GI 不同，严格一致性检查返回 1。两份最终 PPM 一致。
- `night-fp-position-a` 用新构建 3ed3c620dd93eb3e 回放原始分区，三种模式覆盖 24,844,800 个主射线位置，RGBA32F 世界坐标逐字节相同。副卡输出、回传和合流一致。原始记录缺少这些中间值，根因仍未确认。
- 修复了旧计划缺少新增采集字段时读取失败的问题。离线复核 36 组含双卡模式的采集，共 1,150 个 PPM 与 RGBA16F 文件，只有最初两份 GI 与各自的显示卡基准不同。14 组有当次渲染 PCI 证据，22 组仅能核对图像。另两组仅有单卡，按设计排除。

## 多弹射

通过 Sample 的 `--bounces` 选择已有的漫反射路径积分器，所有任务使用相同的弹射上限。GI 8 代表每像素 8 条路径。第 98–103 帧含一次切镜。以下 4 组的双卡 GI 和 RGB 都与本组显示卡单卡逐字节一致。

| 运行 | 弹射上限 | 主卡 → 副卡 PCI 总线 | 第 99 → 100 帧分界 | 副卡 GI 像素 |
|---|---:|---|---|---:|
| night-fp-pt1-a | 1 | 01 → 03 | 1199 → 1558 | 16,688,640 |
| night-fp-pt8-a | 8 | 01 → 03 | 1211 → 1570 | 16,427,520 |
| night-fp-pt8-b | 8 | 03 → 01 | 1337 → 1621 | 15,095,040 |
| night-fp-pt8-c | 8 | 01 → 03 | 1194 → 1553 | 16,584,960 |

前两组在构建 223b7b3f5bd45701 上运行。两种弹射上限之间六帧单卡 GI RMSE 为 0.005904–0.005913，说明深度选项改变了输出，不能用来判断哪一组更接近真实光照。后两组使用新构建并打开世界坐标采集。两方向共 31,680,000 个副卡像素的世界坐标与各自主卡一致。交换主副卡后，全部 48 个对应输出文件哈希一致，与 pt8-a 的 48 个文件也一致。

## 在项目根目录运行

先替换本机 LUID，再交换两个 LUID 用新编号 `pt-reverse` 重跑第一行。世界坐标每卡每像素占 16 字节。仅在需要时启用。

~~~powershell
python -B tools/dev/run.py pt-direct --master MASTER_LUID --worker WORKER_LUID --split-pass gi --modes pose-stream --width 3840 --height 2160 --di 8 --gi 8 --bounces 8 --reflections 8 --warmup 98 --frames 6 --capture-every 1 --swing --present tearing --audit-rows --audit-positions
python -B -m tools.dev.row_audit runs/pt-direct
python -B -m tools.dev.row_audit runs/pt-reverse
python -B tools/dev/check_replay.py --reverse-pair runs/pt-direct runs/pt-reverse
~~~

`--same-build` 要求相同方向，`--reverse-pair` 强制交换两卡。两者都要求相同二进制、当次 PCI 证据和相同渲染设置。默认仍比较不同构建。退出码 0 为图像一致，1 为图像不同，2 为输入或证据错误。`partitions_equal` 单列测量帧的分界是否相同，动态调度允许不同分界。中间缓冲区另由 `row_audit` 检查。
