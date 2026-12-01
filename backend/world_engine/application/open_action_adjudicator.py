"""LLM-mediated decision & adjudication bridge for open world actions.

This module implements the "Thin Physics x Free LLM Brain" pattern:
1. Build a compact, strictly visibility-filtered context containing:
   - World background, calendar, and regional macro atmosphere (prosperity/order/tension/clocks/world scars)
   - Actor's stable personality, non-survival life pursuit, long/short-term goals, current mood & whim,
     recent action trail (anti-repetition), skills, attributes, needs, and real inventory
   - Explicit `survival_pressure_active` flag so money/food/water stay background constraints when safe
   - Co-located visible characters with BOTH social relationship labels (friend/colleague/family/partner/
     disliked/enemy) AND multi-dimensional scores
   - Local visible items & open narrative state tags
2. Let the LLM freely decide:
   - Player freeform actions (`adjudicate_player_action`: repair appliance, cook, host party, persuade...)
   - Spotlight key NPC autonomous actions (`propose_key_npc_action`)
   - Multi-NPC shared social scenes (`propose_group_scene_action`: 1 LLM call directing 2-6 people!)
3. Validate the returned proposal into a bounded `OpenActionIntent` ready for `RuleEngine.evaluate(...)`.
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
    NpcInnerStateComponent,
    OpenStateTagsComponent,
    PersonalityComponent,
    ProgressionComponent,
    SkillsComponent,
)
from world_engine.domain.investigation import entity_visible_to_actor
from world_engine.domain.macro_evolution import project_public_macro_state
from world_engine.domain.models import AccessScope, WorldEntity, WorldState
from world_engine.domain.open_actions import RELATION_LABEL_DISPLAY
from world_engine.domain.travel_journeys import active_travel_journey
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
    "请你严格基于给定的世界背景、区域氛围、当前地点、角色真实属性/技能/库存、在场人物（含多维关系与身份标签）与可见物品状态：\n"
    "1. 若该动作违背世界观硬设定（如无魔世界施法）或客观不可能，返回 decision='impossible' 并用世界内语气说明原因；\n"
    "2. 若合理可行，返回 decision='execute'，并将动作映射到有界的 OpenActionIntent 原语组合：\n"
    "   - 仅使用上下文中真实存在的实体 UUID、资源 ID 与技能 ID，绝不虚构不存在的物品或远方人物；\n"
    "   - 为 on_success / on_partial / on_failure 分别设计合乎情理的有限后果（状态标签、需求变化、关系维度与标签跃迁、技能经验、同场目击记忆与情绪更新）。"
)

_KEY_NPC_DECISION_SYSTEM_PROMPT = (
    "你是世界引擎的关键人物自主决策导演。\n"
    "请综合以下维度，完全以该角色真实的人格与处境出发，自由决定他/她接下来最想做的一件具体而有生活感的事：\n"
    "1. 稳定底色（性格/价值观）+ 长期愿景（life_pursuit）+ 现有长期/短期目标（goals）+ 当下情绪与念头（inner_state）；\n"
    "2. 外部环境（地区繁荣/治安/张力、正在发酵的进程钟、世界伤痕、在场人物与彼此关系标签）；\n"
    "3. 重要原则：金钱、食物、饮水只是维持生活的媒介和手段。当 survival_pressure_active 为 false 时，"
    "不要让角色围绕柴米油盐或钱打转，请优先围绕他/她的自由、情感、友情、好奇心、技艺追求、爱好、八卦或社交聚会展开行动；\n"
    "4. 结合 recent_action_tags、已知回执、成长里程碑与当事人的实际需求，判断这次重复是否仍有意义；"
    "有效习惯可继续，失败或已完成的办法应重新权衡，也可以请求帮助、改变目标或暂缓。\n"
    "5. 关系是立体多样的：愉快共处可让熟人升格为好友/挚友/暧昧对象，冒犯或利益冲突也可演变为看不顺眼/竞争对手/仇敌（可通过 relation_labels 表达）。家人标签只表达当事人的看法；伴侣身份需要双方已同意，禁止替玩家决定其对别人的看法。\n"
    "若决定行动，返回 decision='execute' 并填写 OpenActionIntent（顺手更新 resulting_mood 与 resulting_whim）；若顺理成章暂缓，返回 decision='defer'。\n"
    "严格遵守：只引用上下文中真实存在的本地实体 UUID、技能 ID 与资源 ID。"
)

_GROUP_SCENE_DIRECTOR_SYSTEM_PROMPT = (
    "你是世界引擎的群体生活场景导演（Shared Social Scene Director）。\n"
    "当前有多名角色身处同一地点。请基于世界背景、区域氛围、主发起人与在场参与者的性格、关系标签、情绪与目标，"
    "判断发起人现在想做什么，在场者是否有理由回应；若互动，可以合作、拒绝或另有打算。\n"
    "同地仅代表有机会：若自己的追求或处境更适合独自行动，可返回没有参加者的个人行动，或 decision='defer'。"
    "确实想发起互动时，返回 decision='execute' 的 OpenActionIntent，"
    "把真实参与互动的同地人物填入 participant_ids，需要、关系、称呼或心境确有变化时才提出相应后果；只向实际目击者留下记忆。\n"
    "严格遵守：仅引用上下文中真实存在的同地实体 UUID 与库存资源，绝不虚构远方人物或不存在的物资。"
)


def build_open_action_context(state: WorldState, actor_id: UUID) -> dict[str, Any]:
    """Assemble a compact, strictly visibility-safe context for LLM decision/adjudication."""
    actor = state.entities.get(actor_id)
    if actor is None:
        raise ValueError(f"Unknown actor {actor_id}")
    location = state.entities.get(actor.location_id) if actor.location_id is not None else None

    inventory_balances: dict[str, str] = {}
    for account in state.resources.values():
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
            attributes_summary = AttributesComponent.model_validate(
                actor.components["attributes"],
            ).model_dump(mode="json")["values"]
        except Exception:
            pass

    needs_summary: dict[str, int] = {}
    need_pressures = []
    survival_pressure_active = False
    if actor.components.get("needs") is not None:
        try:
            needs = NeedsComponent.model_validate(actor.components["needs"])
            for key, val in ((name, getattr(needs, name)) for name in type(needs).model_fields if name != "custom"):
                if val is not None:
                    needs_summary[key] = val.value
                    if val.value <= val.critical_below:
                        need_pressures.append(key)
                    if key in {"food", "water"} and val.value <= val.critical_below + 10:
                        survival_pressure_active = True
            for key, val in needs.custom.items():
                needs_summary[f"custom.{key}"] = val.value
                if val.value <= val.critical_below:
                    need_pressures.append(f"custom.{key}")
        except Exception:
            pass

    personality_summary: dict[str, Any] = {}
    progression = None
    if actor.components.get("progression") is not None:
        trained = ProgressionComponent.model_validate(actor.components["progression"])
        progression = {"level": trained.level, "experience": trained.experience,
                       "next_threshold": trained.next_threshold, "milestones": trained.milestones[-8:]}
    if actor.components.get("personality") is not None:
        try:
            personality_summary = PersonalityComponent.model_validate(
                actor.components["personality"],
            ).model_dump(mode="json")
        except Exception:
            pass

    inner_state_summary: dict[str, Any] = {
        "mood": "平静",
        "active_whim": "",
        "life_pursuit": "",
        "recent_action_tags": [],
    }
    if actor.components.get("inner_state") is not None:
        try:
            inner = NpcInnerStateComponent.model_validate(actor.components["inner_state"])
            inner_state_summary = {
                "mood": inner.mood,
                "active_whim": inner.active_whim,
                "life_pursuit": inner.life_pursuit,
                "recent_action_tags": list(inner.recent_action_tags),
            }
        except Exception:
            pass

    active_goals = [
        {
            "id": str(g.id),
            "title": g.title,
            "priority": g.priority,
            "deadline_tick": g.deadline,
            "progress": g.progress,
        }
        for g in state.goals
        if g.owner_id == actor.id and g.status == "active"
    ][:6]

    def _tags(entity: WorldEntity) -> list[str]:
        raw = entity.components.get("open_state_tags")
        if raw is None:
            return []
        try:
            component = OpenStateTagsComponent.model_validate(raw)
            return component.visible_tags(actor.id)
        except Exception:
            return []

    macro_atmosphere: dict[str, Any] | None = None
    public_macro = None
    if (
        location is not None
        and active_travel_journey(state, actor.id) is None
        and entity_visible_to_actor(state, actor.id, location.id)
    ):
        public_macro = project_public_macro_state(location.components.get("macro_state"))
    if public_macro is not None:
        macro_atmosphere = {
            **{
                key: public_macro[key]
                for key in ("prosperity", "order", "tension", "cultural_shift")
                if key in public_macro
            },
            "active_clocks": public_macro["clocks"],
            "world_scars": [
                {"title": scar["title"], "summary": scar["summary"]}
                for scar in public_macro["world_scars"]
            ],
        }

    local_people: list[dict[str, Any]] = []
    local_items: list[dict[str, Any]] = []
    if location is not None:
        for entity in state.entities.values():
            if entity.id == actor.id or entity.status != "active" or entity.location_id != location.id:
                continue
            if not entity_visible_to_actor(state, actor.id, entity.id):
                continue
            entry: dict[str, Any] = {
                "id": str(entity.id),
                "name": entity.name or str(entity.id),
                "kind": entity.kind,
                "public_role": entity.components.get("public_role"),
                "public_description": entity.components.get("public_description"),
                "state_tags": _tags(entity),
            }
            if entity.kind in {"character", "person"}:
                rel = next(
                    (r for r in state.relations if r.from_id == actor.id and r.to_id == entity.id
                     and r.visibility.policy != "author_only"
                     and (r.visibility.policy != "subject_ids" or actor.id in r.visibility.subject_ids)),
                    None,
                )
                if rel is not None:
                    entry["relation_label"] = rel.label or "acquaintance"
                    entry["relation_label_zh"] = RELATION_LABEL_DISPLAY.get(rel.label, rel.label or "熟人")
                    entry["relation_towards_other"] = {k: str(v) for k, v in rel.dimensions.items()}
                else:
                    entry["relation_label"] = "stranger"
                    entry["relation_label_zh"] = "陌生人"
                local_people.append(entry)
            else:
                local_items.append(entry)

    def _known_to_actor(rec: Any) -> bool:
        if (
            rec.holder_id != actor.id
            or rec.received_tick > state.current_tick
            or (rec.valid_from_tick is not None and rec.valid_from_tick > state.current_tick)
            or rec.visibility.policy == "author_only"
        ):
            return False
        if rec.visibility.policy == "subject_ids" and actor.id not in rec.visibility.subject_ids:
            return False
        return True

    recent_memories = [
        {"summary": rec.summary or rec.claim[:120], "claim": rec.claim, "tick": rec.received_tick}
        for rec in state.knowledge
        if _known_to_actor(rec)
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
            "inner_state": inner_state_summary,
            "goals": active_goals,
            "survival_pressure_active": survival_pressure_active,
            "attributes": attributes_summary,
            "skills": skills_summary,
            "needs": needs_summary,
            "critical_needs": need_pressures,
            "progression": progression,
            "inventory": inventory_balances,
            "state_tags": _tags(actor),
        },
        "location": (
            {
                "id": str(location.id),
                "name": location.name or str(location.id),
                "public_description": location.components.get("public_description"),
                "state_tags": _tags(location),
                "macro_atmosphere": macro_atmosphere,
            }
            if location is not None
            else None
        ),
        "co_located_people": local_people,
        "local_items": local_items,
        "recent_memories": recent_memories,
    }


def _parse_adjudication_response(response: Any) -> OpenActionAdjudicationEnvelope:
    normalized = getattr(response, "normalized_output", None)
    if normalized is not None:
        return OpenActionAdjudicationEnvelope.model_validate(normalized)
    text = str(getattr(response, "text", "") or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    return OpenActionAdjudicationEnvelope.model_validate_json(text)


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
            role_task=RoleTask.INTENT,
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
            trace_context=trace or TraceContext(),
        )
        response = await self.models.generate(scope, request)
        return _parse_adjudication_response(response)

    async def propose_key_npc_action(
        self,
        scope: AccessScope,
        state: WorldState,
        npc_id: UUID,
        *,
        situation_prompt: str = "",
        prepared_context: dict[str, Any] | None = None,
        trace: TraceContext | None = None,
    ) -> OpenActionAdjudicationEnvelope:
        context = prepared_context if prepared_context is not None else build_open_action_context(state, npc_id)
        request = ModelRequest(
            role_task=RoleTask.NPC_DECISION,
            messages=[
                ChatMessage("system", _KEY_NPC_DECISION_SYSTEM_PROMPT),
                ChatMessage(
                    "user",
                    json.dumps(
                        {
                            "scene_context": context,
                            "situation_prompt": situation_prompt or "请结合当前处境、人生追求与角色人设自由决定接下来的行动。",
                        },
                        ensure_ascii=False,
                    ),
                ),
            ],
            output_schema=OPEN_ACTION_ADJUDICATION_SCHEMA,
            trace_context=trace or TraceContext(),
        )
        response = await self.models.generate(scope, request)
        return _parse_adjudication_response(response)

    async def propose_group_scene_action(
        self,
        scope: AccessScope,
        state: WorldState,
        host_npc_id: UUID,
        *,
        scene_theme_hint: str = "",
        prepared_context: dict[str, Any] | None = None,
        trace: TraceContext | None = None,
    ) -> OpenActionAdjudicationEnvelope:
        """Direct a multi-NPC shared social scene (party, book club, meal, collaboration) in 1 LLM call."""
        context = prepared_context if prepared_context is not None else build_open_action_context(state, host_npc_id)
        request = ModelRequest(
            role_task=RoleTask.SOCIAL_ADJUDICATION,
            messages=[
                ChatMessage("system", _GROUP_SCENE_DIRECTOR_SYSTEM_PROMPT),
                ChatMessage(
                    "user",
                    json.dumps(
                        {
                            "scene_context": context,
                            "scene_theme_hint": scene_theme_hint or "先判断发起人想做什么，再判断在场者中谁有理由参与。不得代替玩家参与。",
                        },
                        ensure_ascii=False,
                    ),
                ),
            ],
            output_schema=OPEN_ACTION_ADJUDICATION_SCHEMA,
            trace_context=trace or TraceContext(),
        )
        response = await self.models.generate(scope, request)
        return _parse_adjudication_response(response)
