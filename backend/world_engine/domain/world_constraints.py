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
LIVING_WORLD_TIER_PROMOTION_METADATA_KEY = "living_world_tier_promotion_policy"
LIVING_WORLD_TIER_PROMOTION_POLICY = "living_world_tiers.v1"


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


def plan_persisted_supporting_tier_promotions(
    state: WorldState,
    *,
    world_id: UUID,
    branch_id: UUID,
    command_id: UUID,
    ruleset_version: str,
    max_supporting: int = 6,
    max_promotions: int = 1,
):
    """Return command-bound events that persist the next eligible tier upgrades."""
    from .npc_simulation_tier_events import plan_npc_simulation_tier_promotions

    return plan_npc_simulation_tier_promotions(
        state,
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version=ruleset_version,
        max_supporting=max_supporting,
        max_promotions=max_promotions,
    )


def collect_upcoming_commitments(
    state: WorldState,
    actor_id: UUID,
    *,
    horizon_days: int | None = None,
    limit: int = 8,
    include_current: bool = False,
) -> list[dict[str, object]]:
    """Collect an actor's earliest upcoming meetings, active promise deadlines, and maturing echoes.

    By default (`horizon_days=None`) there is no fixed day cutoff, so both daily-life schedules
    (days away) and long-span worlds (months or years away, e.g. multi-year oaths/retreats) are
    captured chronologically up to `limit` earliest entries.
    """
    day_seconds = max(1, state.calendar.day_seconds)
    year_days = max(1, state.calendar.year_days)
    now = state.current_tick
    horizon_tick = now + max(1, horizon_days) * day_seconds if horizon_days is not None else None
    items: list[dict[str, object]] = []

    def _in_window(due: int) -> bool:
        return (due > now or include_current and due == now) and (horizon_tick is None or due <= horizon_tick)

    def _time_fields(due: int) -> dict[str, object]:
        days = round((due - now) / day_seconds, 1)
        fields: dict[str, object] = {"due_tick": due, "in_days": days}
        if days >= year_days:
            fields["in_years"] = round(days / year_days, 2)
        return fields

    def _entity_name(entity_id: UUID) -> str:
        ent = state.entities.get(entity_id)
        return (ent.name or str(entity_id)) if ent is not None else str(entity_id)

    for invitation in state.relationship_invitations:
        if (
            invitation.status not in {"accepted", "pending"}
            or invitation.meeting is None
            or actor_id not in {invitation.proposer_id, invitation.invitee_id}
        ):
            continue
        due = invitation.meeting.start_tick
        if _in_window(due):
            other_id = invitation.invitee_id if invitation.proposer_id == actor_id else invitation.proposer_id
            items.append(
                {
                    "kind": "meeting",
                    "commitment_id": str(invitation.invitation_id),
                    "status": invitation.status,
                    **_time_fields(due),
                    "counterparty_id": str(other_id),
                    "counterparty_name": _entity_name(other_id),
                    "summary": f"与{_entity_name(other_id)}约定的会面（{invitation.status}）",
                }
            )

    for promise in state.relationship_promises:
        if (
            promise.status != "active"
            or actor_id not in {promise.promisor_id, promise.promisee_id}
        ):
            continue
        # Deadlines are inclusive. The registered breach event settles at the
        # following tick, so a long action only crosses the promise after that
        # actual settlement boundary.
        due = promise.deadline_tick + 1
        if _in_window(due):
            other_id = promise.promisee_id if promise.promisor_id == actor_id else promise.promisor_id
            items.append(
                {
                    "kind": "promise",
                    "commitment_id": str(promise.id),
                    "status": promise.status,
                    **_time_fields(due),
                    "counterparty_id": str(other_id),
                    "counterparty_name": _entity_name(other_id),
                    "summary": promise.private_text[:120],
                }
            )

    actor = state.entities.get(actor_id)
    if actor is not None and actor.components.get("inner_state") is not None:
        try:
            inner = NpcInnerStateComponent.model_validate(actor.components["inner_state"])
            for echo in inner.pending_echoes:
                if _in_window(echo.trigger_after_tick) and echo.expires_tick > echo.trigger_after_tick:
                    items.append(
                        {
                            "kind": "echo",
                            "commitment_id": str(echo.echo_id),
                            "status": "scheduled",
                            **_time_fields(echo.trigger_after_tick),
                            "counterparty_id": str(echo.initiator_id),
                            "counterparty_name": _entity_name(echo.initiator_id),
                            "summary": echo.seed_note,
                        }
                    )
        except Exception:
            pass

    items.sort(key=lambda row: int(row["due_tick"]))
    return items[: max(1, limit)]
