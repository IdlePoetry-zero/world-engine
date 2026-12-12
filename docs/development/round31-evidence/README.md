# #31 复核数据的读法

[总验收](../round31-acceptance-20261213.md)按问题说明结果。本目录保留合成世界的脱敏作者审计数据，玩家看不到这份全局清单。序号只在同一路内比较。世界时间从 0 起算，每天 86,400 秒，表中的第 0 天指开局当天。不同背景在引擎中可使用不同日长。

| 对照 | 留下 | 离开后返场 |
|---|---|---|
| 旧都市 M1，接续上轮检查点 | [到访谈前 #904](voice-five-modern-stay/summary.json) | [到访谈前 #1028](five-modern-away/summary.json) |
| [幻想乡，53 天](gensokyo.md) | [到访谈前 #3177](month-gensokyo-stay/summary.json) | [到访谈前 #3062](month-gensokyo-away/summary.json) |
| [新都市，53 天](modern.md) | [留下明细](month-modern-stay/summary.json) | [离开明细](month-modern-away/summary.json) |

## 复核一人、一家机构

1. 先查 `starting_hash` 与 `genesis_verified`。同背景两线来自同一创世状态。时间线按 `pre_interview` 截断，提问后的终态另验，不把访谈本身算作自然演化。分段校验检查前缀封印、上一段终态哈希、下一段起点与提交边界。相等只能证明账本可重放，不能单独证明故事合理。
2. 在同一目录的 `people-*.jsonl` 按 `name` 或 `key` 查找。每行一人，文件清单见 `detail_files`。先看 `opportunities`（到期窗口、候选数、判定、原因与关联请求）、`first_effective_opportunity`、`last_effective_opportunity`、`next_trigger`。遇到缺失记录先看 `opportunity_gap_reason`。旧版本无候选数的空值不能当零。技术错误和规则拒绝不视为人物观望。
3. `methods` 依次记录建计划序号、时刻、能力、目的标记、对象标记、参数标记。一项计划的多步可共享序号。配合 `plan_results` 的实际消费步数、受阻原因及完成状态核实。第一步移动成功、第二步无法交谈，只能确认移动。 `routine_by_effect` 按结果归组保留原日常接触序号。多人共同参与一条世界记录时，不能按人数累加当成独立事件。
4. `differences` 比较起点与访谈前的终点。`restricted` 只列受限变化的标记。公开人物关系与当事人的私有体验可能同时改变。位置相同也可能中途往返。 `linked_recollections` 列本人可取回的证据与后来行动，正数才是能回指本期事件的序号。可知、提及、执行、导致某个人改变，各有不同证据要求。
5. 在 `organizations` 查开局到期、实际复审、上轮反馈、能做的项目、采取的行动和下次判断。 `assignments` 记录聘用及工资。岗位机会、投递、录用、实际到岗与付款均分开判断。没有治理机制、未到期、无需求、资源不足分别保留。

## 费用与复跑

[本轮传输汇总](attempts/summary.json)按独立账本归集，包含用于纠错的分叉。每 500 条分一个 CSV。用 `line + logical` 串起一项请求，再按 `retry` 和 `attempt` 核对。 `parent` 用于追溯调用链。金额列的单位是十亿分之一元或美元，不能跨币种合计。 `held` 为含费率补差的当前保守占用，已包括本次调用的已知上界，不能再加一次 `billed_upper`。 `original_held` 是补差前账本该行现值，成功收款后会变为估算费用。 `no_wire` 表示网关有记录、外层未实际转发。

`elapsed_ms` 记录外部请求时间，`gateway_ms` 记录网关路径。 `store_reserve_ms` 含整笔运营库预留。后段另记 `begin_immediate_ns`，是 SQLite 取得写事务耗时，包含执行语句本身。早期缺失留空。 `windows` 中暂停和恢复分列。世界作业的 `commit_ns` 包含写事务提交前的刷新，不含最后的事务提交返回。各阶段可能重合，不能简单相加。

旧费用追查见 [previous-accounting.json](previous-accounting.json)。历史与候选的 [查询测量一](cost-benchmark-before-rerun.json) 和 [查询测量二](cost-benchmark-after-rerun.json) 用相同数据规模。[七日早期缩时实验](week.json)仅用于定位热点。[完整时长对照](week-full.json)保留不达标及后续改进的测量。

[脚本](../../../scripts/summarize-round31.py)在本机对合成档复核，原始存档、聊天原文、完整提示、真实账户和凭据均不随项目提交。第三方能核对这些脱敏表和公开测试，无法从中重建个人存档或重新取得完全相同的云端措辞。
