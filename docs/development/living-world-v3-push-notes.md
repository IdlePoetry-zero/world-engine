# Living World v3（反死板机制升级）推送说明与 Windows AI 校验指引

> 分支：`feat/living-world-v3-anti-rigidity`（基于最新 `master` `8cf6b1f` 切出）

## 1. 核心设计原则（为什么这样改）

为了向“真实活世界”更进一步，同时**坚决避免陷入“不断往引擎里堆死板机制/固定枚举”的陷阱**，本次升级坚持 **超薄语义容器 × LLM 自由涌现 × 搭便车零新增调用**：

- **零题材硬编码**：不写天气枚举、节庆日历表、谣言衰减公式、遗忘曲线或派系外交矩阵，全面兼容现代、古代、东方、奇幻、科幻等任意世界包。
- **100% 向后兼容**：所有新增字段均带 `default` 与 `exclude_if=lambda value: not value`（或 `value is None`），不改变旧快照序列化结果与历史回归哈希，不新增顶层 `WorldState` 字段。
- **零新增后台 LLM 调度**：全部搭便车复用现有的 `OpenActionAdjudicator`、`world.living_npc_beat` 与 `world.macro_evolution_beat`。

## 2. 本次具体改动清单

| 文件 | 改动摘要 |
|---|---|
| `backend/world_engine/domain/components.py` | 新增 `PendingEchoRecord`；在 `NpcInnerStateComponent` 上新增可选字段 `core_memories`（最多 6 条）、`public_reputation`（最多 3 条）、`pending_echoes`（最多 6 条）、`simulation_tier`（`core`/`supporting`/`background` 三档推演权重）、`home_location_id`（生活锚点，全部 `exclude_if`）。 |
| `backend/world_engine/domain/world_constraints.py` | 新增超薄世界铁律、分层推演与日程冲突感知模块：`WorldConstraint`（支持全局/档位/指定角色自然语言约束 + 可选 `no_death`/`no_romance`/`no_departure` 确定性硬护栏）、`recommended_beat_interval_days`、`suggest_tier_for_npc`、`plan_supporting_tier_promotions`，以及 `collect_upcoming_commitments`（默认无固定天数上限、按时间顺序汇总最早 8 条未来会面邀约、承诺截止与到期回响，超过 1 年自动附带 `in_years`，兼容按日/按年跨度世界观）。 |
| `backend/world_engine/domain/combat.py` | `combat_death_protection_enabled` 自动联动 `actor_has_hard_guard(..., "no_death")`，使自然语言铁律的死亡保护红线在战斗与 reducer 中确定性生效。 |
| `backend/world_engine/domain/macro_evolution.py` | 新增 `WorldPulseNote`（世界脉动，无枚举，最多 3 条/地）与 `RumorNote`（本地流言，最多 8 条/地）；扩展 `MacroStateComponent`（含 `public_pulse_ids` / `public_rumor_ids` 发布边界）、`MacroEvolutionRecordedEvent`（`add_pulse` / `add_rumor`）、`append_local_rumor_to_macro_component` 与 `project_public_macro_state(..., current_tick=...)`。 |
| `backend/world_engine/domain/open_actions.py` | 新增 `PendingEchoSeed`；在 `OpenOutcomePrimitives` 与 `OpenActionResolvedEvent` 上扩展 5 个可选搭便车字段：`inscribe_core_memory`、`evolved_life_pursuit`、`reputation_tag`、`rumor_seed`、`echo_seed`；扩展 `apply_inner_state_update`（保留 `simulation_tier` 与 `home_location_id`）并新增 `append_pending_echo_to_inner_state`。 |
| `backend/world_engine/rules/engine.py` | 校验 `echo_seed.target_id` 必须为发起者或同地参与者，将 5 个可选字段写入 `OpenActionResolvedEvent`；同时在 `_relationship_partnership_change` 与 `_evaluate_open_action` 中硬拦截 `no_romance` 铁律。 |
| `backend/world_engine/domain/reducers.py` | 在 `OpenActionResolvedEvent` reducer 中确定性写入核心记忆、人生追求演化、声望标签、延时回响（支持挂载到本人或同地参与者）以及本地流言（写入当前地点 `macro_state.local_rumors`）。 |
| `backend/world_engine/application/living_world_host.py` | 在月度 `invoke_macro_evolution_beat` 中搭便车支持 LLM 输出 0–1 条 `pulse_text`（世界脉动）与可选 `rumor_text`（流言），并注入 `world_constraints` 与分层新陈代谢/自然寿限指引。 |
| `backend/world_engine/application/open_action_adjudicator.py` | 在 `build_open_action_context` 中透出 `core_memories`、`public_reputation`、已到期的 `due_echoes`、`simulation_tier`、`home_location`（含 `currently_at_home` 外出锚点状态）、`world_constraints`、`active_pulses`、`local_rumors`、同场人物声望以及纯只读的 `social_tensions` 摘要；同步更新提示词（铁律最高优先级、锚点出行归家意识、一档尊重自然寿限与去官僚化语气）。 |
| `backend/world_engine/application/visibility.py` | 向 `project_public_macro_state` 传入 `current_tick=tick` 自动过滤过期脉动，并在 `inner_state` 投影中仅透出 `mood` 与非空的 `public_reputation`。 |
| `backend/world_engine/simulation/contracts.py` & `backend/world_engine/simulation/engine.py` | `living_npc_beat` 支持 `decision="travel"` + `living_npc_travel_destination_id` + `living_npc_carried_rumor`：通过真实 `MoveIntent` 执行带锚点的跨地出行，并可将 NPC 主观视角带出的 1 条流言写入目的地 `macro_state.local_rumors`。 |
| `frontend/src/components/PlaySceneCard.tsx` & `PlaySceneCard.test.mjs` | 前端感知层直接渲染当前地点的「当下脉动（`active_pulses`）」与「街头流言（`local_rumors`）」，并在玩家/同场人物信息中展示「口碑（`public_reputation`）」，同时保持远方地点与人物严格隔离。 |
| `frontend/src/components/composeOpening.ts` | 支持在世界包编排器中可选声明角色 `tier`（自动写入 `simulation_tier` 与 `home_location_id` 生活锚点）与开局 `constraints`（`world_constraints`）。 |
| `tests/domain/test_living_world_v3_containers.py` | 新增 6 组领域、规则与可见性单元测试：旧组件向后兼容、`WorldPulseNote`+`RumorNote` 重放与过期、`OpenActionResolvedEvent` 全链路、`social_tensions` 与可见性隔离、`WorldConstraint` 硬护栏 + 三档推演 + 生活锚点，以及 `connected_places` 跨地出行信封与二档自动升格调度规划。 |

## 3. Windows 端校验命令（Python 3.12/3.13 环境）

> 注：本次在 macOS（Python 3.9）上已完成所有可编译文件的 `py_compile` 静态语法检查，请在 Windows 端执行完整 pytest 回归后再合并到 `master`。

```powershell
git fetch origin
git checkout feat/living-world-v3-anti-rigidity

# 1. 先跑新增的 v3 容器与回归测试
pytest tests/domain/test_living_world_v3_containers.py tests/domain/test_macro_evolution.py tests/simulation/test_living_world_beats.py -q

# 2. 跑全量后端测试（确认历史归档哈希与 3060+ 用例 100% 通过）
pytest -q
```

## 4. 真实 LLM 实测、诊断与调优交接手册

合入 `master` 进入真实 LLM 实测阶段后，请直接按照同目录下的专项执行手册开展压测、30 天长跑体检、模型分层路由与体验打磨：

- `docs/development/living-world-v3-llm-eval-and-tuning-guide.md`

## 5. 可选后续（供 Windows 端 UI 迭代参考）

当前后端投影与 `PlaySceneCard.tsx` 已经把 `active_pulses`、`local_rumors`（当前地点）和 `public_reputation`（玩家及同场人物）接入展示；后续可按需补充快进后的“这几天见闻简报”以及 `world_constraints` 图形化编辑面板。
