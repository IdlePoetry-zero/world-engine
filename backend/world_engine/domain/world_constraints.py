"""Authorial world guardrails, tiered simulation cadence, and natural metabolism helpers.

Anti-rigidity design:
- Authors or players can declare natural-language world constraints (global, per-tier, or per-entity)
  stored in `state.metadata["world_constraints"]` with zero top-level `WorldState` schema change.
- Soft semantic boundaries are injected at the top of LLM system/scene contexts.
- Irreversible redlines (`no_death`, `no_romance`, `no_departure`) are also enforced deterministically
  in `RuleEngine` / combat / relationship checks so the LLM can never accidentally violate them.
- Three simulation tiers (`core`, `supporting`, `background`) govern scheduling attention and natural
  metabolism without hardcoding power levels or making Tier-1 NPCs artificially immortal.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .components import NpcInnerStateComponent

if TYPE_CHECKING:
    from .models import WorldEntity, WorldState


SimulationTier = Literal["core", "supporting", "background"]
WorldConstraintScope = Literal["global", "entity", "tier"]
WorldConstraintHardGuard = Literal["no_death", "no_romance", "no_departure"]

TIER_BEAT_INTERVAL_DAYS: dict[SimulationTier, int] = {
    "core": 3,
    "supporting": 10,
    "background": 30,
}

WORLD_CONSTRAINTS_METADATA_KEY = "world_constraints"


class WorldConstraint(BaseModel):
    """One authorial or player-defined world rule with optional deterministic hard guards."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    constraint_id: UUID = Field(default_factory=uuid4)
    text: str = Field(min_length=1, max_length=240)
    scope: WorldConstraintScope = "global"
    target_entity_id: UUID | None = None
    target_tier: SimulationTier | None = None
    hard_guards: tuple[WorldConstraintHardGuard, ...] = Field(default=(), max_length=3)
    active: bool = True

    @model_validator(mode="after")
    def scope_target_is_coherent(self) -> WorldConstraint:
        if self.scope == "entity" and self.target_entity_id is None:
            raise ValueError("entity-scoped world constraint requires target_entity_id")
        if self.scope == "tier" and self.target_tier is None:
            raise ValueError("tier-scoped world constraint requires target_tier")
        return self


def entity_simulation_tier(entity: WorldEntity | None) -> SimulationTier:
    """Read an entity's simulation attention tier, defaulting to 'background'."""
    if entity is None:
        return "background"
    raw = entity.components.get("inner_state")
    if raw is None:
        return "background"
    try:
        return NpcInnerStateComponent.model_validate(raw).simulation_tier
    except Exception:
        return "background"


def recommended_beat_interval_days(entity: WorldEntity | None) -> int:
    """Return the recommended living-NPC beat cadence in world days for this entity's tier."""
    return TIER_BEAT_INTERVAL_DAYS[entity_simulation_tier(entity)]


def read_world_constraints(state: WorldState) -> tuple[WorldConstraint, ...]:
    """Safely parse active world constraints from `state.metadata['world_constraints']`."""
    raw_items = state.metadata.get(WORLD_CONSTRAINTS_METADATA_KEY)
    if not isinstance(raw_items, (list, tuple)):
        return ()
    parsed: list[WorldConstraint] = []
    for item in raw_items:
        try:
            constraint = WorldConstraint.model_validate(item)
        except Exception:
            continue
        if constraint.active:
            parsed.append(constraint)
    return tuple(parsed)


def applicable_constraints_for_actor(state: WorldState, actor_id: UUID) -> tuple[WorldConstraint, ...]:
    """Return all active constraints applying globally, to this actor's tier, or directly to this actor."""
    actor = state.entities.get(actor_id)
    tier = entity_simulation_tier(actor)
    matched: list[WorldConstraint] = []
    for constraint in read_world_constraints(state):
        if constraint.scope == "global":
            matched.append(constraint)
        elif constraint.scope == "entity" and constraint.target_entity_id == actor_id:
            matched.append(constraint)
        elif constraint.scope == "tier" and constraint.target_tier == tier:
            matched.append(constraint)
    return tuple(matched)


def actor_has_hard_guard(state: WorldState, actor_id: UUID, guard: WorldConstraintHardGuard) -> bool:
    """Deterministically check whether an actor is protected by a hard guardrail."""
    return any(guard in c.hard_guards for c in applicable_constraints_for_actor(state, actor_id))


def suggest_tier_for_npc(
    state: WorldState,
    actor_id: UUID,
    *,
    max_supporting: int = 6,
) -> SimulationTier:
    """Pure read-only tier recommendation:
    - Tier-1 (`core`) never downgrades or gets crowded out.
    - Tier-3 (`background`) can promote to Tier-2 (`supporting`) when reputation, echoes,
      or notable player ties accumulate and supporting slots remain available — never above `core`.
    """
    entity = state.entities.get(actor_id)
    current = entity_simulation_tier(entity)
    if current == "core" or entity is None or entity.status != "active":
        return current
    if current == "supporting":
        return "supporting"

    supporting_count = sum(
        1
        for other in state.entities.values()
        if other.status == "active"
        and other.kind in {"character", "person"}
        and entity_simulation_tier(other) == "supporting"
    )
    if supporting_count >= max_supporting:
        return "background"

    raw_inner = entity.components.get("inner_state")
    if raw_inner is not None:
        try:
            inner = NpcInnerStateComponent.model_validate(raw_inner)
            if inner.public_reputation or inner.pending_echoes or inner.core_memories:
                return "supporting"
        except Exception:
            pass

    notable_labels = {"family", "partner", "close_friend", "friend", "rival", "enemy"}
    for rel in state.relations:
        if (
            {rel.from_id, rel.to_id} == {actor_id, state.player_id}
            and rel.label in notable_labels
        ):
            return "supporting"
    return "background"


def plan_supporting_tier_promotions(
    state: WorldState,
    *,
    first_tick: int,
    max_supporting: int = 6,
) -> list[tuple[UUID, object]]:
    """Deterministically plan Tier-2 (`supporting`) living-NPC beat schedules for newly eligible passersby.

    - Never touches or crowds out Tier-1 (`core`) NPCs.
    - Skips NPCs that already have a queued living-NPC beat schedule.
    - Uses Tier-2 cadence (`TIER_BEAT_INTERVAL_DAYS['supporting']`, 10 days).
    """
    from .open_actions import LIVING_NPC_BEAT_HANDLER, build_living_npc_beat_schedule

    already_scheduled: set[UUID] = set()
    for row in state.scheduled_events:
        if row.handler_id == LIVING_NPC_BEAT_HANDLER and row.status in {"queued", "running"}:
            raw_actor = row.payload.get("actor_id")
            if raw_actor is not None:
                try:
                    already_scheduled.add(UUID(str(raw_actor)))
                except Exception:
                    continue

    existing_supporting = sum(
        1
        for other in state.entities.values()
        if other.status == "active"
        and other.kind in {"character", "person"}
        and entity_simulation_tier(other) == "supporting"
    )
    remaining_slots = max(0, max_supporting - existing_supporting)
    if remaining_slots == 0:
        return []

    planned: list[tuple[UUID, object]] = []
    for entity_id in sorted(state.entities.keys(), key=str):
        if remaining_slots <= 0:
            break
        entity = state.entities[entity_id]
        if (
            entity.status != "active"
            or entity.kind not in {"character", "person"}
            or entity_id == state.player_id
            or entity_id in already_scheduled
            or entity_simulation_tier(entity) != "background"
        ):
            continue
        if suggest_tier_for_npc(state, entity_id, max_supporting=max_supporting) == "supporting":
            schedule = build_living_npc_beat_schedule(
                state,
                entity_id,
                first_tick=first_tick,
                check_every_days=TIER_BEAT_INTERVAL_DAYS["supporting"],
            )
            planned.append((entity_id, schedule))
            remaining_slots -= 1
    return planned
