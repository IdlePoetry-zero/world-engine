"""Authorized async worker hosts for spotlight key-NPC beats and macro evolution beats.

Both hosts mirror `ambient_event_host.py`:
- Read the exact leased checkpoint from `repository` off the event loop (`asyncio.to_thread`).
- Verify `state_version`, `current_tick`, owner identity, and schedule identity before calling LLM.
- Return a state-hash-pinned `DecisionResponse` so `SimulationEngine` can deterministically
  validate and commit the resulting events under the active branch lease.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from world_engine.adapters.models import ChatMessage, ModelRequest, RoleTask, TimeoutPolicy, TraceContext
from world_engine.application.open_action_adjudicator import (
    OpenActionAdjudicator,
    build_open_action_context,
)
from world_engine.application.npc_continuation_context import build_npc_continuation_context
from world_engine.application.worker_lease import safe_failure_trace, verified_worker_reader
from world_engine.domain.macro_evolution import (
    MACRO_EVOLUTION_BEAT_HANDLER,
    MacroClockCategory,
    ORGANIZATION_KINDS,
    MacroEvolutionRecordedEvent,
    MacroProgressClock,
    MacroStateComponent,
    OrgStanceNote,
    project_public_macro_state,
    RumorNote,
    WorldPulseNote,
)
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER, LIVING_NPC_BEAT_VERSION
from world_engine.domain.reducers import state_hash
from world_engine.simulation.windows.shared import _PHASE_ORDER
from world_engine.domain.world_constraints import read_world_constraints
from world_engine.simulation.contracts import DecisionResponse
from world_engine.simulation.engine import StaleDecisionResponse


class _MacroProposalEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    decision: Literal["record", "defer"]
    reason: str = Field(min_length=1, max_length=320)
    prosperity_delta: StrictInt = Field(default=0, ge=-25, le=25)
    order_delta: StrictInt = Field(default=0, ge=-25, le=25)
    tension_delta: StrictInt = Field(default=0, ge=-25, le=25)
    cultural_shift_delta: StrictInt = Field(default=0, ge=-25, le=25)
    new_clock_title: str | None = Field(default=None, min_length=1, max_length=120)
    new_clock_category: MacroClockCategory | None = None
    new_clock_segments: StrictInt = Field(default=6, ge=4, le=12)
    new_clock_consequence: str | None = Field(default=None, min_length=1, max_length=320)
    clock_tick_id: UUID | None = None
    clock_tick_delta: StrictInt = Field(default=0, ge=-3, le=3)
    pulse_text: str | None = Field(default=None, min_length=1, max_length=240)
    pulse_mood_hint: str = Field(default="", max_length=64)
    pulse_duration_days: StrictInt = Field(default=14, ge=3, le=3_650)
    rumor_text: str | None = Field(default=None, min_length=1, max_length=240)
    org_stance_organization_id: UUID | None = None
    org_stance_name: str | None = Field(default=None, min_length=1, max_length=120)
    org_stance_summary: str | None = Field(default=None, min_length=1, max_length=240)
    org_stance_clock_id: UUID | None = None


_MACRO_PROPOSAL_SCHEMA = _MacroProposalEnvelope.model_json_schema()

_MACRO_DIRECTOR_SYSTEM_PROMPT = (
    "你是世界引擎的宏观演化导演（Macro Evolution Director）。\n"
    "请结合该地区当前的宏观四维状态（繁荣/治安/张力/思潮）、活跃进程钟、历史世界伤痕、已有世界脉动（active_pulses）、"
    "本地流言（local_rumors）、居民和组织情况，评估过去一个周期内真实发生的缓慢结构变化与当下生活气息：\n"
    "1. 进程钟（Progress Clock）是双向动态的：若有人持续维护或条件好转，可用负数 clock_tick_delta（如 -1）回退进度；"
    "若放任不管或矛盾累积，可用正数（如 +1）推进进度；填满格数将触发不可逆的世界伤痕。\n"
    "2. 若当前没有活跃进程钟但地区存在潜在矛盾或新机遇，可提议 1 个新的进程钟（填写 new_clock_title/category/consequence）。\n"
    "3. 世界的呼吸感（pulse_text，可选）与组织集体动向（org_stance_organization_id / org_stance_summary，可选）："
    "可顺手写 1 条贴合本世界观的当下氛围脉动（pulse_text）或民间传闻（rumor_text）；"
    "若某个活跃进程钟推进到关键节点，或本地组织/社区/行业/宗门自然做出公开集体反应（如贴出告示、调班、限流、募捐、征集线索），"
    "仅在 local_organizations 中确有该组织时复制 org_stance_organization_id 与 org_stance_summary。说明其根据何种事实作了什么公开决定；不替机构宣称执行了未结算的交易或调班。若是对某一进程的回应，org_stance_clock_id 原样复制该进程 ID。\n"
    "4. 分层新陈代谢与世界铁律：若上下文提供 world_constraints，它们是最高优先级红线，严禁违反。"
    "一档关键人物默认不因偶然杂事退场，但仍尊重本世界观的自然寿限与大势（除非铁律显式禁止）；三档背景居民与街坊生态则可更自然地来去更替。\n"
    "5. 若这段时间一切平稳且无需更新氛围脉动，返回 decision='defer'。\n"
    "岗位公告只证明在招聘；过期见闻只能作为历史。区域只列出部分居民，不能据此推断无人活动。不得虚构不存在的 clock_tick_id。"
)


async def invoke_living_npc_beat(operations, repository, scope, lease, job, decision) -> DecisionResponse:
    is_prefetch = getattr(decision, "is_living_npc_prefetch", False) is True
    view, controlled = await asyncio.gather(
        asyncio.to_thread(verified_worker_reader(repository), scope, lease.world_id, lease.branch_id),
        asyncio.to_thread(repository.world_actor_control_ids, scope, lease.world_id),
    )
    schedule = next((row for row in view.state.scheduled_events if row.id == decision.causal_subject_id), None)
    if (
        view.world.owner_id != scope.user_id
        or job.job_id != lease.job_id
        or decision.kind != LIVING_NPC_BEAT_HANDLER
        or view.branch.state_version != decision.state_version
        or (
            view.state.current_tick != decision.at_tick
            and not is_prefetch
        )
    ):
        raise StaleDecisionResponse("The living NPC beat no longer matches its authorized checkpoint.")
    if (
        schedule is None or schedule.status != "queued"
        or schedule.handler_id != LIVING_NPC_BEAT_HANDLER
        or schedule.due_tick != decision.at_tick
    ):
        raise StaleDecisionResponse("The living NPC beat has no current schedule.")

    decision_state = view.state
    if is_prefetch:
        saved_plan = job.payload.get("plan", {})
        horizon = job.payload.get("living_npc_prefetch_horizon_tick")
        if (
            view.state.current_tick > decision.at_tick
            or type(horizon) is not int
            or decision.at_tick > horizon
            or not isinstance(saved_plan, dict)
            or saved_plan.get("stop_conditions")
            or not _living_npc_prefetch_boundary_is_safe(
                view.state, schedule, controlled, decision.at_tick,
            )
        ):
            return DecisionResponse(
                request_id=decision.request_id,
                state_version=decision.state_version,
                at_tick=decision.at_tick,
                source="policy",
                option_id="living_npc",
                explanation="Future living NPC prefetch was no longer eligible.",
                living_npc_decision="defer",
                living_npc_state_hash=view.state_hash,
            )
        if decision.at_tick > view.state.current_tick:
            decision_state = view.state.model_copy(update={"current_tick": decision.at_tick})
    elif view.state.current_tick != decision.at_tick:
        raise StaleDecisionResponse("The living NPC beat no longer matches its authorized checkpoint.")

    actor_id = UUID(str(schedule.payload["actor_id"]))
    actor = decision_state.entities.get(actor_id)
    if (
        actor is None
        or actor.status != "active"
        or actor_id == decision_state.player_id
        or actor_id in controlled
    ):
        return DecisionResponse(
            request_id=decision.request_id,
            state_version=decision.state_version,
            at_tick=decision.at_tick,
            source="policy",
            option_id="living_npc",
            explanation="Actor unavailable or user-controlled.",
            living_npc_decision="defer",
            living_npc_state_hash=state_hash(decision_state),
        )

    context = build_open_action_context(decision_state, actor_id)
    allow_group = bool(schedule.payload.get("allow_group_scene", True))
    controlled_ids = {str(value) for value in (*controlled, decision_state.player_id)}
    use_group_scene = allow_group and any(person["id"] not in controlled_ids for person in context["co_located_people"])
    context_hash = _living_npc_context_hash(
        decision_state, actor_id, context, use_group_scene, schedule=schedule,
    )
    adjudicator = OpenActionAdjudicator(operations)
    if is_prefetch:
        await asyncio.to_thread(repository.mark_living_npc_prefetch_attempt, lease)
    try:
        trace = TraceContext(
            request_id=str(decision.request_id),
            world_id=str(lease.world_id),
            branch_id=str(lease.branch_id),
            job_id=str(lease.job_id),
        )
        if use_group_scene:
            envelope = await adjudicator.propose_group_scene_action(
                scope, decision_state, actor_id, trace=trace, prepared_context=context,
            )
        else:
            envelope = await adjudicator.propose_key_npc_action(
                scope, decision_state, actor_id, trace=trace, prepared_context=context,
            )
    except Exception as error:
        logging.getLogger(__name__).warning(
            "Deferred world decision kind=%s request=%s job=%s type=%s frames=%s",
            decision.kind, decision.request_id, lease.job_id, type(error).__name__, safe_failure_trace(error),
        )
        if is_prefetch:
            raise
        return DecisionResponse(
            request_id=decision.request_id,
            state_version=decision.state_version,
            at_tick=decision.at_tick,
            source="policy",
            option_id="living_npc",
            explanation="Model unavailable for living NPC beat; deferred safely.",
            living_npc_decision="defer",
            living_npc_state_hash=state_hash(decision_state),
            living_npc_context_hash=context_hash,
        )

    if envelope.decision == "travel":
        connected = (context.get("location") or {}).get("connected_places") or []
        valid_dest_ids = {str(place["id"]) for place in connected}
        if envelope.travel_destination_id is None or str(envelope.travel_destination_id) not in valid_dest_ids:
            return DecisionResponse(
                request_id=decision.request_id,
                state_version=decision.state_version,
                at_tick=decision.at_tick,
                source="policy",
                option_id="living_npc",
                explanation="Travel destination not directly reachable; deferred safely.",
                living_npc_decision="defer",
                living_npc_state_hash=state_hash(decision_state),
                living_npc_context_hash=context_hash,
            )
        source_rows = ((context.get("location") or {}).get("macro_atmosphere") or {}).get(
            "carried_rumor_sources", [],
        )
        source = next((row for row in source_rows
                       if str(row.get("source_id")) == str(envelope.carried_rumor_source_id)
                       and row.get("text") == envelope.carried_rumor), None)
        return DecisionResponse(
            request_id=decision.request_id,
            state_version=decision.state_version,
            at_tick=decision.at_tick,
            source="model",
            option_id="living_npc",
            explanation=envelope.reason,
            living_npc_decision="travel",
            living_npc_travel_destination_id=envelope.travel_destination_id,
            living_npc_carried_rumor=source["text"] if source is not None else None,
            living_npc_carried_rumor_source_id=(
                envelope.carried_rumor_source_id if source is not None else None
            ),
            living_npc_state_hash=state_hash(decision_state),
            living_npc_context_hash=context_hash,
        )

    if envelope.intent and any(str(value) in controlled_ids for value in envelope.intent.participant_ids):
        return DecisionResponse(
            request_id=decision.request_id, state_version=decision.state_version, at_tick=decision.at_tick,
            source="policy", option_id="living_npc", explanation="A player-controlled participant must choose to join.",
            living_npc_decision="defer", living_npc_state_hash=state_hash(decision_state),
            living_npc_context_hash=context_hash,
        )
    return DecisionResponse(
        request_id=decision.request_id,
        state_version=decision.state_version,
        at_tick=decision.at_tick,
        source="model",
        option_id="living_npc",
        explanation=envelope.reason,
        living_npc_decision=envelope.decision if envelope.decision in {"execute", "defer", "impossible"} else "defer",
        living_npc_intent=(
            envelope.intent.model_dump(mode="json")
            if envelope.decision == "execute" and envelope.intent is not None
            else None
        ),
        living_npc_state_hash=state_hash(decision_state),
        living_npc_context_hash=context_hash,
    )


def living_npc_prefetch_is_compatible(state, schedule, controlled_ids, response) -> bool:
    """Check whether a same-snapshot result still sees identical decision inputs."""

    if (
        response.living_npc_context_hash is None
        or schedule.status != "queued"
        or schedule.handler_id != LIVING_NPC_BEAT_HANDLER
        or schedule.due_tick != state.current_tick
    ):
        return False
    try:
        actor_id = UUID(str(schedule.payload["actor_id"]))
    except (KeyError, TypeError, ValueError):
        return False
    actor = state.entities.get(actor_id)
    if (
        actor is None
        or actor.status != "active"
        or actor.id == state.player_id
        or actor.id in controlled_ids
        or actor.location_id is None
    ):
        return False
    place = state.entities.get(actor.location_id)
    if place is None or place.kind not in {"place", "location"} or place.status != "active":
        return False
    raw_life = actor.components.get("life")
    if isinstance(raw_life, dict) and raw_life.get("lifespan_ticks") is not None:
        try:
            expires_tick = int(raw_life["birth_tick"]) + int(raw_life["lifespan_ticks"])
        except (KeyError, TypeError, ValueError):
            return False
        if expires_tick < state.current_tick:
            return False
    context = build_open_action_context(state, actor_id)
    allow_group = bool(schedule.payload.get("allow_group_scene", True))
    controlled = {str(value) for value in (*controlled_ids, state.player_id)}
    use_group_scene = allow_group and any(person["id"] not in controlled for person in context["co_located_people"])
    return response.living_npc_context_hash == _living_npc_context_hash(
        state, actor_id, context, use_group_scene, schedule=schedule,
    )


def _living_npc_prefetch_boundary_is_safe(state, candidate, controlled_ids, at_tick: int) -> bool:
    """Verify no queued non-beat boundary or controlled actor precedes a forecast."""

    queued = sorted(
        (
            row for row in state.scheduled_events
            if row.status == "queued" and state.current_tick <= row.due_tick <= at_tick
        ),
        key=lambda row: (row.due_tick, _PHASE_ORDER[row.phase], row.priority, str(row.id)),
    )
    candidate_index = next((index for index, row in enumerate(queued) if row.id == candidate.id), None)
    if candidate_index is None:
        return False
    actors: set[UUID] = set()
    places: set[UUID] = set()
    for row in queued[:candidate_index + 1]:
        if (
            row.handler_id != LIVING_NPC_BEAT_HANDLER
            or row.handler_version != LIVING_NPC_BEAT_VERSION
            or row.phase != "decision"
            or row.dependencies
        ):
            return False
        try:
            actor_id = UUID(str(row.payload["actor_id"]))
        except (KeyError, TypeError, ValueError):
            return False
        actor = state.entities.get(actor_id)
        if (
            actor is None or actor.kind not in {"character", "person"}
            or actor.status != "active" or actor.id == state.player_id
            or actor.id in controlled_ids or actor.location_id is None
        ):
            return False
        place = state.entities.get(actor.location_id)
        if (
            place is None or place.kind not in {"place", "location"}
            or place.status != "active" or actor.id in actors or place.id in places
        ):
            return False
        raw_life = actor.components.get("life")
        if isinstance(raw_life, dict) and raw_life.get("lifespan_ticks") is not None:
            try:
                expires_tick = int(raw_life["birth_tick"]) + int(raw_life["lifespan_ticks"])
            except (KeyError, TypeError, ValueError):
                return False
            if expires_tick < at_tick:
                return False
        actors.add(actor.id)
        places.add(place.id)
    return True


def _living_npc_context_hash(
    state, actor_id: UUID, context: dict[str, Any], use_group_scene: bool, *, schedule=None,
) -> str:
    payload = {
        "decision_mode": "group_scene" if use_group_scene else "key_npc",
        "scene_context": context,
        "continuation_context": build_npc_continuation_context(state, actor_id),
        "schedule_checkpoint": schedule.model_dump(mode="json") if schedule is not None else None,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def invoke_macro_evolution_beat(operations, repository, scope, lease, job, decision) -> DecisionResponse:
    view = await asyncio.to_thread(verified_worker_reader(repository), scope, lease.world_id, lease.branch_id)
    if (
        view.world.owner_id != scope.user_id
        or job.job_id != lease.job_id
        or decision.kind != MACRO_EVOLUTION_BEAT_HANDLER
        or (view.branch.state_version, view.state.current_tick) != (decision.state_version, decision.at_tick)
    ):
        raise StaleDecisionResponse("The macro evolution beat no longer matches its authorized checkpoint.")
    schedule = next((row for row in view.state.scheduled_events if row.id == decision.causal_subject_id), None)
    if schedule is None or schedule.handler_id != MACRO_EVOLUTION_BEAT_HANDLER or schedule.due_tick != decision.at_tick:
        raise StaleDecisionResponse("The macro evolution beat has no current schedule.")
    region_id = UUID(str(schedule.payload["region_id"]))
    region = view.state.entities.get(region_id)
    if region is None or region.status != "active":
        return DecisionResponse(
            request_id=decision.request_id,
            state_version=decision.state_version,
            at_tick=decision.at_tick,
            source="policy",
            option_id="macro_evolution",
            explanation="Region inactive; deferred.",
            macro_evolution_decision="defer",
            macro_evolution_state_hash=view.state_hash,
        )

    raw_macro = region.components.get("macro_state")
    macro = MacroStateComponent.model_validate(raw_macro) if raw_macro is not None else MacroStateComponent()
    visible_locals = [e for e in view.state.entities.values() if e.status == "active" and e.location_id == region.id and not e.components.get("hidden")]
    local_residents = [
        {"name": e.name or str(e.id), "role": e.components.get("public_role")}
        for e in visible_locals if e.kind in {"character", "person"}
    ]
    if len(local_residents) > 12:
        offset = schedule.completed_runs * 12 % len(local_residents)
        local_residents = (local_residents[offset:] + local_residents[:offset])[:12]
    current_tick = view.state.current_tick
    observations = [
        {"id": str(row.event_id), "title": row.proposal.title, "start_tick": row.start_tick, "end_tick": row.end_tick}
        for row in view.state.ambient_events if row.proposal.kind == "local_observation"
        and row.proposal.place_id == region.id and row.start_tick <= current_tick
    ][-8:]
    organizations = [e for e in visible_locals if e.kind in ORGANIZATION_KINDS]
    public_employers = {e.id for e in organizations}
    prompt_payload: dict[str, Any] = {
        "world": {
            "pack_id": view.state.metadata.get("pack_id"),
            "title": view.state.metadata.get("title"),
            "current_tick": view.state.current_tick,
        },
        "region": {
            "id": str(region.id),
            "name": region.name or str(region.id),
            "description": region.components.get("public_description"),
            "macro_state": macro.model_dump(
                mode="json",
                exclude={
                    "public_indicators",
                    "public_clock_ids",
                    "public_scar_ids",
                    "public_pulse_ids",
                    "public_rumor_ids",
                    "public_org_stance_ids",
                    "org_stances",
                },
            ),
            "current_public_stances": (project_public_macro_state(raw_macro, current_tick=current_tick) or {}).get("org_stances", []),
            "sample_residents": local_residents,
            "local_organizations": [{"id": str(e.id), "name": e.name, "public_role": e.components.get("public_role")} for e in organizations[:12]],
            "recent_local_observations": observations,
            "open_local_jobs": [row.title for row in view.state.work_postings if row.location_id == region.id
                                and row.employer_id in public_employers and row.status == "open"
                                and row.valid_from_tick <= current_tick
                                and (row.valid_until_tick is None or current_tick < row.valid_until_tick)][:12],
        },
    }
    world_constraints = [
        rule.text for rule in read_world_constraints(view.state)
        if rule.scope == "global" or rule.scope == "entity" and rule.target_entity_id == region.id
    ]
    if world_constraints:
        prompt_payload["world_constraints"] = world_constraints
    try:
        request = ModelRequest(
            role_task=RoleTask.SOCIAL_ADJUDICATION,
            messages=[
                ChatMessage("system", _MACRO_DIRECTOR_SYSTEM_PROMPT),
                ChatMessage("user", json.dumps(prompt_payload, ensure_ascii=False)),
            ],
            output_schema=_MACRO_PROPOSAL_SCHEMA,
            validate_structure=_MacroProposalEnvelope.model_validate,
            timeout_policy=TimeoutPolicy(
                connect_seconds=10.0,
                read_seconds=60.0,
                write_seconds=20.0,
                pool_seconds=10.0,
                deadline_seconds=75.0,
            ),
            trace_context=TraceContext(
                request_id=str(decision.request_id),
                world_id=str(lease.world_id),
                branch_id=str(lease.branch_id),
                job_id=str(lease.job_id),
            ),
        )
        raw_res = await operations.generate(scope, request)
        normalized = getattr(raw_res, "normalized_output", None)
        if normalized is not None:
            proposal = _MacroProposalEnvelope.model_validate(normalized)
        else:
            raw_text = str(getattr(raw_res, "text", "") or "").strip()
            if raw_text.startswith("```"):
                lines = raw_text.splitlines()
                if len(lines) >= 3 and lines[-1].strip() == "```":
                    raw_text = "\n".join(lines[1:-1]).strip()
            proposal = _MacroProposalEnvelope.model_validate_json(raw_text)
    except Exception as error:
        logging.getLogger(__name__).warning(
            "Deferred world decision kind=%s request=%s job=%s type=%s frames=%s",
            decision.kind, decision.request_id, lease.job_id, type(error).__name__, safe_failure_trace(error),
        )
        return DecisionResponse(
            request_id=decision.request_id,
            state_version=decision.state_version,
            at_tick=decision.at_tick,
            source="policy",
            option_id="macro_evolution",
            explanation="Model unavailable for macro evolution beat; deferred safely.",
            macro_evolution_decision="defer",
            macro_evolution_state_hash=view.state_hash,
        )

    if proposal.decision != "record":
        return DecisionResponse(
            request_id=decision.request_id,
            state_version=decision.state_version,
            at_tick=decision.at_tick,
            source="model",
            option_id="macro_evolution",
            explanation=proposal.reason,
            macro_evolution_decision="defer",
            macro_evolution_state_hash=view.state_hash,
        )

    upsert_clock = None
    if proposal.new_clock_title and proposal.new_clock_category and proposal.new_clock_consequence:
        upsert_clock = MacroProgressClock(
            clock_id=uuid5(schedule.id, f"clock:{schedule.completed_runs}:{proposal.new_clock_title}"),
            title=proposal.new_clock_title,
            category=proposal.new_clock_category,
            progress=1,
            segments=proposal.new_clock_segments,
            consequence_summary=proposal.new_clock_consequence,
        )
    valid_clock_ids = {c.clock_id for c in macro.clocks if c.status == "active"}
    tick_id = proposal.clock_tick_id if proposal.clock_tick_id in valid_clock_ids else None
    tick_delta = proposal.clock_tick_delta if tick_id is not None else 0

    add_pulse = None
    if proposal.pulse_text:
        add_pulse = WorldPulseNote(
            pulse_id=uuid5(schedule.id, f"pulse:{schedule.completed_runs}:{proposal.pulse_text}"),
            text=proposal.pulse_text,
            mood_hint=proposal.pulse_mood_hint,
            expires_tick=view.state.current_tick + proposal.pulse_duration_days * view.state.calendar.day_seconds,
        )
    add_rumor = None
    if proposal.rumor_text:
        add_rumor = RumorNote(
            rumor_id=uuid5(schedule.id, f"rumor:{schedule.completed_runs}:{proposal.rumor_text}"),
            text=proposal.rumor_text,
            updated_tick=view.state.current_tick,
        )
    add_org_stance = None
    organization = next((e for e in organizations[:12] if e.id == proposal.org_stance_organization_id), None)
    if organization is not None and proposal.org_stance_summary:
        related_clock_id = (
            proposal.org_stance_clock_id
            if proposal.org_stance_clock_id in valid_clock_ids
            else None
        )
        add_org_stance = OrgStanceNote(
            stance_id=uuid5(
                schedule.id,
                f"org_stance:{schedule.completed_runs}:{organization.id}",
            ),
            organization_id=organization.id,
            org_name=organization.name or str(organization.id),
            summary=proposal.org_stance_summary,
            related_clock_id=related_clock_id,
            updated_tick=view.state.current_tick,
        )

    try:
        event = MacroEvolutionRecordedEvent(
            event_id=uuid5(schedule.id, f"macro:{lease.branch_id}:{schedule.completed_runs}"),
            region_id=region.id,
            recorded_tick=view.state.current_tick,
            prosperity_delta=proposal.prosperity_delta,
            order_delta=proposal.order_delta,
            tension_delta=proposal.tension_delta,
            cultural_shift_delta=proposal.cultural_shift_delta,
            upsert_clock=upsert_clock,
            clock_tick_id=tick_id,
            clock_tick_delta=tick_delta,
            add_pulse=add_pulse,
            add_rumor=add_rumor,
            add_org_stance=add_org_stance,
            reason=proposal.reason,
        )
    except Exception as error:
        logging.getLogger(__name__).warning(
            "Deferred world decision kind=%s request=%s job=%s type=%s frames=%s",
            decision.kind, decision.request_id, lease.job_id, type(error).__name__, safe_failure_trace(error),
        )
        return DecisionResponse(
            request_id=decision.request_id,
            state_version=decision.state_version,
            at_tick=decision.at_tick,
            source="policy",
            option_id="macro_evolution",
            explanation="Macro proposal had no valid state delta; deferred.",
            macro_evolution_decision="defer",
            macro_evolution_state_hash=view.state_hash,
        )

    return DecisionResponse(
        request_id=decision.request_id,
        state_version=decision.state_version,
        at_tick=decision.at_tick,
        source="model",
        option_id="macro_evolution",
        explanation=proposal.reason,
        macro_evolution_decision="record",
        macro_evolution_event=event,
        macro_evolution_state_hash=view.state_hash,
    )
