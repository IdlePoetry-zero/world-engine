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
| `backend/world_engine/domain/components.py` | 新增 `PendingEchoRecord`；在 `NpcInnerStateComponent` 上新增可选字段 `core_memories`（最多 6 条，永不被 `recent_memories` 挤出）、`public_reputation`（最多 3 条公开口碑标签）、`pending_echoes`（最多 6 条延时回响，全部 `exclude_if`）。 |
| `backend/world_engine/domain/macro_evolution.py` | 新增 `WorldPulseNote`（世界脉动，无枚举，最多 3 条/地）与 `RumorNote`（本地流言，最多 8 条/地）；扩展 `MacroStateComponent`（含 `public_pulse_ids` / `public_rumor_ids` 发布边界）、`MacroEvolutionRecordedEvent`（`add_pulse` / `add_rumor`）、`append_local_rumor_to_macro_component` 与 `project_public_macro_state(..., current_tick=...)`。 |
| `backend/world_engine/domain/open_actions.py` | 新增 `PendingEchoSeed`；在 `OpenOutcomePrimitives` 与 `OpenActionResolvedEvent` 上扩展 5 个可选搭便车字段：`inscribe_core_memory`、`evolved_life_pursuit`、`reputation_tag`、`rumor_seed`、`echo_seed`；扩展 `apply_inner_state_update` 并新增 `append_pending_echo_to_inner_state`。 |
| `backend/world_engine/rules/engine.py` | 校验 `echo_seed.target_id` 必须为发起者或同地参与者，并将 5 个可选字段写入 `OpenActionResolvedEvent`。 |
| `backend/world_engine/domain/reducers.py` | 在 `OpenActionResolvedEvent` reducer 中确定性写入核心记忆、人生追求演化、声望标签、延时回响（支持挂载到本人或同地参与者）以及本地流言（写入当前地点 `macro_state.local_rumors`）。 |
| `backend/world_engine/application/living_world_host.py` | 在月度 `invoke_macro_evolution_beat` 中搭便车支持 LLM 输出 0–1 条 `pulse_text`（世界脉动）与可选 `rumor_text`（流言），不再局限于四维数值与进程钟。 |
| `backend/world_engine/application/open_action_adjudicator.py` | 在 `build_open_action_context` 中透出 `core_memories`、`public_reputation`、已到期的 `due_echoes`、`active_pulses`、`local_rumors`、同场人物声望，以及纯只读的 `social_tensions` 摘要（严格遵循可见性，绝不泄露异地角色的具体位置或隐藏角色）；同时去除了 NPC/群像提示词中的官僚播报腔，补充搭便车字段引导。 |
| `backend/world_engine/application/visibility.py` | 向 `project_public_macro_state` 传入 `current_tick=tick` 自动过滤过期脉动，并在 `inner_state` 投影中仅透出 `mood` 与非空的 `public_reputation`。 |
| `tests/domain/test_living_world_v3_containers.py` | 新增 4 组领域与可见性单元测试：旧组件向后兼容、`WorldPulseNote`+`RumorNote` 重放与过期、`OpenActionResolvedEvent` 全链路（核心记忆/追求/声望/流言/延时回响）、`social_tensions` 与可见性隔离。 |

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

## 4. 可选后续（供 Windows 端 UI 迭代参考）

当前后端投影已经把 `active_pulses`、`local_rumors`（位于当前地点的 `components.macro_state`）和 `public_reputation`（位于同场人物的 `components.inner_state`）安全透出给前端，前端无需改协议即可按需在地点氛围条或人物卡片中展示。
