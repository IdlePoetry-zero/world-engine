from __future__ import annotations

from uuid import uuid4

from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.domain.macro_evolution import (
    MACRO_INDICATORS,
    MacroEvolutionRecordedEvent,
    MacroProgressClock,
    MacroStateComponent,
    project_public_macro_state,
)
from world_engine.domain.models import WorldState
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.application.visibility import project_player_state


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
                    "components": {
                        "place": {"place_type": "site", "routes": []},
                        "macro_state": MacroStateComponent(public_indicators=MACRO_INDICATORS).model_dump(mode="json"),
                    },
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

    after_first = apply_event(state, e1)
    before_trigger_context = build_open_action_context(after_first, actor_id)
    active_context_clock, = before_trigger_context["location"]["macro_atmosphere"]["active_clocks"]
    assert active_context_clock["progress"] == 3 and active_context_clock["segments"] == 4
    assert "consequence" not in str(active_context_clock)

    after = apply_event(after_first, e2)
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
    assert ctx["location"]["macro_atmosphere"]["active_clocks"] == []
    assert "consequence" not in str(ctx["location"]["macro_atmosphere"])


def test_mixed_visibility_hides_affected_facts_without_fabricating_a_scar():
    region_id, actor_id, clock_id = uuid4(), uuid4(), uuid4()
    public_clock = MacroProgressClock(
        clock_id=clock_id,
        title="公开的区域进程",
        category="infrastructure",
        progress=2,
        segments=4,
        consequence_summary="触发前不可公开的结果。",
    )
    state = WorldState.model_validate({
        "player_id": str(actor_id),
        "entities": {
            str(region_id): {
                "id": str(region_id), "kind": "place", "name": "河港",
                "components": {
                    "place": {"place_type": "site", "routes": []},
                    "macro_state": MacroStateComponent(
                        clocks=(public_clock,),
                        public_indicators=MACRO_INDICATORS,
                        public_clock_ids=(clock_id,),
                    ).model_dump(mode="json"),
                },
            },
            str(actor_id): {
                "id": str(actor_id), "kind": "character", "name": "旅人", "location_id": str(region_id),
            },
        },
    })

    private_rollback = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=10,
        clock_tick_id=clock_id,
        clock_tick_delta=-2,
        tension_delta=17,
        reason="私下维护压住了进程。",
        visibility={"policy": "private"},
    )
    after_private = apply_event(state, private_rollback)
    assert after_private.entities[region_id].components["macro_state"]["clocks"][0]["status"] == "resolved"
    assert after_private.entities[region_id].components["macro_state"]["world_scars"] == []
    after_private_view = project_public_macro_state(after_private.entities[region_id].components["macro_state"])
    assert after_private_view is not None
    assert "tension" not in after_private_view
    assert after_private_view["clocks"] == [] and after_private_view["world_scars"] == []

    later_public_tick = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=20,
        order_delta=1,
        clock_tick_id=clock_id,
        clock_tick_delta=2,
        reason="公开的维护记录。",
        visibility={"policy": "public"},
    )
    after_public = apply_event(after_private, later_public_tick)
    macro = after_public.entities[region_id].components["macro_state"]
    assert macro["clocks"][0]["status"] == "resolved"
    assert macro["world_scars"] == []
    public_view = project_public_macro_state(macro)
    assert public_view is not None
    assert "tension" not in public_view
    assert public_view["order"] == 51
    assert public_view["clocks"] == [] and public_view["world_scars"] == []
    player_view = project_player_state(after_public.model_dump(mode="json"), str(actor_id))
    scene_macro = player_view["entities"][str(region_id)]["components"]["macro_state"]
    assert "tension" not in scene_macro and scene_macro["clocks"] == [] and scene_macro["world_scars"] == []
    context = build_open_action_context(after_public, actor_id)
    assert "tension" not in context["location"]["macro_atmosphere"]
    assert context["location"]["macro_atmosphere"]["active_clocks"] == []
    assert context["location"]["macro_atmosphere"]["world_scars"] == []

    independent_clock = MacroProgressClock(
        clock_id=uuid4(), title="公开的新商路进程", category="economy", progress=3,
        segments=4, consequence_summary="只有实际触发后才成为公开伤痕。",
    )
    public_upsert = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=30,
        upsert_clock=independent_clock,
        reason="公开的新进程开始。",
        visibility={"policy": "public"},
    )
    after_upsert = apply_event(after_public, public_upsert)
    public_view = project_public_macro_state(after_upsert.entities[region_id].components["macro_state"])
    assert public_view is not None
    assert [row["title"] for row in public_view["clocks"]] == ["公开的新商路进程"]
    assert "只有实际触发后才成为公开伤痕" not in str(public_view)
    assert public_view["world_scars"] == []

    public_trigger = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=40,
        clock_tick_id=independent_clock.clock_id,
        clock_tick_delta=1,
        reason="公开进程抵达终点。",
        visibility={"policy": "public"},
    )
    after_trigger = apply_event(after_upsert, public_trigger)
    triggered_macro = after_trigger.entities[region_id].components["macro_state"]
    assert triggered_macro["clocks"][-1]["status"] == "triggered"
    assert triggered_macro["world_scars"][-1]["scar_id"] == str(public_trigger.event_id)
    triggered_view = project_public_macro_state(triggered_macro)
    assert triggered_view is not None and triggered_view["clocks"] == []
    assert triggered_view["world_scars"][-1]["summary"] == "只有实际触发后才成为公开伤痕。"


def test_macro_projection_requires_an_explicit_public_baseline():
    raw = MacroStateComponent(
        prosperity=99,
        clocks=(MacroProgressClock(
            clock_id=uuid4(), title="作者私有进程", category="faction_power", progress=3,
            segments=6, consequence_summary="未公开的作者设定。",
        ),),
    ).model_dump(mode="json")
    assert not {"public_indicators", "public_clock_ids", "public_scar_ids"}.intersection(raw)
    assert project_public_macro_state(raw) is None


def test_open_action_context_hides_hidden_remote_and_author_macro_data():
    region_id, remote_id, actor_id = uuid4(), uuid4(), uuid4()
    private_macro = MacroStateComponent(
        prosperity=99,
        clocks=(MacroProgressClock(
            clock_id=uuid4(), title="作者私有进程", category="faction_power", progress=3,
            segments=6, consequence_summary="私有后果摘要。",
        ),),
    )
    known_remote_macro = MacroStateComponent(
        prosperity=88,
        public_indicators=("prosperity",),
    )
    state = WorldState.model_validate({
        "entities": {
            str(region_id): {
                "id": str(region_id), "kind": "place", "name": "当前地点",
                "components": {
                    "place": {"place_type": "site", "routes": []},
                    "macro_state": private_macro.model_dump(mode="json"),
                },
            },
            str(remote_id): {
                "id": str(remote_id), "kind": "place", "name": "已知远地",
                "components": {
                    "place": {"place_type": "site", "routes": []},
                    "macro_state": known_remote_macro.model_dump(mode="json"),
                },
            },
            str(actor_id): {
                "id": str(actor_id), "kind": "character", "name": "旅人",
                "location_id": str(region_id), "components": {"known_places": [str(remote_id)]},
            },
        },
    })
    context = build_open_action_context(state, actor_id)
    assert context["location"]["macro_atmosphere"] is None
    assert "作者私有进程" not in str(context)
    assert "已知远地" not in str(context)

    hidden_macro = MacroStateComponent(
        prosperity=77,
        public_indicators=("prosperity",),
    )
    hidden_place = state.entities[region_id].model_copy(update={
        "components": {
            **state.entities[region_id].components,
            "hidden": True,
            "macro_state": hidden_macro.model_dump(mode="json"),
        },
    })
    hidden_state = state.model_copy(update={"entities": {**state.entities, region_id: hidden_place}})
    hidden_context = build_open_action_context(hidden_state, actor_id)
    assert hidden_context["location"]["macro_atmosphere"] is None
