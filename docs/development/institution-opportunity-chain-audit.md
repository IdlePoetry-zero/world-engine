# 机构机会与私聊因果链审计

使用 [只读账本分析工具](../../scripts/audit-institution-opportunity-chains.py) 核对已保存的机构岗位／技能机会，以及 NPC 私聊后续计划的送达链。工具只读 `evidence.json` 和 `world-engine.db`，不调用模型、不推进模拟，也不会输出私聊正文。

## 运行

每次云端复测完成后，传入该次运行目录；`evidence.json` 必须记录同一数据库分支的 `last_seq` 和 `final_hash`。

```powershell
.runtime/venv313/Scripts/python.exe scripts/audit-institution-opportunity-chains.py .runtime/autonomy-evidence/controlled-mountain-shrine-continued-5qfdj0bd --output .runtime/audit-institution-opportunities.json
```

这是旧幻想乡账本的可运行示例；对新复测，把目录替换为新生成的运行目录，并为输出选择唯一文件名。省略 `--output` 时，JSON 写到标准输出。工具核对数据库中的 branch `head_seq/state_hash` 与证据文件相等，并验证该分支从祖先分支可见的事件序号连续、头事件处于完整提交边界。事件只读取到这个 head；分析不等同于从创世重放，也不重新计算 `state_hash`。输出的 `boundary` 应与复测证据一起归档。

## 归因规则

- **岗位机会**：机构复审事件必须带 `work_application_offer` receipt。收件人后续创建／修订的计划须明确包含 receipt 的 `offered_goal.id`；执行回执须是同一人、同一 `posting_id` 的任职事件，并且计划已消费 `take_job` 步骤、在 `evidence_refs` 中引用该任职事件。
- **技能机会**：复审 receipt 中的人员、GoalRecord、技能 ID 必须相互一致；同一人的计划须选择该 GoalRecord 并消费对应 `train` 步骤。只有成功的训练结果和计划 `evidence_refs` 指向的技能组件变化共同证明该技能的 `trained_ticks` 增加，才计为已改变。
- **没有后续回执**：未观察到选择、任职或技能变化只表示“截至该 head 未能证明”。工具保留 `unknown`，不会把沉默解释为拒绝，也不会用同名岗位、相近时间或别人的技能变化补链。v2 旧复审不含 v3 receipt 时仍可运行，但旧岗位开关或储备动作不会冒充新岗位／技能机会。
- **跨月私聊**：消息须是双方可见范围严格对应的 pair-private `KnowledgeRecord`。接收人的下一条新计划须用 `reply_to_memory_id` 精确引用该消息并将原发送者列为对象；后续反向私聊须通过 `speech_reply_to` 回指原消息，且计划 `evidence_refs` 引用送达事件。正文不进入输出。当前以“至少经过 30 个世界日”作为月尺度；`crossed_30_day_windows` 是固定 30 日分桶，不代表历法月名。

稳定匹配键包括目标 UUID、人物 UUID、岗位 UUID／技能 ID，以及事件 `sequence/tick`。输出中会分别保留机会递送、计划选择和结果回执的序号与 tick，便于从账本复查。

岗位链的 `appointed` 表示 `OccupationAppointedEvent` 已建立 `WorkAssignment`，不表示角色已完成班次或收到工资；这些后续需要独立出勤／薪资事件才能确认。

## 合成规则回归

机构路径的合成事件链已有测试覆盖递送回放、目标选择、无自动训练／任职，以及选择后才发生的训练／任职。复核命令：

```powershell
.runtime/venv313/Scripts/python.exe -m pytest tests/domain/test_organization_strategy_skill_development.py -q
```

可以先把工具指向旧的已校验数据库，确认它在没有 v3 receipt 时仍输出计数为零，并可照常分析私聊链；真实云端数据应在复测完成后运行，不能与正在进行的锁定运行并行推进。

## 旧账本只读试运行

以下示例均来自各自 `evidence.json` 锁定的 head。两个旧库都没有 v3 opportunity receipt，因此岗位／技能递送链数量为零；私聊部分仍能通过消息 ID、下一计划引用、反向私聊回执及计划 `evidence_refs` 精确连接：

| 账本 | 原私聊记录 | 接收人下一计划 | 送达的回复记录 | 计划结果回执 |
| --- | --- | --- | --- | --- |
| 都市 2.17.0 | seq 2,123 / tick 1,245,600；`d9548cb7-83fb-5b5c-a5e4-0b77d294520b` | seq 9,977 / tick 5,076,000；`989d829a-ccef-5bdf-a13d-74aabd786012` | seq 9,981 / tick 5,076,000；`537bbe8f-a63b-55a1-820c-c1b9f343ecbc` | seq 9,984 / tick 5,076,000 |
| 都市 2.17.0 | seq 3,911 / tick 2,210,400；`2f5297b2-944f-5d6c-af16-c6ffbf4eeabb` | seq 9,485 / tick 4,881,600；`1a72c6a1-6463-5527-bbd1-0068318f7686` | seq 9,488 / tick 4,881,600；`479ea1ec-bc94-55a7-a53f-9acf5ad593df` | seq 9,491 / tick 4,881,600 |
| 幻想乡 1.9.0 | seq 1,328 / tick 1,260,000；`92bf9a2b-0e11-5b09-bd4d-206467d71f9e` | seq 4,272 / tick 4,871,700；`193de18b-9f6b-5d65-8a85-d299d3d61c3e` | seq 4,275 / tick 4,871,700；`f223c75f-d34c-5d32-a4b4-f2f0908ee319` | seq 4,278 / tick 4,871,700 |

三条链的来源消息与下一计划至少相隔 30 个世界日；计划参数精确引用原 `record_id`，送达事件的 `speech_reply_to` 也精确回指该记录，随后计划结果事件将送达事件纳入 `evidence_refs`。以上只证明这一条消息被回应并送达，不推断私聊正文含义或由此产生更远期社会效果。
