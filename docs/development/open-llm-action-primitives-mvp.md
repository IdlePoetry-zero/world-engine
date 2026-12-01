# 通用开放行动原语与 LLM 自由裁定器（MVP）

## 设计初衷：跳出“重机制死板陷阱”

本分支实现了 **「极薄的确定性物理机制 × 充分放权的 LLM 决策大脑」** 最小可用架构（MVP），用于在不破坏 `world-engine` 既有核心护城河（资源守恒、严格知情权、确定性创世重放哈希）的前提下，支持玩家和关键 NPC 执行超出固定特化函数的任意生活与创意行动（例如：修理家电、做饭、举办茶话会/读书会、即兴交涉、手艺制作等）。

## 分层架构

1. **LLM 自由决策与裁定层**：`backend/world_engine/application/open_action_adjudicator.py`
   - `build_open_action_context(state, actor_id)`：仅向模型提供该角色合法可见的上下文（世界背景、角色人设/属性/技能/需求/真实库存、同地可见人物及关系、本地物品与 `open_state_tags`、近期记忆）。
   - `OpenActionAdjudicator.adjudicate_player_action(...)`：裁定玩家自然语言自由行动。
   - `OpenActionAdjudicator.propose_key_npc_action(...)`：让聚光灯下的关键 NPC 基于背景与人设自主提出具体而多样的行动。
2. **薄确定性物理与守恒护栏**：`backend/world_engine/domain/open_actions.py` + `rules/engine.py::_open_action`
   - 严格校验：同地可达与可见性、真实库存扣减（零负库存）、有界数值范围（时间 1 分钟–8 小时、需求 `[-30, +40]`、关系 `[-15, +15]`、技能经验 `[1, 30]`、状态标签数 `≤ 32`）。
   - 确定性掷骰：`open_action_roll_digest` 基于 `(world_id, branch_id, command_id, ruleset_version)` 稳定派生，映射到 `succeeded` / `partial` / `failed` 三档结果。
3. **100% 复用标准事件溯源底座**：
   - `OpenActionResolvedEvent`（`core.open_action_resolved.v1`）更新实体上的 `open_state_tags` 组件（`OpenStateTagsComponent`，`replaceable=False` 防止任意 JSON Patch）；
   - 同时复用现有标准领域事件：`ResourceConsumedEvent`、`ComponentReplacedEvent`（库存/需求/技能）、`RelationDimensionChangedEvent`、`KnowledgeAcquiredEvent`、`TimeAdvancedEvent`。

## 验证命令（Windows Python 3.12+ 环境）

```powershell
.runtime\venv313\Scripts\python.exe -m pytest tests\rules\test_open_actions.py -v
```
