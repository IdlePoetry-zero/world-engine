from __future__ import annotations

from uuid import UUID, uuid4

from world_engine.content.living_world_presets import attach_living_world_v2
from world_engine.domain.macro_evolution import (
    MACRO_EVOLUTION_BEAT_HANDLER,
    MacroEvolutionRecordedEvent,
    project_public_macro_state,
)
from world_engine.domain.models import WorldState
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER, OpenActionResolvedEvent
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.simulation.contracts import DecisionResponse, SimulationContext
from world_engine.simulation.engine import SimulationEngine


def _world():
    place_id, player_id, npc_id, companion_id = (uuid4() for _ in range(4))
    state = WorldState.model_validate(
        {
            "player_id": str(player_id),
            "metadata": {
                "pack_id": "modern_city",
                "title": "Living World Beat Test",
                "living_world_profile": {
                    "profile_id": "tests.living-world-beats",
                    "version": "1.0.0",
                    "life_pursuits": ["照料茶馆来客，再继续自己的阅读"],
                    "regional_questions": ["茶馆周边的居民有哪些日常往来？"],
                    "growth_tracks": ["待客与阅读"],
                    "macro_clock": {
                        "title": "街区茶馆与公共服务",
                        "category": "infrastructure",
                        "consequence": "街区公共服务的变化须有真实行动和资源依据。",
                    },
                },
            },
            "entities": {
                str(place_id): {
                    "id": str(place_id),
                    "kind": "place",
                    "name": "老街茶馆",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(player_id): {
                    "id": str(player_id),
                    "kind": "character",
                    "name": "玩家",
                    "location_id": str(place_id),
                },
                str(npc_id): {
                    "id": str(npc_id),
                    "kind": "character",
                    "name": "林默",
                    "location_id": str(place_id),
                    "components": {"needs": {"social": {"value": 40}}},
                },
                str(companion_id): {
                    "id": str(companion_id),
                    "kind": "character",
                    "name": "苏青",
                    "location_id": str(place_id),
                },
            },
        }
    )
    return attach_living_world_v2(state, spotlight_limit=2, npc_beat_days=1, macro_beat_days=1), place_id, npc_id, companion_id


def test_attach_living_world_v2_wires_inner_state_clocks_and_schedules():
    world, place_id, npc_id, _ = _world()
    assert "inner_state" in world.entities[npc_id].components
    assert world.entities[npc_id].components["inner_state"]["life_pursuit"]
    assert "macro_state" in world.entities[place_id].components
    assert len(world.entities[place_id].components["macro_state"]["clocks"]) == 1
    public_macro = project_public_macro_state(world.entities[place_id].components["macro_state"])
    assert public_macro is not None and public_macro["clocks"][0]["title"]
    assert "consequence_summary" not in str(public_macro)
    handlers = {s.handler_id for s in world.scheduled_events}
    assert LIVING_NPC_BEAT_HANDLER in handlers
    assert MACRO_EVOLUTION_BEAT_HANDLER in handlers


def test_simulation_engine_settles_living_npc_and_macro_beats_deterministically():
    world, place_id, npc_id, companion_id = _world()
    npc_schedule = next(
        s for s in world.scheduled_events
        if s.handler_id == LIVING_NPC_BEAT_HANDLER and s.payload["actor_id"] == str(npc_id)
    )
    due_world = world.model_copy(update={"current_tick": npc_schedule.due_tick})
    engine = SimulationEngine()
    ctx = SimulationContext(
        world_id=UUID(int=1),
        branch_id=UUID(int=2),
        command_id=UUID(int=3),
        ruleset_version="1.0.0",
        state_version=1,
        world_seed="living-seed",
    )
    req = engine._scheduled_decision_request(due_world, ctx, npc_schedule)
    assert req.kind == LIVING_NPC_BEAT_HANDLER

    gate1 = engine._living_npc_beat_gate(due_world, ctx, req, None)
    assert gate1.outcome == "decision_required"

    resp = DecisionResponse(
        request_id=req.request_id,
        state_version=1,
        at_tick=due_world.current_tick,
        source="model",
        option_id="living_npc",
        living_npc_decision="execute",
        living_npc_state_hash=state_hash(due_world),
        living_npc_intent={
            "kind": "open_action",
            "category": "social_gathering",
            "action_summary": "在茶馆和苏青一起读书喝茶",
            "duration_seconds": 3600,
            "difficulty": "trivial",
            "participant_ids": [str(companion_id)],
            "on_success": {
                "need_shifts": [{"need_key": "social", "delta": 25}],
                "relation_labels": [{"target_id": str(companion_id), "new_label": "friend", "reason": "书友相投"}],
                "resulting_mood": "愉悦",
                "resulting_whim": "下次带一本新游记分享",
            },
        },
    )
    ctx_with_resp = ctx.model_copy(update={"decision_responses": (resp,)})
    gate2 = engine._living_npc_beat_gate(due_world, ctx_with_resp, req, None)
    assert gate2.outcome == "completed"
    assert any(isinstance(e, OpenActionResolvedEvent) for e in gate2.events)

    after = due_world
    for event in gate2.events:
        after = apply_event(after, event)
    updated_schedule = next(s for s in after.scheduled_events if s.id == npc_schedule.id)
    assert updated_schedule.due_tick > npc_schedule.due_tick

    # Verify macro evolution beat advances cleanly too.
    macro_schedule = next(s for s in after.scheduled_events if s.handler_id == MACRO_EVOLUTION_BEAT_HANDLER)
    macro_due = after.model_copy(update={"current_tick": macro_schedule.due_tick})
    m_ctx = ctx.model_copy(update={"command_id": UUID(int=4), "state_version": 2})
    m_req = engine._scheduled_decision_request(macro_due, m_ctx, macro_schedule)
    clock_id = macro_due.entities[place_id].components["macro_state"]["clocks"][0]["clock_id"]
    m_event = MacroEvolutionRecordedEvent(
        region_id=place_id,
        recorded_tick=macro_due.current_tick,
        prosperity_delta=2,
        clock_tick_id=UUID(clock_id),
        clock_tick_delta=-1,
        reason="居民定期维护公共设施，隐患回退。",
    )
    m_resp = DecisionResponse(
        request_id=m_req.request_id,
        state_version=2,
        at_tick=macro_due.current_tick,
        source="model",
        option_id="macro_evolution",
        macro_evolution_decision="record",
        macro_evolution_event=m_event,
        macro_evolution_state_hash=state_hash(macro_due),
    )
    m_gate = engine._macro_evolution_beat_gate(
        macro_due, m_ctx.model_copy(update={"decision_responses": (m_resp,)}), m_req, None,
    )
    assert m_gate.outcome == "completed"
    assert any(isinstance(e, MacroEvolutionRecordedEvent) for e in m_gate.events)
