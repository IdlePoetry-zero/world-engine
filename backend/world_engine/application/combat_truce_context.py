"""Participant-scoped action context for resolving a fictional encounter by agreement."""

from uuid import UUID

from world_engine.domain.combat import (
    COMBAT_COVER_DURATION,
    COMBAT_COVER_WINDOW,
    active_combat_opponent,
)
from world_engine.domain.components import CombatCoverComponent
from world_engine.domain.combat_truce import current_combat_truce_offer
from world_engine.domain.models import WorldState


TRUCE_FEEDBACK = {
    "offer": "已向对方提出停战，等待回应。",
    "accept": "双方已同意停止这次交战。",
    "decline": "停战提议已被拒绝，当前遭遇仍在继续。",
    "defer": "对方还没有明确回应，停战提议仍然有效。",
}


def combat_truce_options(state: WorldState, actor_id: UUID, visible_entities: dict) -> dict | None:
    actor = state.entities.get(actor_id)
    if actor is None or actor.status != "active":
        return None
    pair = active_combat_opponent(state, actor)
    if pair is None or str(pair[1].id) not in visible_entities:
        return None
    encounter, opponent = pair
    pending = current_combat_truce_offer(state, actor_id, state.combat_truce_offers)
    return {
        "opponent_id": str(opponent.id),
        "opponent_name": opponent.name,
        "expected_last_event_id": str(encounter.last_event_id),
        "offer_id": str(pending.offer_id) if pending is not None else None,
        "proposed_by_self": pending.proposer_id == actor_id if pending is not None else False,
    }


def combat_cover_options(state: WorldState, actor_id: UUID, visible_entities: dict) -> dict | None:
    """List exact visible encounters a free local character can cover once."""
    actor = state.entities.get(actor_id)
    if (
        actor is None or actor.status != "active" or actor.location_id is None
        or active_combat_opponent(state, actor) is not None
    ):
        return None

    resolved_tick = state.current_tick + COMBAT_COVER_DURATION
    for entity in state.entities.values():
        raw = entity.components.get("combat_cover")
        if raw is None:
            continue
        try:
            cover = CombatCoverComponent.model_validate(raw)
        except (TypeError, ValueError):
            continue
        pair = active_combat_opponent(state, entity)
        if (
            cover.active and cover.protector_id == actor_id
            and cover.expires_tick >= resolved_tick
            and entity.location_id == actor.location_id
            and pair is not None and pair[0].encounter_id == cover.encounter_id
            and pair[1].id == cover.opponent_id
        ):
            return None

    targets: list[dict[str, str]] = []
    for protected in sorted(state.entities.values(), key=lambda row: str(row.id)):
        if (
            protected.id == actor_id or protected.status != "active"
            or protected.location_id != actor.location_id
            or str(protected.id) not in visible_entities
        ):
            continue
        pair = active_combat_opponent(state, protected)
        if pair is None:
            continue
        encounter, opponent = pair
        if opponent.id == actor_id or str(opponent.id) not in visible_entities:
            continue
        raw = protected.components.get("combat_cover")
        if raw is not None:
            try:
                existing = CombatCoverComponent.model_validate(raw)
            except (TypeError, ValueError):
                continue
            if (
                existing.active and existing.encounter_id == encounter.encounter_id
                and existing.opponent_id == opponent.id and existing.expires_tick >= resolved_tick
            ):
                continue
        targets.append({
            "protected_id": str(protected.id),
            "protected_name": protected.name or str(protected.id),
            "opponent_id": str(opponent.id),
            "opponent_name": opponent.name or str(opponent.id),
            "encounter_id": str(encounter.encounter_id),
        })

    if not targets:
        return None
    return {
        "targets": targets,
        "action_duration_ticks": COMBAT_COVER_DURATION,
        "protection_window_ticks": COMBAT_COVER_WINDOW,
        "hit_chance_penalty_percent": 25,
    }
