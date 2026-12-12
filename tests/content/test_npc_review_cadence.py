from __future__ import annotations

from uuid import UUID, uuid4, uuid5

from world_engine.content import ContentCatalog
from world_engine.content.npc_autonomy_opening import add_standing_npc_reviews
from world_engine.domain.components import NeedPressureComponent
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.npc_plan_review import (
    NPC_PLAN_REVIEW_HANDLER_ID, NPC_REVIEW_DISPATCH_POLICY, NPC_STANDING_REVIEW_POLICY,
    npc_review_dispatch_settings,
)
from world_engine.domain.npc_personal_initiative import (
    NPC_NEED_SUPPLY_CHOICE_POLICY,
    npc_need_supply_review_interval,
)


def _scheduled_reviews(pack_version: str):
    draft = ContentCatalog().build_world(
        "modern_city", f"Review cadence {pack_version}", "Player",
        seed=20261129, pack_version=pack_version,
    )
    state = draft.state
    enrolled = add_standing_npc_reviews(state, world_id=uuid4())
    schedules = [row for row in enrolled.scheduled_events if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID]
    key_ids = {str(value) for value in state.metadata["content_index"]["key_npc_ids"]}
    ordinary = [row for row in schedules if row.payload["actor_id"] not in key_ids]
    return enrolled, schedules, ordinary


def test_modern_216_shortens_ordinary_review_cadence_without_rewriting_215():
    legacy_state, legacy_schedules, legacy_ordinary = _scheduled_reviews("2.15.0")
    current_state, current_schedules, current_ordinary = _scheduled_reviews("2.16.0")

    assert legacy_state.metadata["pack_version"] == "2.15.0"
    assert current_state.metadata["pack_version"] == "2.16.0"
    assert legacy_ordinary and current_ordinary
    assert len(legacy_schedules) == len(current_schedules)

    old_day = legacy_state.calendar.day_seconds
    new_day = current_state.calendar.day_seconds
    assert all(72 <= row.repeat_ticks // old_day <= 118 for row in legacy_ordinary)
    assert all(24 <= row.repeat_ticks // new_day <= 42 for row in current_ordinary)
    assert all(row.max_runs == 10_000 for row in (*legacy_ordinary, *current_ordinary))


def test_218_shortage_reviews_use_the_existing_schedule_and_only_the_new_opt_in():
    state, schedules, _ = _scheduled_reviews("2.18.0")
    assert state.metadata[NPC_NEED_SUPPLY_CHOICE_POLICY] is True
    day = state.calendar.day_seconds
    risk_actor_id = None
    for raw_id in state.metadata["content_index"]["other_resident_ids"]:
        actor_id = UUID(raw_id)
        actor = state.entities.get(actor_id)
        if actor is None:
            continue
        pressure = NeedPressureComponent.model_validate(actor.components.get("need_pressure"))
        if (pressure.rates_per_day.get("water", 0) > 30
                and npc_need_supply_review_interval(state, actor_id) is not None):
            risk_actor_id = actor_id
            break
    assert risk_actor_id is not None
    review = next(row for row in schedules if row.payload["actor_id"] == str(risk_actor_id))
    assert review.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
    assert review.repeat_ticks == 14 * day
    phase = uuid5(risk_actor_id, NPC_STANDING_REVIEW_POLICY).int
    normal_cadence = 24 + phase % 19
    normal_first = (1 + phase % normal_cadence) * day + (8 + phase % 11) * day // 24
    risk_first = max(1, 14 - 1 - phase % 3) * day + (8 + phase % 11) * day // 24
    assert review.due_tick == min(normal_first, risk_first)
    assert review.due_tick + review.repeat_ticks < 28 * day

    old_state, old_schedules, _ = _scheduled_reviews("2.17.0")
    assert old_state.metadata.get(NPC_NEED_SUPPLY_CHOICE_POLICY) is not True
    old_actor_id = next(
        UUID(raw_id) for raw_id in old_state.metadata["content_index"]["other_resident_ids"]
        if (actor := old_state.entities.get(UUID(raw_id))) is not None
        and NeedPressureComponent.model_validate(actor.components.get("need_pressure")).rates_per_day.get("water", 0) > 30
    )
    old_actor_schedule = next(
        row for row in old_schedules if row.payload["actor_id"] == str(old_actor_id)
    )
    assert old_actor_schedule.repeat_ticks != 14 * day


def test_219_shortage_reviews_use_the_existing_schedule_and_only_the_new_opt_in():
    state, schedules, _ = _scheduled_reviews("2.19.0")
    assert state.metadata[NPC_NEED_SUPPLY_CHOICE_POLICY] is True
    day = state.calendar.day_seconds
    risk_actor_id = None
    for raw_id in state.metadata["content_index"]["other_resident_ids"]:
        actor_id = UUID(raw_id)
        actor = state.entities.get(actor_id)
        if actor is None:
            continue
        pressure = NeedPressureComponent.model_validate(actor.components.get("need_pressure"))
        if (pressure.rates_per_day.get("water", 0) > 30
                and npc_need_supply_review_interval(state, actor_id) is not None):
            risk_actor_id = actor_id
            break
    assert risk_actor_id is not None
    review = next(row for row in schedules if row.payload["actor_id"] == str(risk_actor_id))
    assert review.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
    assert review.repeat_ticks == 14 * day
    leading_ids = set(state.metadata["content_index"]["key_npc_ids"])
    important_review = next(row for row in schedules if row.payload["actor_id"] in leading_ids)
    assert important_review.repeat_ticks == 7 * day
    assert state.metadata[NPC_REVIEW_DISPATCH_POLICY]["version"] == 1
    first_days, interval_days, _important_interval_days, _fallback_every = npc_review_dispatch_settings(state)
    phase = uuid5(risk_actor_id, NPC_STANDING_REVIEW_POLICY).int
    assert interval_days == 14
    first_day = 1 + phase % max(1, first_days - 1)
    normal_first = first_day * day + (8 + phase % 11) * day // 24
    risk_first = max(1, 14 - 1 - phase % 3) * day + (8 + phase % 11) * day // 24
    assert review.due_tick == min(normal_first, risk_first)
    assert review.due_tick + review.repeat_ticks < 28 * day



def test_v1_standing_reviews_include_unindexed_active_residents_without_overwriting_existing_schedules():
    state, _schedules, _ordinary = _scheduled_reviews("2.19.0")
    unindexed_id = uuid4()
    unindexed = WorldEntity(id=unindexed_id, kind="character", name="Unindexed resident", status="active")
    state = WorldState.model_validate(state.model_dump(mode="python") | {
        "entities": state.entities | {unindexed_id: unindexed},
    })
    enrolled = add_standing_npc_reviews(state, world_id=uuid4())

    review, = [row for row in enrolled.scheduled_events if row.payload.get("actor_id") == str(unindexed_id)]
    assert review.payload["allow_goal_less"] is True
    assert 1 * state.calendar.day_seconds <= review.due_tick <= 7 * state.calendar.day_seconds
    assert review.repeat_ticks == 14 * state.calendar.day_seconds
