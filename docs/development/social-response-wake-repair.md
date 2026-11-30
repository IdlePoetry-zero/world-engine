# 社交响应复审过期排程修复

## 复演范围

只读检查 `.runtime/autonomy-evidence/controlled-mountain-shrine-quiet-dioe0sv4` 中的官方云端山地神社运行。证据记录 150 条事件、终点 tick 18900、分支 `0f2ef9b5-f452-5022-b4b2-f73dc60bc059`，当时因 `scheduled_event_overdue_reconciliation_required` 暂停。检查使用只读 SQLite 连接；未改动证据库。

从初始状态起按命令批次重放全部 150 条事件，得到的状态哈希与证据库分支头完全一致：`f0ec8c1af0a7adb8613038e08bc4415512e687e6ae2a953920220566980920ce`。

## 故障链

- 序列 118（tick 14400）登记了一条 v3 私人协作请求，收件人当时有资格响应，`response_opportunity_tick=14400`。旧 reducer 只为 v2 社交请求运行响应复审协调，因此这条 v3 请求没有创建收件人复审日程。`plan_window` 没有越过既有的到期日程。
- 序列 149（tick 18900）是另一名 NPC 发出的 v2 问题。这个无关事件触发全局待响应请求协调；协调选中序列 118 的旧请求，并把它保存的机会时间 14400 当作当前时间，首次创建日程 `cd3142a0-9886-5e10-936b-75df91b276c8`，其 due_tick 为 14400。
- 后续计划窗口在 tick 18900 正确识别该排程已过期并暂停。因此故障在“v3 初次登记未唤醒、后续跨请求协调复用陈旧时间”，不在时钟推进越过已有资格复审。

## 修复与兼容边界

新增创世策略标记 `npc_current_response_schedule_v1`。新世界启用后，v3 私人请求变更会和 v2 一样登记响应复审；协调发现存储的响应机会已早于当前 tick 时，会按当前人员、日程与可用性重算下一时点，并要求新策略的响应日程不得排在当前 tick 之前。

标记关闭或缺失时，reducer 保留此前 v3 与陈旧时间的解释，以便旧事件从创世重放时逐字节维持既有状态哈希。正式新开局由内容包显式启用该标记；包版本登记由世界包维护者负责。该改动不直接改写旧存档或其 SQLite 行。旧存档继续游玩时，过期队列的事件化修复仍需由后续兼容路径处理。

## 验证

定向测试覆盖：标记关闭时 v3 轨迹不新增唤醒、标记启用时 v3 请求于当前可用时点排程、陈旧机会时间重算、过期新策略日程校验拒绝，以及同 tick 复审进入正常 NPC 计划决策门。

```text
.runtime/venv313/Scripts/python.exe -m pytest tests/rules/test_social_request_speech.py tests/domain/test_npc_social_response.py tests/simulation/test_npc_review_engine.py -q
26 passed
```

只读旧轨迹复演仍匹配原始分支头哈希；第一次出现过期日程仍位于序列 149，证明回放语义未被新策略标记改写。
