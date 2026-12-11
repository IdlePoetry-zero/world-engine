# 七天 NPC 并发预取对照

[基准脚本](../../scripts/benchmark-living-npc-prefetch.py) 在独立的临时 SQLite 库中启动正式应用和模拟作业。执行前须移除 WORLD_ENGINE_DATABASE_URL、WORLD_ENGINE_DATA_DIRECTORY 和 WORLD_ENGINE_DATA_DIR 环境覆盖。负例已验证，设置外部数据库地址会在打开连接前终止。

```powershell
.\.runtime\venv313\Scripts\python.exe scripts\benchmark-living-npc-prefetch.py --beats 17 --latency-seconds 0.5 --timeout-seconds 120
```

模拟七天，每人位于独立地点，17 个错开的节拍，模型替身各等 500 毫秒后返回暂缓。作业并发上限 3，每批至多 4，整个作业最多预取 12 次。计时使用 time.perf_counter，包括执行器处理、提交和终态轮询。每组计时后从创世重放。

| 模式 | 墙钟耗时 | 模型调用 | 峰值并发 | 预取复核 |
| --- | ---: | ---: | ---: | --- |
| 关闭 | 10.0005 秒 | 17 | 1 | 无 |
| 开启 | 5.9471 秒 | 17 | 3 | 12 个命中 |
| 强制首次复核失效 | 7.5538 秒 | 20 | 3 | 9 个命中，1 个失效连同后续共弃用 3 个 |

三种模式均到达第 604800 秒，共 35 个事件。提交与创世重放的终态哈希均为 `5f8d9bf35052fbba4e59a25359fe5cd92c091e9b07628acfe6884aec8cc7ecaf`。人为失效时，执行器在真实决策点改用串行重算。重复调用会增加费用，故预取必须计入额度。

本次正常路径缩短 40.53%。更短的 200 毫秒测试曾测得 33.74%。[综合报告](issues-01-10.md) 还列出了 1 秒延迟三次重复、两份旧档的实际差异与局限。[逐组测量](issues-01-10-measurements.json) 保留一秒组全部哈希与重算记录。以上计时均不使用云端模型。
