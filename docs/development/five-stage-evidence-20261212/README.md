# 五阶段改造的验收材料

[试玩与验收报告](../five-stage-acceptance-20261212.md) · [原始审计](../audit-2026-12-12/README.md) · [改造目标](../five-stage-goal-20261212.md)

## 数据分支与停点

| 逐人和机构明细 | 阶段 | 地点 | 事件头 | 起点哈希前 12 位 | 停点哈希前 12 位 |
|---|---|---|---:|---|---|
| [G1-away](G1-away.json) | 到期，访谈完成 | 人间之里 | 492 | `114737463269` | `52efbf585242` |
| [G1-stay](G1-stay.json) | 到期，访谈完成 | 人间之里 | 493 | `114737463269` | `9714b866464a` |
| [G2-away](G2-away.json) | 到期，访谈完成 | 人间之里 | 488 | `bdca930312a3` | `e96ff2b9d071` |
| [G2-stay](G2-stay.json) | 到期，访谈完成 | 人间之里 | 486 | `bdca930312a3` | `6a225f14fb69` |
| [G3-away](G3-away.json) | 到期，访谈完成 | 人间之里 | 263 | `bdca930312a3` | `92669cc99e17` |
| [M1-away](M1-away.json) | 途中暂停 | Harbor Ward | 884 | `49d5b76b2d0b` | `e04ed77b9361` |
| [M1-stay](M1-stay.json) | 到期，访谈未完成 | Central of Harbor Ward | 904 | `49d5b76b2d0b` | `93b65434ce29` |
| [M2-stay](M2-stay.json) | 途中暂停 | Central of Harbor Ward | 65 | `9e2e1a3be314` | `d987018728b9` |

## 网关和时延

| 分支 | 逻辑调用 | 尝试 | 传输完成 | 输入 | 其中缓存 | 输出 | 调用 P50 / P95，秒 | 错误分类 |
|---|---:|---:|---:|---:|---:|---:|---|---|
| G1-away | 82 | 84 | 84 | 453,355 | 350,582 | 12,824 | 1.589 / 4.465 | invalid_output × 2 |
| G1-stay | 82 | 84 | 84 | 459,732 | 257,408 | 12,452 | 1.846 / 4.524 | 无 |
| G2-away | 89 | 93 | 93 | 427,163 | 355,062 | 15,575 | 1.748 / 4.341 | invalid_output × 1 |
| G2-stay | 88 | 92 | 91 | 450,000 | 382,710 | 13,640 | 1.531 / 4.115 | invalid_output × 2、network × 1 |
| G3-away | 78 | 80 | 80 | 448,308 | 343,158 | 9,693 | 1.514 / 4.243 | 无 |
| M1-away | 235 | 235 | 233 | 1,302,412 | 644,478 | 24,423 | 1.98 / 4.235 | invalid_output × 2、client × 2 |
| M1-stay | 241 | 242 | 241 | 1,343,380 | 230,656 | 27,753 | 1.898 / 4.256 | invalid_output × 2 |
| M2-stay | 9 | 9 | 1 | 6,822 | 4,480 | 345 | 0.156 / 5.712 | network × 2、client × 6 |

[三份真实订单的离线预检](order-preflight.json)保留计划序号、决策前已提交的事件头、原始时刻和数量。对照仅重交同一挂牌的两份购买提案，比较能否进入计划。没有执行新的交易。

## 如何查一条证据

1. 先按组别和线路找 JSON。G 是幻想乡，M 是现代都市。stay 表示留在原地，away 表示出发后计划返回，暂停时以实际地点为准。先核对各自的开局哈希。同一组两条线必须相同，G3 重新生成的开局也与 G2 哈希相同。
2. 在 `residents` 查人名。每行的 `review` 按事件序号、世界时刻、结果和原因排列，`planned` 是计划创建序号和候选能力序列，`action` 是开放行动的序号、时刻、类别和结果。复审不等于行动。出发、抵达、日常接触、发言、听到、私人记事、赠予和请求均单列。一次接触批次可能对应多人。本人记给自己的内容只算 `self_note`。两端的私密交流不计算成两件不同的事。
3. `first_due_at_opening` 与 `next_tick` 是原始排程和停点可见的下次候选时刻，单位均为世界秒。最长间隔包括开局至首次、末次至停点的截断区间。没有复审或开放行动时区分未到期、没有后续排程、处理过日程却没产生开放行动和刚好停在待处理时刻。尚未到期者仍可能有日常活动。
4. `organizations` 列出活跃机构、复审窗口、选中目标、未满足条件和实际邀请。邀请给谁、目标状态和对应计划独立成列。没有治理结构的服务点与尚未到期的主体分开。已关闭机构的例行排程检查列在 `inactive_reviews`，不纳入活跃分母。
5. `linked_recollections` 中 recalled 是本次可定位的早期记忆序号，acted 是后来行为，observed 是记录该行为和引用的记忆。recalled 为 0 表示这份材料未映射到此段内的独立知识事件。不能据此断言该人从未获知它。具体后果见[逐项核对的事件关联](causal-receipts.json)，按世界独立编号。
6. `initial_hash` 是起点。重放使用 `from_genesis=True` 和提问前的事件头 `before_questions`，断言实际状态哈希等于原始停点。暂停分支要求停点序号和时刻都与已保存窗口一致，不移动时钟。interview_complete、interview_incomplete、paused_before_target 分别标识访谈完成、演化到期但未取得完整访谈、未到目标即停。现场只能引用当时的玩家投影。附件为作者审计视角，含剧透。
7. 逻辑调用、网关尝试、实际进入传输预算器的请求有三种口径。逻辑调用按请求归并，重试有独立尝试，预算器可以在发送前拒绝。未知费用保留，账本行数不能当成成功回复。token 为逻辑记录中可读用量之和，不能替代供应商账单。耗时分位数取最近秩，非流式没有首字数据时保留 null。中断后重新取得租约，窗口统计与恢复脚本进程运行秒数覆盖区间不一定一致。

## 本地复现

- 运行环境为项目指定的 Windows Python 3.13。项目根目录使用 `.runtime/venv313/Scripts/python.exe -B -m pytest -q`。本轮另以不含三处既有修改的临时源码快照分组。契约核对命令为 `.runtime/venv313/Scripts/python.exe -B scripts/generate-client-contracts.py --check`。
- 前端目录运行 `npm run lint`、`node --test`、`npm run build`。开发机装有 Edge，测试解释器装有 Playwright，回到根目录运行 `.runtime/venv313/Scripts/python.exe -B scripts/check-play-recovery.py`。浏览器依赖在另一解释器时用 `--browser-python`。环境变量 `WORLD_ENGINE_BROWSER_EVIDENCE=1` 会写出两张截图。临时本机库用 HTTP 替身验证操作，禁止将其结果当成真模型台词。
- `scripts/check-supply-priority.py` 可离线生成[供给排序对照](supply-priority.json)。[原基线](baseline-benchmark.json)和[候选树](candidate-benchmark.json)由 `scripts/benchmark-living-npc-prefetch.py` 固定模型延迟对照，保留终态和强制上下文失效实验。
- 复盘已存在的隔离存档时运行 `.runtime/venv313/Scripts/python.exe -B scripts/summarize-five-stage.py --include-stopped`。只读取本机本轮存档和用量，输出脱敏摘要。不上传数据库、凭据、供应商原文、私人会话与个人存档。仅凭公开摘要可以检查事件号、统计和哈希对应关系，无法在另一台机器重放原始全部事件。
- 新的付费试玩需要本地已启用 DeepSeek 连接、系统凭据、推荐包和独立预算授权。脚本 `scripts/play-five-stage.py` 的 `--prepare` 只准备隔离世界，`--cloud gensokyo` 或 `--cloud modern` 才会触发付费调用，`--line stay` 与 `--line away` 分路。若用 `--recheck` 或 `--final-check`，准备与执行须带相同选项。各路共用一份上限账本，程序退出不会返还未知费用。现有作业不要删除账本或重置额度。路线受阻后核对地点和状态才可显式重选。自由采样不期待复现某段台词或某个剧情结果。
