"""LLM-mediated decision & adjudication bridge for open world actions.

This module implements the "Thin Physics x Free LLM Brain" pattern:
1. Build a compact, strictly visibility-filtered context containing world background,
   actor persona/attributes/skills/needs/inventory, local entities & state tags, and
   co-located characters.
2. Ask the LLM to freely decide either:
   - how to adjudicate a player's freeform input (e.g., repairing an appliance, cooking
     a meal, hosting a party, persuading a guard), OR
   - what a spotlight key NPC naturally wants to do next in their current situation.
3. Validate the returned proposal into a bounded `OpenActionIntent` ready for
   `RuleEngine.evaluate(...)` — guaranteeing zero hallucinated inventory, strict
   co-location/visibility, and 100% deterministic replay.
"""

from __future__ import annotations

import json
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from world_engine.adapters.models import (
    ChatMessage,
    ModelRequest,
    RoleTask,
    TraceContext,
)
from world_engine.domain.components import (
    AttributesComponent,
    NeedsComponent,
    OpenStateTagsComponent,
    PersonalityComponent,
    SkillsComponent,
)
from world_engine.domain.investigation import entity_visible_to_actor
from world_engine.domain.models import AccessScope, WorldEntity, WorldState
from world_engine.rules.contracts import OpenActionIntent


class OpenActionModels(Protocol):
    async def generate(self, scope: AccessScope, request: ModelRequest) -> Any: ...


class OpenActionAdjudicationEnvelope(BaseModel):
    """Structured LLM response: either a bounded open action or a grounded refusal/deferral."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    decision: Literal["execute", "impossible", "defer"]
    reason: str = Field(min_length=1, max_length=600)
    intent: OpenActionIntent | None = None


OPEN_ACTION_ADJUDICATION_SCHEMA = OpenActionAdjudicationEnvelope.model_json_schema()

_PLAYER_ADJUDICATOR_SYSTEM_PROMPT = (
    "你是世界引擎的通用动作裁定官（Thin Physics × Free LLM Brain）。\n"
    "玩家希望执行一个超出固定模板函数的自由动作（例如修理家电、做饭、举办聚会、读书会、即兴交涉或手艺制作）。\n"
    "请你严格基于给定的世界背景、当前地点、角色真实属性/技能/库存、在场人物与可见物品状态：\n"
    "1. 若该动作违背世界观硬设定（如无魔世界施法）或客观不可能，返回 decision='impossible' 并用世界内语气说明原因；\n"
    "2. 若合理可行，返回 decision='execute'，并将动作映射到有界的 OpenActionIntent 原语组合：\n"
    "   - 仅使用上下文中真实存在的实体 UUID、资源 ID 与技能 ID，绝不虚构不存在的物品或远方人物；\n"
    "   - 为 on_success / on_partial / on_failure 分别设计合乎情理的有限后果（状态标签变更、需求变化、关系微调、技能经验与同场目击记忆）。"
)

_KEY_NPC_DECISION_SYSTEM_PROMPT = (
    "你是世界引擎的关键人物自主决策导演。\n"
    "基于世界背景、该角色的性格/价值观/属性/技能/当前需求/手中真实库存，以及同地可见人物和环境标签：\n"
    "请以该角色的真实人设与处境出发，自由决定他/她接下来最想做的一件具体而有生活感的事\n"
    "（例如邀熟人喝茶或开小型聚会、修理坏掉的物件、做顿饭、一起读书切磋、打听或分享近况、或者暂缓休息）。\n"
    "若决定行动，返回 decision='execute' 并填写 OpenActionIntent；若此刻顺理成章选择暂缓，返回 decision='defer'。\n"
    "严格遵守：只引用上下文中真实存在的本地实体 UUID、技能 ID 与资源 ID。"
)


def build_open_action_context(state: WorldState, actor_id: UUID) -> dict[str, Any]:
    """Assemble a compact, strictly visibility-safe context for LLM decision/adjudication."""
    actor = state.entities.get(actor_id)
    if actor is None:
        raise ValueError(f"Unknown actor {actor_id}")
    location = state.entities.get(actor.location_id) if actor.location_id is not None else None

    inventory_balances: dict[str, str] = {}
    for account in state.resource_accounts.values():
        if account.owner_id == actor.id and account.account_type == "holder" and account.balance > 0:
            inventory_balances[account.resource_id] = str(account.balance)

    skills_summary: dict[str, str] = {}
    if actor.components.get("skills") is not None:
        try:
            skills = SkillsComponent.model_validate(actor.components["skills"])
            skills_summary = {k: str(v.level) for k, v in skills.skills.items()}
        except Exception:
            pass

    attributes_summary: dict[str, Any] = {}
    if actor.components.get("attributes") is not None:
        try:
            attributes_summary = AttributesComponent.model_validate(actor.components["attributes"]).values
        except Exception:
            pass

    needs_summary: dict[str, int] = {}
    if actor.components.get("needs") is not None:
        try:
            needs = NeedsComponent.model_validate(actor.components["needs"])
            for key in ("food", "water", "rest", "shelter", "safety", "social", "belonging"):
                val = getattr(needs, key, None)
                if val is not None:
                    needs_summary[key] = val.value
        except Exception:
            pass

    personality_summary: dict[str, Any] = {}
    if actor.components.get("personality") is not None:
        try:
            personality_summary = PersonalityComponent.model_validate(
                actor.components["personality"],
            ).model_dump(mode="json")
        except Exception:
            pass

    def _tags(entity: WorldEntity) -> list[str]:
        raw = entity.components.get("open_state_tags")
        if raw is None:
            return []
        try:
            return list(OpenStateTagsComponent.model_validate(raw).tags)
        except Exception:
            return []

    local_people: list[dict[str, Any]] = []
    local_items: list[dict[str, Any]] = []
    if location is not None:
        for entity in state.entities.values():
            if entity.id == actor.id or entity.status != "active" or entity.location_id != location.id:
                continue
            if not entity_visible_to_actor(state, actor.id, entity):
                continue
            entry = {
                "id": str(entity.id),
                "name": entity.name or str(entity.id),
                "kind": entity.kind,
                "public_role": entity.components.get("public_role"),
                "public_description": entity.components.get("public_description"),
                "state_tags": _tags(entity),
            }
            if entity.kind in {"character", "person"}:
                rel = next(
                    (r for r in state.relations if r.from_id == entity.id and r.to_id == actor.id),
                    None,
                )
                if rel is not None:
                    entry["relation_towards_actor"] = {k: str(v) for k, v in rel.dimensions.items()}
                local_people.append(entry)
            else:
                local_items.append(entry)

    recent_memories = [
        {"summary": rec.summary or rec.claim[:120], "claim": rec.claim, "tick": rec.received_tick}
        for rec in state.knowledge
        if rec.owner_id == actor.id
    ][-8:]

    return {
        "world_background": {
            "pack_id": state.metadata.get("pack_id"),
            "title": state.metadata.get("title"),
            "current_tick": state.current_tick,
            "calendar": state.calendar.model_dump(mode="json"),
        },
        "actor": {
            "id": str(actor.id),
            "name": actor.name or str(actor.id),
            "public_role": actor.components.get("public_role"),
            "personality": personality_summary,
            "attributes": attributes_summary,
            "skills": skills_summary,
            "needs": needs_summary,
            "inventory": inventory_balances,
            "state_tags": _tags(actor),
        },
        "location": (
            {
                "id": str(location.id),
                "name": location.name or str(location.id),
                "public_description": location.components.get("public_description"),
                "state_tags": _tags(location),
            }
            if location is not None
            else None
        ),
        "co_located_people": local_people,
        "local_items": local_items,
        "recent_memories": recent_memories,
    }


class OpenActionAdjudicator:
    """Bridge freeform LLM adjudication/decisions into bounded OpenActionIntent proposals."""

    def __init__(self, models: OpenActionModels) -> None:
        self.models = models

    async def adjudicate_player_action(
        self,
        scope: AccessScope,
        state: WorldState,
        actor_id: UUID,
        player_input: str,
        *,
        trace: TraceContext | None = None,
    ) -> OpenActionAdjudicationEnvelope:
        context = build_open_action_context(state, actor_id)
        request = ModelRequest(
            role=RoleTask.INTENT,
            messages=[
                ChatMessage("system", _PLAYER_ADJUDICATOR_SYSTEM_PROMPT),
                ChatMessage(
                    "user",
                    json.dumps(
                        {"scene_context": context, "player_request": player_input},
                        ensure_ascii=False,
                    ),
                ),
            ],
            output_schema=OPEN_ACTION_ADJUDICATION_SCHEMA,
            trace=trace,
        )
        response = await self.models.generate(scope, request)
        return OpenActionAdjudicationEnvelope.model_validate_json(response.text)

    async def propose_key_npc_action(
        self,
        scope: AccessScope,
        state: WorldState,
        npc_id: UUID,
        *,
        situation_prompt: str = "",
        trace: TraceContext | None = None,
    ) -> OpenActionAdjudicationEnvelope:
        context = build_open_action_context(state, npc_id)
        request = ModelRequest(
            role=RoleTask.NPC_DECISION,
            messages=[
                ChatMessage("system", _KEY_NPC_DECISION_SYSTEM_PROMPT),
                ChatMessage(
                    "user",
                    json.dumps(
                        {
                            "scene_context": context,
                            "situation_prompt": situation_prompt or "请结合当前处境与角色人设自由决定接下来的行动。",
                        },
                        ensure_ascii=False,
                    ),
                ),
            ],
            output_schema=OPEN_ACTION_ADJUDICATION_SCHEMA,
            trace=trace,
        )
        response = await self.models.generate(scope, request)
        return OpenActionAdjudicationEnvelope.model_validate_json(response.text)
