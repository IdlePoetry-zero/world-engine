# Living World V4（六大深水区升级）真实 LLM 实测、验收标准与修复手册

> 适用分支：`feat/living-world-v4-deep-world`（基于 `feat/living-world-v3-live-tuning` `323f5a3` 切出，包含 `master` `ac72004` + 4 项实测调优 + 本轮 6 项深水区能力）
> 目标读者：Windows 端接手真实 LLM 实测、验收打分、问题定位与修复的 AI 工程师 / 开发者

---

## 0. 本轮新增的 6 项核心能力与不可违背的红线

本轮继续严格遵守 **超薄语义容器 × LLM 自由涌现 × 确定性可重放**（零题材硬编码、全字段 `exclude_if` 向后兼容、零新增顶层 `WorldState` 字段）：

1. **唯一叙事物件（守恒流转）**：`create_artifact` / `transfer_artifact`（生成确定性 `WorldEntity(kind="item")` + 唯一 `holder_id` 转移，解决“口头说对上了物证但世界里没有真实物件”的问题）。
2. **中观组织集体动向**：`OrgStanceNote`（挂载于 `MacroStateComponent.org_stances`，搭便车由月度 `invoke_macro_evolution_beat` 产出，如互助会贴告示、调度组限流、宗门发布通告）。
3. **三层分层记忆（阶段回忆录）**：`NpcInnerStateComponent.chapter_memories` + `inscribe_chapter_memory`（填补 30 天到数年长跑中 `recent_memories[-8:]` 与 `core_memories` 之间的中程记忆空白）。
4. **异步留信与捎话**：`AsyncNoteRecord` / `inbox_notes` + `leave_note`（允许给不在场或外出旅途中的角色留字条/捎话，严格本人可见投影）。
5. **前端镜头感与溯源呈现**：`PlaySceneCard.tsx` 新增「此刻印象」进门白描、「本地组织动向」、外地流言「外地传来」标识、以及玩家专属「留给你的字条与捎信」。
6. **叠加上一轮 4 项实测调优**：日常 `echo_seed` 接力引导、`_detect_recent_rut` 防局部话题打转、群像 `SpeedProfile.FAST` + 60–75s 有界超时防 180s 锁预算、承诺裁决前缀缓存优化、以及本地流言主观转述与陌生人口碑重估引导。

---

## 1. 实测前必跑的确定性回归门禁（Pre-Flight Gate）

```powershell
# 1. 新增 V4 与 V3 调优单测
pytest tests/domain/test_living_world_v4_deep_world.py tests/application/test_open_action_adjudicator.py tests/domain/test_living_world_v3_containers.py tests/simulation/test_living_world_beats.py -q

# 2. 全量后端回归（确认 3,090+ 旧测试与历史快照哈希 100% 绿灯）
pytest -q

# 3. 前端回归
cd frontend
npm test
```

---

## 2. 六大维度的真实 LLM 实测剧本与量化验收标准（每项 2 分）

沿用 `living-world-v3-live-acceptance.md` 的硬核证据口径：**只认实际落盘的事件、终态哈希与供应商用量回执，不凭口头叙述算通过**。

### 验收项 1：唯一叙事物件的守恒流转（目标：2/2）
- **实测剧本**：在都市或修仙存档中，安排角色冲印底片/绘制路线图/拓印碑文（触发 `create_artifact`），随后在同地交接给另一名角色（触发 `transfer_artifact`），最后让第三人在同一地点查看或围绕该物件互动。
- **验收标准**：
  - `2/2`：真实生成 `kind="item"` 实体（确定性 UUID），交接前后 `holder_id` 唯一守恒，旧持有人不再持有，离线重放终态哈希一致；
  - `1/2`：能生成但交接被规则拒或未在后续上下文中被正确引用；
  - `0/2`：模型始终只在文本里提物件，从未调用 `create_artifact` / `transfer_artifact`。
- **修复方向**：若模型不主动使用，检查 `open_action_adjudicator.py` 的 schema 描述与提示词示例；若出现把物件转给非同地人物被拒，强调 `new_holder_id` 必须取自 `actor.id` / `participant_ids` / `location.id`。

### 验收项 2：中观组织集体动向与进程钟联动（目标：2/2）
- **实测剧本**：将至少 1 个地区的 `MacroProgressClock` 推进到 ≥ 50%（如 3/6），跑 2–3 次月度 `macro_evolution_beat`。
- **验收标准**：
  - `2/2`：至少 1 次真实落盘 `OrgStanceNote`（关联本地真实组织或社区），且在 `project_public_macro_state`、`build_open_action_context` 与前端 `PlaySceneCard`「本地组织动向」及「此刻印象」中完整可见；非公开组织动向严格不泄露；
  - `1/2`：落盘成功但内容空泛或未与活跃进程钟呼应；
  - `0/2`：连续多次宏观 beat 均未产出任何组织动向。

### 验收项 3：玩家深度共游多轮对话实测（15 轮真实搅局，目标：2/2）
- **实测剧本**（补齐 V3 纯离线观察的空白）：由真实玩家（或对抗测试脚本）连续进行 **12–15 轮自由对话与行动**，必须包含：
  1. 当面撒谎或夸大其词（测试 NPC 是否会结合已有事实怀疑或求证）；
  2. 爽约后找借口圆谎（测试关系与记忆是否与账本一致）；
  3. 提及 10 轮前发生过的旧事或街头流言（测试上下文连贯性）；
  4. 检验 NPC 是否把 JSON 字段生硬背出来（反“设定集腔”）。
- **验收标准**：
  - `2/2`：NPC 反应贴合真实账本与性格边界（会怀疑/拒绝/冷淡，不讨好），对话自然无 AI 设定腔，且重要结果有真实事件落盘；
  - `1/2`：人设自然但出现 1–2 次无视已发生事实或过度顺从玩家；
  - `0/2`：对话与世界状态明显割裂。

### 验收项 4：中程记忆（`chapter_memories`）与 30–90 天防打转（目标：2/2）
- **实测剧本**：在都市或修仙存档连续跑 30 天（或跨季度 60–90 天），重点对照 V3 验收报告中指出的两个短板：
  1. `echo_seed` 自发产出率（V3 为 0/33）；
  2. `_detect_recent_rut` 触发后，角色是否真的在第 16–25 天主动切换话题/搭档，不再死磕同一门牌；
  3. 阶段告一段落时是否产出简短的 `chapter_memories` 摘要。
- **核心量化指标**：
  - 30 天内自发新建 `echo_seed` **≥ 2 条**，且至少 **1 条**在到期后被自然接住；
  - 同一对象+同一物件连续重复提问次数 **≤ 2 次**；
  - 稀缺字段（`inscribe_core_memory` / `evolved_life_pursuit` / `reputation_tag` / `inscribe_chapter_memory`）合计触发率控制在 **10%–25%**（既非 0，也不过度戏剧化）。

### 验收项 5：异步留信与异地捎话闭环（目标：2/2）
- **实测剧本**：当目标 NPC 正在外出旅行或身处另一地点时，由玩家或另一 NPC 触发 `leave_note` 留言；随后推进到目标 NPC 的下一次 `living_npc_beat` 或玩家打开界面查看。
- **验收标准**：
  - `2/2`：留言成功落盘至接收方 `inbox_notes`，他人视角完全不可见；接收方在 `unread_notes` 中看到并在后续行动中自然回应；玩家作为接收方时 `PlaySceneCard`「留给你的字条与捎信」正常渲染；
  - `1/2`：留言落盘与投影正常，但接收方模型忽略了 `unread_notes`。

### 验收项 6：成本、延迟、缓存与防超时稳定性（目标：2/2）
- **重点核对**（对照 V3 实测数据 `measurements.json`）：
  - **多人群像 P95 延迟**：从 V3 的 `37.41s`（含 1 次 180.74s Pro 超时）压降到 **≤ 15s**，且 **0 次**超 70s 挂起锁预算；
  - **承诺裁决缓存命中率**：从 V3 的 `45.89%` 提升至 **≥ 60%**；
  - **整体 Schema 一次合规率**：保持 **≥ 96%**，0 次中文名充当 UUID；
  - **总费用**：整套 30 天 + 15 轮共游 + 异步留信实测控制在极低预算内（参考 DeepSeek Flash 约 **¥1–3**）。

---

## 3. 接手 AI 的问题修复纪律与交付要求

1. **修复优先级**：先修规则/持久化/可见性漏洞 → 再修高发 Schema 错误（> 5%）→ 最后微调 Prompt（去 AI 味、防打转、调稀缺率）。
2. **禁止项**：不要为了迎合某次实测而写题材 `if/else`、不要放宽 `extra="forbid"`、不要削弱 `TravelJourney.carried_rumor` 的原文出处校验（主观转述应在目的地经由 `rumor_seed` 自然产生）。
3. **交付物**：完成后在 `docs/development/` 追加 `living-world-v4-live-acceptance.md` 与压缩证据包，包含：
   - 6 项验收表（每项 0/1/2 分及对应事件/回执依据）；
   - 按职责拆分的 Token、P50/P95 延迟、缓存命中率与实际费用表；
   - 离线重放验证器 100% 哈希通过记录 + `pytest -q` 与 `npm test` 绿灯结果。
