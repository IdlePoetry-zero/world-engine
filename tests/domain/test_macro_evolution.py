from __future__ import annotations

from uuid import uuid4

from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.domain.macro_evolution import (
    MacroEvolutionRecordedEvent,
    MacroProgressClock,
)
from world_engine.domain.models import WorldState
from world_engine.domain.reducers import apply_event, state_hash


def test_macro_progress_clock_triggers_irreversible_world_scar_and_replays_identically():
    region_id, actor_id, clock_id = uuid4(), uuid4(), uuid4()
    state = WorldState.model_validate(
        {
            "player_id": str(actor_id),
            "entities": {
                str(region_id): {
                    "id": str(region_id),
                    "kind": "place",
                    "name": "东区渡口",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(actor_id): {
                    "id": str(actor_id),
                    "kind": "character",
                    "name": "旅人",
                    "location_id": str(region_id),
                },
            },
        }
    )

    clock = MacroProgressClock(
        clock_id=clock_id,
        title="东区运河淤塞与粮价危机",
        category="infrastructure",
        progress=3,
        segments=4,
        consequence_summary="运河彻底断航，东区商队改走北路，粮价长期上涨。",
    )
    e1 = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=86400,
        prosperity_delta=-5,
        tension_delta=10,
        upsert_clock=clock,
        reason="连续两月未清淤，运河水位下降。",
    )
    e2 = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=172800,
        prosperity_delta=-10,
        tension_delta=15,
        clock_tick_id=clock_id,
        clock_tick_delta=1,
        reason="汛期泥沙冲垮堤坝，运河断航。",
    )

    after = apply_event(apply_event(state, e1), e2)
    replayed = apply_event(apply_event(state, e1), e2)
    assert state_hash(after) == state_hash(replayed)

    macro = after.entities[region_id].components["macro_state"]
    assert macro["prosperity"] == 35
    assert macro["tension"] == 45
    assert macro["clocks"][0]["status"] == "triggered"
    assert len(macro["world_scars"]) == 1
    assert macro["world_scars"][0]["title"] == "东区运河淤塞与粮价危机"

    # Macro atmosphere automatically surfaces in LLM open-action decision context.
    ctx = build_open_action_context(after, actor_id)
    assert ctx["location"]["macro_atmosphere"]["prosperity"] == 35
    assert ctx["location"]["macro_atmosphere"]["world_scars"][0]["title"] == "东区运河淤塞与粮价危机"
