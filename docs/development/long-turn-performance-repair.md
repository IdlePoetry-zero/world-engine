# 长回合性能修复与外部诊断核验

日期：2026-12-01

核对外部材料：`E:\TXQQ\download\world-engine-audit-report.zip` 和 `E:\TXQQ\download\world-engine-deep-diagnosis-and-optimization-plan.md`。报告分析基线为 `6515b44`；当前工作树已包含其后的状态序列化优化，因此按当前源码、现存长跑账本和相同事件片段复核结论。

## 结论

外部报告正确指出 reducer 每个事件都会重新序列化并校验整个状态，这会让成本随事件数和状态大小同时增长。当前 `_validated_state` 已跳过更新字段的旧值序列化，但仍构造完整的状态 JSON 并调用 `WorldState.model_validate_json`。实测两个真实账本的同批事件在保留每事件完整不变式检查后，领域 reducer 用时约减半，输出状态哈希一致。

报告提出的直接 `model_copy(update=...)` 加“批次末尾”校验不适合直接采用。世界状态含实体、资源、知识、定时事件等跨记录约束；每事件仍须校验新旧引用、组件形状、资源账户、时间和生命周期不变式。只在批次末尾校验会允许无效中间状态被后续 reducer 使用，单纯 `model_copy` 也可能带入未校验的嵌套 `model_copy(update=...)`。

## 实现

`_trusted_reducer_batch` 是 reducer 模块的私有作用域，由仓储层在已校验的提交和回放边界使用。它先复制输入图，避免批次输出与原状态共享可变组件。批次中的每次 reducer 更新都会：

- 对新增或替换的嵌套记录执行 Pydantic JSON 校验；对未改动且身份相同的已验证记录做结构共享。
- 校验所有更新字段和容器约束，保留兼容序列化对旧字段有无的区分。
- 对每个候选状态运行完整的 `WorldState.validate_state_invariants`，包括跨实体引用和生命周期检查。

普通 `apply_event` 继续使用原先的完整状态验证路径。仓储提交和仓储回放在各自已经检查过的状态版本、租约、事件范围及事务中启用批次作用域。domain 模块不依赖 storage；仓储仅调用 reducer 的内部批次接口。批次状态通过 `ContextVar` 限定在当前执行上下文，异常时恢复，不改变并发提交锁、乐观版本条件、幂等回执或事务提交边界。

快速路径也覆盖了所有 45 个 `WorldState` 字段：集合字段按声明的键、成员类型和字段级长度约束校验；标量、日历和可扩展 JSON 字段按各自完整注解校验。可扩展 JSON 仍拒绝 NaN/Infinity。回放 observer 收到深拷贝的提交状态，不能通过浅层可变的 metadata/components 引用改写后续重放。

## 同账本测量

从实存档提取完整事件载荷后，各用同一段 128 条连续事件分别执行原逐事件 `apply_event` 路径和新批次路径。数据库以只读模式打开。事件解析不计入下表；新路径时间包含 reducer 循环，并加上单独测得的起始状态深拷贝中位数。

| 账本 | 起始状态 | 事件序号 | 实体数 | 原路径 | 新路径（含深拷贝） | 加速 | 终态哈希 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 现代都市续跑 | seq 3,439 | 3,440–3,567 | 461 | 25.513 秒 | 12.437 秒 | 2.05× | `646268f0eba13e541368c2f4a83ffa288e4850f0893f61cbadebebcf506f61b1` |
| 幻想乡续跑 | seq 7,562 | 7,563–7,690 | 98 | 5.849 秒 | 2.838 秒 | 2.06× | `ec337682bce7472a3552d11ec43c937a8b809c4c14a55871c462631a4716f103` |

两种路径产生逐批一致的终态哈希。测量覆盖了两种背景、真实实体及组件规模和真实账本事件，不外推为 15–50 倍，也不替代完整云端续跑或创世重放验收。完整性与事务边界的定向回归见下方测试结果。

## 回放入口与写入量复核（2026-12-02）

继续使用现代都市 continued 的历史验收库，以 SQLite `mode=ro&immutable=1` 打开，不改动原账本。选择从创世开始到 seq 128 的前缀；seq 128 是完整命令边界，窗口含 17 个 NPC 计划命令。反复测量得到：

| 回放路径 | 中位耗时 | 样本 | 终态哈希 |
| --- | ---: | ---: | --- |
| 旧入口复制状态并重新解析 NPC 计划事件 | 31.052 秒 | 2 | `46f25bf9c4dc3211d87b9a84e016b83a96e24d706c980d153c84e7a68da3f722` |
| 复用已解析事件，并在回放独占状态上跳过入口深拷贝 | 23.920 秒 | 2 | 同上 |

独立测量中，单独复用已解析的 NPC 计划事件只节省约 0.8%，因此不把它当作主要收益；这项改动避免同一 payload 经过两次事件 schema 解析。复用事件并关闭独占回放状态的入口复制后，固定前缀用时下降约 23.0%。完整状态哈希保持一致。`_state_at_seq` 仅对从初始状态或快照 JSON 新建、且由本次回放独占的对象关闭入口复制；提交路径仍使用默认深拷贝。每个事件仍走增量记录校验和完整跨记录不变式验证，观察者继续收到深拷贝状态。

对 128 事件回放做一次 `cProfile` 分段采样（采样会放大墙钟时间，故只用于定位）：106 次 `_trusted_reducer_batch` 入口累计约 25.4 秒，主要为状态深拷贝；17 次 NPC 计划批次重算累计约 20.3 秒；`_validated_state` 累计约 18.4 秒。它们有嵌套，不能相加。采样指向状态复制和 NPC 计划规则复核，而非磁盘读取或 JSON payload 解码，是本次优先优化所有权安全的入口复制的依据。关闭复制只影响实测确认可独占的回放对象。

另从同一历史数据库生成隔离 SQLite 副本，保持同一分支快照、状态版本和命令内容，在各副本提交一条相同的单事件 `core.tick`。基线整份投影写入与现版精确 tick 文本替换均产生 seq 13,286 和相同哈希 `4b0de3e35fac8201ffc7cabeb6189ac89ff6d2945b2de4a677da169538566ecc`。基线提交向 SQL 绑定 6,005,965 字节投影 JSON，数据库加 WAL 增长 828,152 字节；精确替换不绑定整份 JSON，数据库加 WAL 增长 61,832 字节，原投影仍为 6,005,965 字节且仅 tick token 改变。最新单次计时分别为 0.752 秒和 0.723 秒，不据此声称延迟收益。试过 SQLite `json_set` 后，SQLite 重序列化了整份投影：虽然绑定字节变为零，数据库加 WAL 增长却上升到 9,340,072 字节，因此没有采用。现有投影格式和读取/备份接口保持不变；不需 schema 迁移。

精确替换仅对 `core.tick` 单事件、空 payload、无工单、顶层旧 tick 精确匹配、没有历史候选捕获或投影复用，且 reducer 已证明除 tick 外没有状态字段变化、存量 JSON marker 唯一且格式受支持时启用。marker 或状态条件不满足则沿用完整投影写入。此限制避免对嵌套同名字段、批量事件或未知格式误替换。

复跑历史 A/B（读取账本使用 immutable URI，写入比较只改临时 SQLite 备份）：

```powershell
.runtime\venv313\Scripts\python.exe scripts\benchmark-historical-storage.py `
  --database .runtime\autonomy-evidence\controlled-modern_city-continued-v_rqe6z5\world-engine.db `
  --tenant-id c1c34d3b-9545-4bfa-ac7a-1bf9b4c90b93 `
  --user-id 54ca5428-f342-4fb8-aeb5-4f67ff907a0d `
  --world-id 2f1abc3a-b0b9-5419-8136-4fb2438a279d `
  --branch-id 85e5fe38-081a-5cff-80e7-d297ad4bdbe7 `
  --through-seq 128 --samples 2
```

脚本逐项比较回放时间与哈希，并从两个同源临时备份各提交确定性的 tick，报告 SQL 绑定投影大小、存储投影大小、数据库加 WAL 增量、事件范围和状态哈希。`--write-only` 可只运行写入 A/B，并在两臂显式关闭周期快照。`--checkpoint-replay-only` 可只比较创世回放与 pinned checkpoint 回放。

只复跑上面的快照恢复 A/B：

```powershell
.runtime\venv313\Scripts\python.exe scripts\benchmark-historical-storage.py `
  --database .runtime\autonomy-evidence\controlled-modern_city-continued-v_rqe6z5\world-engine.db `
  --tenant-id c1c34d3b-9545-4bfa-ac7a-1bf9b4c90b93 `
  --user-id 54ca5428-f342-4fb8-aeb5-4f67ff907a0d `
  --world-id 2f1abc3a-b0b9-5419-8136-4fb2438a279d `
  --branch-id 85e5fe38-081a-5cff-80e7-d297ad4bdbe7 `
  --through-seq 128 --samples 2 --checkpoint-replay-only
```

现有长跑证据同时确认 reducer 是显著成本项。现代都市 continued 实存档到 seq 13,285，461 个实体，从创世重放哈希一致；其计时器记录 reducer 校验 26,671 次 / 8,781.19 秒，规范序列化 52,612 次 / 2,459.82 秒。幻想乡 continued 实存档到 seq 14,290，从创世重放哈希一致；reducer 校验 40,465 次 / 3,502.10 秒，规范序列化 83,703 次 / 1,293.58 秒。这些计时为嵌套累计，不能相加或据此单独归因全部墙钟时间。历史 `simulation-profile.pstats` 同样显示深拷贝、完整状态校验、规划和仓储读取均显著，故“序列化占全部 60%”并未由这批证据单独证明。

证据目录：

- `.runtime/autonomy-evidence/controlled-modern_city-quiet-n7l95h5d` → `.runtime/autonomy-evidence/controlled-modern_city-continued-v_rqe6z5`
- `.runtime/autonomy-evidence/controlled-mountain-shrine-quiet-0gw6dgay` → `.runtime/autonomy-evidence/controlled-mountain-shrine-continued-5qfdj0bd`
- `.runtime/autonomy-evidence/simulation-profile.pstats`

旧长跑的 `replay_equal` 是既有引擎源码哈希对应版本的证据；本次新批次在两个相同账本片段上复核 reducer 重放哈希，但没有把 13k–14k 事件的整条云端存档重放一遍。

## 周期快照与缓存建议的核对

两份历史长跑数据库的 `world_snapshots` 表此前为空。现版在每个完整命令边界检查该分支距最近快照（没有快照时从 `fork_seq` 起算）的事件距离，达到 200 个事件便在同一提交事务内写入一个校验点。`WORLD_ENGINE_SNAPSHOT_INTERVAL` 可设置其他非负周期；设为 `0` 会关闭自动快照。创建重复命令会在快照判断前走幂等返回；并发提交仍由分支状态版本 CAS 决定唯一成功者，快照按 `branch_id` 保存并受 `(branch_id, last_seq)` 唯一约束。SQLite 写入失败时，快照、事件、命令和分支投影一起回滚。

旧库已有 `world_snapshots` 表，空表也支持：若没有存量快照，周期从分支 `fork_seq` 起算，无需 schema 迁移。分支快照继续经过现有序号、版本、tick、状态哈希校验。普通回放可以从最新校验点继续；明确要求 `from_genesis=True` 的审计路径仍从 branch initial state 开始，不读取周期快照。自动快照不减少每个新事件对当前分支投影的 reducer 校验。

历史只读账本的独立恢复 A/B 在 seq 64 建立中间检查点，从 seq 64 replay 到完整命令边界 seq 128：创世回放中位数 28.081 秒，固定 checkpoint 回放 14.229 秒；双方终态哈希同为 `46f25bf9c4dc3211d87b9a84e016b83a96e24d706c980d153c84e7a68da3f722`。快照构建在计时区间外并放在临时副本中，因此该结果只量恢复路径，不能视为快照写入成本或完整云端长跑的收益。

历史分支投影为约 2.5–6.0 MB；周期快照会对该完整投影增加一次持久化。因此纯 `core.tick` 投影写入 A/B 的两个隔离副本都显式使用 `snapshot_interval=0`，保证表格仅比较投影写法。两次同条件测量的整份投影 SQL 参数均为 6,005,965 字节、DB 加 WAL 增长分别为 815,792 和 828,152 字节；精确 tick 替换不绑定投影 JSON，DB 加 WAL 增长 61,832 字节，序号与哈希一致。此纯写 A/B 不计入快照体积；快照恢复另以上述结果验收。

已验证状态缓存限制为 2 个条目，按多分支交替读取时可能出现淘汰；但长回合作业主要反复使用一个活动分支，当前证据没有证明它拖慢本轮推进。缓存已有 24 MiB 序列化字节上限。现代都市 6 MB 状态下，深拷贝中位数约 0.176 秒，而“规范序列化后再解析”的中位数约 0.283 秒；幻想乡 3.5 MB 状态分别约 0.103 秒和 0.063 秒。用更大缓存或 JSON 重建统一替换深拷贝都没有跨背景证据支持，暂不修改缓存策略。

## 验证

通过：

```powershell
.runtime\venv313\Scripts\python.exe -m pytest tests\domain\test_world_state_validation.py tests\domain\test_hash_compatibility.py tests\storage\test_repository_transactions.py tests\storage\test_checkpoint_replay_range.py tests\storage\test_event_payload_storage.py -q
```

新增用例覆盖一次完整批次入口、每事件替换记录校验、全球状态不变式、拒绝伪造嵌套模型、旧字段存在性、输入图隔离和序列化调用数。仓储回归覆盖事务回滚、幂等、乐观版本、SQLite 并发竞争、提交后重放及检查点范围。全量云端长跑需在其他并行源码变更固定后，使用新的源代码摘要和隔离存档重新锁定。
