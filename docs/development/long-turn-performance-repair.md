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

现有长跑证据同时确认 reducer 是显著成本项。现代都市 continued 实存档到 seq 13,285，461 个实体，从创世重放哈希一致；其计时器记录 reducer 校验 26,671 次 / 8,781.19 秒，规范序列化 52,612 次 / 2,459.82 秒。幻想乡 continued 实存档到 seq 14,290，从创世重放哈希一致；reducer 校验 40,465 次 / 3,502.10 秒，规范序列化 83,703 次 / 1,293.58 秒。这些计时为嵌套累计，不能相加或据此单独归因全部墙钟时间。历史 `simulation-profile.pstats` 同样显示深拷贝、完整状态校验、规划和仓储读取均显著，故“序列化占全部 60%”并未由这批证据单独证明。

证据目录：

- `.runtime/autonomy-evidence/controlled-modern_city-quiet-n7l95h5d` → `.runtime/autonomy-evidence/controlled-modern_city-continued-v_rqe6z5`
- `.runtime/autonomy-evidence/controlled-mountain-shrine-quiet-0gw6dgay` → `.runtime/autonomy-evidence/controlled-mountain-shrine-continued-5qfdj0bd`
- `.runtime/autonomy-evidence/simulation-profile.pstats`

旧长跑的 `replay_equal` 是既有引擎源码哈希对应版本的证据；本次新批次在两个相同账本片段上复核 reducer 重放哈希，但没有把 13k–14k 事件的整条云端存档重放一遍。

## 检查点与缓存建议的核对

两份长跑数据库的 `world_snapshots` 表为空，说明当前确实没有自动周期快照。外部报告提出每 200 个事件自动建快照，适用于降低从最近检查点起的读取回放量；它不会减少每个新事件对分支当前投影的 reducer 校验，也不会缩短明确要求 `from_genesis` 的验收重放。快照仍需校验序号、版本、时间和状态哈希。抽样长跑投影 JSON 已达约 2.5–6.0 MB，固定周期重复写入会增加数据库体积和事务写入工作，因此本次不加自动快照。

已验证状态缓存限制为 2 个条目，按多分支交替读取时可能出现淘汰；但长回合作业主要反复使用一个活动分支，当前证据没有证明它拖慢本轮推进。缓存已有 24 MiB 序列化字节上限。现代都市 6 MB 状态下，深拷贝中位数约 0.176 秒，而“规范序列化后再解析”的中位数约 0.283 秒；幻想乡 3.5 MB 状态分别约 0.103 秒和 0.063 秒。用更大缓存或 JSON 重建统一替换深拷贝都没有跨背景证据支持，暂不修改缓存策略。

## 验证

通过：

```powershell
.runtime\venv313\Scripts\python.exe -m pytest tests\domain\test_world_state_validation.py tests\domain\test_hash_compatibility.py tests\storage\test_repository_transactions.py tests\storage\test_checkpoint_replay_range.py tests\storage\test_event_payload_storage.py -q
```

新增用例覆盖一次完整批次入口、每事件替换记录校验、全球状态不变式、拒绝伪造嵌套模型、旧字段存在性、输入图隔离和序列化调用数。仓储回归覆盖事务回滚、幂等、乐观版本、SQLite 并发竞争、提交后重放及检查点范围。全量云端长跑需在其他并行源码变更固定后，使用新的源代码摘要和隔离存档重新锁定。
