"""Persisted, deterministic NPC simulation-tier promotions."""

from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .components import NpcInnerStateComponent, ScheduledEventRecord
from .errors import InvalidEvent
from .json_types import JsonObject

NPC_SIMULATION_TIER_PROMOTED_EVENT_TYPE = "core.npc_simulation_tier_promoted.v1"
_AUTHOR_ONLY: JsonObject = {"policy": "author_only"}
_MAX_REVISION = 2**63 - 1


def npc_simulation_tier_promotion_event_id(
    command_id: UUID,
    ruleset_version: str,
    actor_id: UUID,
) -> UUID:
    if not isinstance(command_id, UUID) or not isinstance(actor_id, UUID):
        raise ValueError("NPC simulation tier promotion IDs require command and actor UUIDs")
    if not isinstance(ruleset_version, str) or not ruleset_version.strip():
        raise ValueError("NPC simulation tier promotion IDs require a ruleset version")
    return uuid5(command_id, f"{ruleset_version}:npc.simulation_tier.promoted:{actor_id}")


class NpcSimulationTierPromotedEvent(BaseModel):
    """Promote one eligible background NPC to supporting and set its beat cadence."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True, validate_assignment=True)

    type: Literal["core.npc_simulation_tier_promoted.v1"] = NPC_SIMULATION_TIER_PROMOTED_EVENT_TYPE
    event_id: UUID
    world_id: UUID
    branch_id: UUID
    command_id: UUID
    ruleset_version: str = Field(min_length=1, max_length=100)
    actor_id: UUID
    effective_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)
    expected_inner_state_revision: StrictInt | None = Field(default=None, ge=1, le=_MAX_REVISION)
    max_supporting: StrictInt = Field(default=6, ge=0, le=100_000)
    schedule: ScheduledEventRecord
    visibility: JsonObject = Field(default_factory=lambda: dict(_AUTHOR_ONLY))

    @model_validator(mode="after")
    def event_is_bound_and_author_only(self) -> NpcSimulationTierPromotedEvent:
        if self.event_id != npc_simulation_tier_promotion_event_id(
            self.command_id, self.ruleset_version, self.actor_id,
        ):
            raise ValueError("NPC simulation tier promotion event ID must bind its command and actor")
        if self.visibility != _AUTHOR_ONLY:
            raise ValueError("NPC simulation tier promotion details are author-only")
        return self


def _actor_schedule(state, actor_id: UUID) -> ScheduledEventRecord | None:
    from .open_actions import LIVING_NPC_BEAT_HANDLER

    matches = sorted(
        (
            row for row in state.scheduled_events
            if row.handler_id == LIVING_NPC_BEAT_HANDLER
            and row.payload.get("actor_id") == str(actor_id)
        ),
        key=lambda row: (row.status not in {"queued", "running"}, str(row.id)),
    )
    return matches[0] if matches else None


def _supporting_schedule(
    state,
    actor_id: UUID,
    *,
    first_tick: int,
) -> ScheduledEventRecord:
    from .open_actions import LIVING_NPC_BEAT_HANDLER, build_living_npc_beat_schedule
    from .world_constraints import TIER_BEAT_INTERVAL_DAYS

    existing = _actor_schedule(state, actor_id)
    interval_ticks = state.calendar.day_seconds * TIER_BEAT_INTERVAL_DAYS["supporting"]
    if existing is None:
        schedule = build_living_npc_beat_schedule(
            state,
            actor_id,
            first_tick=first_tick,
            check_every_days=TIER_BEAT_INTERVAL_DAYS["supporting"],
        )
        if any(row.id == schedule.id for row in state.scheduled_events):
            raise InvalidEvent("NPC living beat schedule identity conflicts with another record.")
        return schedule

    payload = dict(existing.payload)
    payload["actor_id"] = str(actor_id)
    payload["check_every_days"] = TIER_BEAT_INTERVAL_DAYS["supporting"]
    if existing.status in {"queued", "running"}:
        if existing.revision >= _MAX_REVISION:
            raise InvalidEvent("NPC living beat schedule revision is exhausted.")
        due_tick = existing.due_tick
        status = existing.status
        completed_runs = existing.completed_runs
        revision = existing.revision + 1
        max_runs = max(existing.max_runs, completed_runs + 1)
    else:
        if existing.revision >= _MAX_REVISION:
            raise InvalidEvent("NPC living beat schedule revision is exhausted.")
        due_tick = first_tick
        status = "queued"
        completed_runs = 0
        revision = existing.revision + 1
        max_runs = max(existing.max_runs, 1)
    if max_runs > 1:
        repeat_ticks = interval_ticks
    else:
        # All living-NPC beats are recurring. Repair a malformed terminal source row
        # by making the re-enrolled row a valid recurring schedule.
        max_runs = 100_000
        repeat_ticks = interval_ticks
    return existing.model_copy(update={
        "due_tick": due_tick,
        "status": status,
        "completed_runs": completed_runs,
        "revision": revision,
        "max_runs": max_runs,
        "repeat_ticks": repeat_ticks,
        "handler_id": LIVING_NPC_BEAT_HANDLER,
        "payload": payload,
    })


def plan_npc_simulation_tier_promotions(
    state,
    *,
    world_id: UUID,
    branch_id: UUID,
    command_id: UUID,
    ruleset_version: str,
    max_supporting: int = 6,
    max_promotions: int = 1,
) -> list[NpcSimulationTierPromotedEvent]:
    """Plan stable background-to-supporting transitions for one persisted review boundary."""
    if max_promotions <= 0 or max_supporting <= 0:
        return []
    from .reducers import apply_event
    from .world_constraints import entity_simulation_tier, suggest_tier_for_npc

    projected = state
    planned: list[NpcSimulationTierPromotedEvent] = []
    for actor_id in sorted(projected.entities, key=str):
        if len(planned) >= max_promotions:
            break
        actor = projected.entities[actor_id]
        if (
            actor_id == projected.player_id
            or actor.kind not in {"character", "person"}
            or actor.status != "active"
            or entity_simulation_tier(actor) != "background"
            or suggest_tier_for_npc(projected, actor_id, max_supporting=max_supporting) != "supporting"
        ):
            continue

        raw_inner = actor.components.get("inner_state")
        inner = NpcInnerStateComponent.model_validate(raw_inner) if raw_inner is not None else None
        event_id = npc_simulation_tier_promotion_event_id(command_id, ruleset_version, actor_id)
        first_tick = state.current_tick + state.calendar.day_seconds * 10
        event = NpcSimulationTierPromotedEvent(
            event_id=event_id,
            world_id=world_id,
            branch_id=branch_id,
            command_id=command_id,
            ruleset_version=ruleset_version,
            actor_id=actor_id,
            effective_tick=projected.current_tick,
            expected_inner_state_revision=inner.revision if inner is not None else None,
            max_supporting=max_supporting,
            schedule=_supporting_schedule(projected, actor_id, first_tick=first_tick),
        )
        projected = apply_event(projected, event)
        planned.append(event)
    return planned


def apply_npc_simulation_tier_promotion(state, event: NpcSimulationTierPromotedEvent):
    """Validate and persist one tier promotion and its scheduled beat cadence."""
    from .open_actions import LIVING_NPC_BEAT_HANDLER
    from .world_constraints import (
        LIVING_WORLD_TIER_PROMOTION_METADATA_KEY,
        LIVING_WORLD_TIER_PROMOTION_POLICY,
        entity_simulation_tier,
        suggest_tier_for_npc,
    )

    if state.metadata.get(LIVING_WORLD_TIER_PROMOTION_METADATA_KEY) != LIVING_WORLD_TIER_PROMOTION_POLICY:
        raise InvalidEvent("NPC simulation tier promotion requires explicit living-world opt-in.")
    if state.current_tick != event.effective_tick:
        raise InvalidEvent("NPC simulation tier promotion must resolve at its recorded world tick.")
    actor = state.entities.get(event.actor_id)
    if (
        actor is None or actor.kind not in {"character", "person"}
        or actor.status != "active" or actor.id == state.player_id
        or entity_simulation_tier(actor) != "background"
        or suggest_tier_for_npc(state, actor.id, max_supporting=event.max_supporting) != "supporting"
    ):
        raise InvalidEvent("NPC simulation tier promotion requires an eligible active background character.")

    raw_inner = actor.components.get("inner_state")
    try:
        inner = NpcInnerStateComponent.model_validate(raw_inner) if raw_inner is not None else NpcInnerStateComponent()
    except Exception as exc:
        raise InvalidEvent("NPC simulation tier promotion found invalid inner state.") from exc
    if event.expected_inner_state_revision != (inner.revision if raw_inner is not None else None):
        raise InvalidEvent("NPC simulation tier promotion inner-state revision is stale.")
    if inner.revision >= _MAX_REVISION:
        raise InvalidEvent("NPC inner-state revision is exhausted.")

    expected_schedule = _supporting_schedule(
        state,
        actor.id,
        first_tick=state.current_tick + state.calendar.day_seconds * 10,
    )
    if event.schedule != expected_schedule:
        raise InvalidEvent("NPC simulation tier promotion schedule does not match its tier cadence.")
    previous = next((row for row in state.scheduled_events if row.id == expected_schedule.id), None)
    by_actor = [
        row for row in state.scheduled_events
        if row.handler_id == LIVING_NPC_BEAT_HANDLER and row.payload.get("actor_id") == str(actor.id)
    ]
    if len(by_actor) > 1:
        raise InvalidEvent("NPC simulation tier promotion cannot reconcile duplicate living-beat schedules.")
    if previous is None and any(row.id == expected_schedule.id for row in state.scheduled_events):
        raise InvalidEvent("NPC simulation tier promotion schedule identity conflicts with another record.")

    promoted = inner.model_copy(update={
        "simulation_tier": "supporting",
        "revision": inner.revision + 1 if raw_inner is not None else 1,
        "last_event_id": event.event_id,
    })
    components = dict(actor.components)
    components["inner_state"] = promoted.model_dump(mode="json")
    entities = dict(state.entities)
    entities[actor.id] = actor.model_copy(update={"components": components})
    schedules = [
        expected_schedule if row.id == expected_schedule.id else row
        for row in state.scheduled_events
    ]
    if previous is None:
        schedules.append(expected_schedule)
    return {"entities": entities, "scheduled_events": schedules}


def validate_npc_simulation_tier_promotion_scope(
    events,
    *,
    world_id: UUID,
    branch_id: UUID,
    command_id: UUID,
    ruleset_version: str,
) -> None:
    """Bind every persisted tier promotion to its committed simulation command."""
    for event in events:
        if isinstance(event, NpcSimulationTierPromotedEvent) and (
            event.world_id,
            event.branch_id,
            event.command_id,
            event.ruleset_version,
        ) != (world_id, branch_id, command_id, ruleset_version):
            raise InvalidEvent("NPC simulation tier promotion does not match its trusted command scope.")
