# 机构实务响应修复

## 结论与证据口径

现代都市 2.17.0 连续运行记录中的 `core.organization_strategy_review_resolved.v1` 共 **136 次、覆盖 48 家机构**；这 136 次都没有提交机构实务动作。`evidence.json` 只保留 40 条 review 样本，不能把样本数当成总数。按既有数据库逐项核对，35 家只有储备调拨目标，12 家有岗位开关目标，另有 1 家登记了本地供水服务目标。旧岗位开关只改已登记 posting 的 `status` 和 `revision`，本身不创建求职目标、报名或任职。

证据来自 `.runtime/autonomy-evidence/controlled-modern_city-continued-v_rqe6z5/evidence.json` 与该运行的 `core.organization_strategy_review_resolved.v1` 数据；此世界锁在 modern_city 2.17.0。幻想乡对照采用 `.runtime/autonomy-evidence/controlled-mountain-shrine-continued-5qfdj0bd/evidence.json` 的 mountain-shrine 1.9.0 六个月运行。该运行有 60 次机构复审记录；证据导出同样只保留最多 40 条 review 样本。`.runtime/autonomy-evidence/gensokyo-controlled.py` 是规则替身控制器，适合检查可重放的调度链，不作为真实模型决策质量证据。

现代都市期末 272/272 名居民都有实物食物和饮水；137 名居民至少有一项伤势，135 人有饥渴类伤势，4 条旅行伤记录与总人数有重叠。另一项审计记录 751 次伤前有 708 次至少一类库存为零，且家庭按 30 天周期同时收获，短缺风险集中在收获前的月末空窗。期末库存充足不能说明早期空窗不存在；期末库存充足也不构成机构应无条件送水的依据。修复保留现有真实需求阈值，不以降低门槛增加救助次数。

本次只采用 `E:\TXQQ\download\world-engine-audit-report.zip` 中“不要让组织都只跑储备复审”的方向，以及 `E:\TXQQ\download\world-engine-deep-diagnosis-and-optimization-plan.md` 中按组织使命与事件条件选择行动的合理部分。行动仍由已登记章程、权限、人员、岗位、技能和账户决定；不采用报告提出的任意效果提案、自动同意或凭空创建事实与资源。

## 新增的两条正式响应路径

### 使命技能练习通知

`offer_skill_development` 为 v3 注册技能与使命短板创建一个可选练习目标。开局只在某位在册活跃成员确实拥有使命映射技能时挂载；复审时，全部活跃成员均须低于登记的 60 技能线，收件人不能在最近 30 天练过该技能，也不能已有未解决通知。通知只唤醒该成员的计划复审并写入 goal；成员选择计划并完成 `world.action.train.v1` 后，技能进度才会改变。通知不自动训练、不任职、不承诺工资，也不拨付资源。

使命意图与候选技能是显式内容映射，运行时只选择成员已登记的第一项匹配技能：

| 使命意图 | 候选技能顺序 |
| --- | --- |
| readiness | `skill.navigation`、`skill.local_knowledge`、`gensokyo.observation` |
| records | `skill.research`、`skill.investigation`、`skill.local_knowledge`、`gensokyo.observation` |
| access | `skill.mediation`、`skill.social`、`gensokyo.observation` |
| stewardship | `skill.agriculture`、`skill.local_knowledge`、`gensokyo.observation` |
| maintenance | `skill.repair`、`gensokyo.technology` |
| supply | `skill.local_knowledge`、`skill.social`、`gensokyo.technology` |
| practice | `skill.social`、`skill.research`、`gensokyo.magic`、`gensokyo.declaration` |
| service | `skill.care`、`skill.social`、`gensokyo.observation` |
| community | `skill.social`、`skill.local_knowledge`、`gensokyo.observation` |

如果成员没有相关技能，内容安装器不会替其创建技能；该组织会留在“只有储备目标”的可查计数中。

### 真实岗位的机构通知

`offer_work_application` 只引用本机构已经登记、当前开放的 posting。系统复用岗位资格检查：必须存在登记的有薪班次和足够雇主工资账户余额；应聘者须在现场、具有岗位要求的技能与兼容作息、持有工资账户、没有在任工作或另一项未解决的求职目标，并且岗位仍有容量。一个复审最多向一个候选人送达目标。

个人主动发现与机构送达共用同一个 `posting_id + posting revision + 30 天周期` 目标 ID 和同一 `world.action.take_job.v1` 条件。若同一人已经收到或选中该岗位，不会重复产生目标。NPC 选择该目标并把它写进自己的计划后，`take_job` 会重新核对 posting、在场、资格、容量和雇主条件；成功时直接记录 `OccupationAppointedEvent` 并建立 `WorkAssignment`。当前规则没有独立的等待审批阶段：报名选择与任职由这个正式动作一次结算。工资只在以后完成登记班次时发生。

可见性投影已把本地开放岗位放入 `local_work_postings`。个人主动发现路径已有 `npc_personal_initiative_goals` 与 `npc_work_application_goal`；v3 新增的是组织发出的、带正式 review receipt 的通知。v2 的 `set_work_posting_status` 仍只改 posting 状态和修订号，不能代替这项通知路径。

### 已有供给和岗位处置仍受原约束

复审可以继续对真实短缺执行已登记的本地服务，条件仍要求同地人员的对应需求低于其临界阈值、其账户和实物库存均低于上限，并且组织持有匹配且可用的实物库存。岗位开关仍要求已登记工资储备满足原门槛。两类目标都只改变事件明确记载的账户、库存或 posting；能力评估不会把它们计作已经发放的求职机会。

## 覆盖计数

正式都市 seed 19 的 2.18.0 开局构建结果如下。这里的数目是**已登记的目标数和开局资格状态**，不是自动执行数：

| 世界包 | 机构 | v3 | 有使命技能目标 | 未映射使命技能 | 有岗位状态目标 | 有申请通知目标 | 当前有合格应聘者 | 有非储备目标 | 仍只有储备目标 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| modern_city 2.18.0，seed 19 | 48 | 48 | 43 | 5 | 12 | 12 | 12 | 46 | 2 |
| low_magic_feudal 2.18.0，seed 19 | 48 | 48 | 39 | 9 | 12 | 12 | 0 | 41 | 7 |
| long_life_cultivation 2.18.0，seed 19 | 48 | 48 | 39 | 9 | 12 | 12 | 0 | 43 | 5 |

三种世界的岗位通知目标都指向现有岗位。feudal 与 cultivation 在 seed 19 开局没有通过真实工资、作息、技能和在场条件的候选人，因此不能把 12 个通知目标描述成 12 次已经投递的机会。组织以后有合格候选人且 posting 仍开放时，正式复审才会生成通知回执。

幻想乡 mountain-shrine 1.10.0 新开局有 10 家组织：5 个 v3 和 5 个保留 v1。5 个 v1——命莲寺、月兔地面调查队、鬼杰组、劲牙组、虹龙洞采掘一方——在该章节均为 0 活跃成员、没有授权职位持有人；相关人物波次尚未到达，因而不能执行组织复审实务动作。

5 个 v3 当前都有授权经办人。守矢神社有在册的 `gensokyo.declaration`，山地河童有在册的 `gensokyo.technology`；两者分别获得一项与 mission 对应的技能练习目标。河童的“维修”使命优先映射到器具技能，即使复合章程另提研究。红魔馆馆务、Prismriver 演奏队和山地天狗集体没有对应的在册使命技能；这个开局也没有组织工作 posting，所以三者仍只有储备目标。安装器不会替它们发明技能、岗位或雇主资金。

## 版本、回放和验证边界

通用社会世界 2.18.0 与幻想乡 1.10.0 的新开局绑定 `organization_strategy.v3`。2.17.0 与幻想乡 1.9.0 继续使用原 v2/v1 策略语义；旧存档不被静默升级。1.10.0 继承 1.9.0 的个人压力、夜间可用时段、周期复审和共享训练政策；比较测试确认两版本夜间时段一致。

复审事件仍是 `core.organization_strategy_review_resolved.v1`。新增 `world_id` 与通知 receipt 都是可选字段；空值从序列化中省略，因此旧事件的 JSON 与哈希输入不变。新技能或岗位通知事件才写 `world_id`，用于按期限唤醒收件人的计划复审。Reducer 会用当前状态重新计算授权、候选和目标 ID，再提交 goal 与排程更新。技能/岗位通知没有账本分录；通知、NPC 计划选择、真实训练或任职分别由事件记录。

已运行局部岗位与训练验证：17 项通过；加入策略、内容、动作规则和岗位生命周期回归后，共 **107 项通过**。覆盖复审事件重放哈希、旧事件省略 `world_id`、收件人唤醒、无自动训练/付款、成员选中通知目标、真实 `take_job` 任职，以及个人发现与机构通知共用目标绑定。

```text
.runtime/venv313/Scripts/python.exe -m pytest tests/domain/test_organization_strategy_skill_development.py tests/domain/test_organization_strategy_office_action.py tests/domain/test_organization_strategy.py tests/rules/test_organization_strategy_rules.py tests/domain/test_npc_personal_initiative.py tests/domain/test_occupation_events.py tests/content/test_catalog.py tests/content/test_organization_strategy_diversity.py -q
```

`world-engine-audit-report.zip` 的角色/使命战略方向适合作为后续扩展提示；当前修复没有从私有 knowledge、未验证 agenda 或截断 review 样本推导公开调查事实。要增加事实发现或调查委托，必须先有合法送达且可见的证据、明确的接收人能力和独立的结果回执。
