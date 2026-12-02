from __future__ import annotations

from uuid import uuid4, uuid5

import pytest

from world_engine.application.open_action_adjudicator import (
    OpenActionAdjudicationEnvelope,
    build_open_action_context,
)
from world_engine.application.visibility import project_player_state
from world_engine.domain.combat import combat_death_protection_enabled
from world_engine.domain.components import NpcInnerStateComponent
from world_engine.domain.macro_evolution import (
    MacroEvolutionRecordedEvent,
    MacroStateComponent,
    RumorNote,
    WorldPulseNote,
    project_public_macro_state,
)
from world_engine.domain.models import WorldState
from world_engine.domain.npc_simulation_tier_events import NpcSimulationTierPromotedEvent
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.open_actions import (
    OPEN_ACTION_POLICY,
    OpenActionResolvedEvent,
    OpenOutcomePrimitives,
    PendingEchoSeed,
    RelationLabelShiftPrimitive,
    open_action_chance,
    open_action_outcome,
    open_action_roll_digest,
)
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.domain.relationship_promises import (
    ReturnItemTerms,
    build_promise_deadline_schedule,
    create_return_promise,
)
from world_engine.domain.world_constraints import (
    LIVING_WORLD_TIER_PROMOTION_METADATA_KEY,
    LIVING_WORLD_TIER_PROMOTION_POLICY,
    WorldConstraint,
    actor_has_hard_guard,
    applicable_constraints_for_actor,
    collect_upcoming_commitments,
    plan_supporting_tier_promotions,
    plan_persisted_supporting_tier_promotions,
    recommended_beat_interval_days,
    suggest_tier_for_npc,
)
from world_engine.rules.contracts import OpenActionIntent, ProposeRelationshipPartnershipIntent, RuleContext
from world_engine.rules.engine import RuleEngine


def test_backward_compatibility_empty_legacy_components():
    """Empty v3 fields must be excluded from serialized JSON to preserve legacy snapshot hashes."""
    inner_dump = NpcInnerStateComponent().model_dump(mode="json")
    assert "core_memories" not in inner_dump
    assert "public_reputation" not in inner_dump
    assert "pending_echoes" not in inner_dump
    assert "simulation_tier" not in inner_dump
    assert "home_location_id" not in inner_dump

    macro_dump = MacroStateComponent().model_dump(mode="json")
    assert "active_pulses" not in macro_dump
    assert "local_rumors" not in macro_dump
    assert "public_pulse_ids" not in macro_dump
    assert "public_rumor_ids" not in macro_dump


def test_world_pulse_and_local_rumor_macro_evolution_expiry_and_replay():
    region_id, actor_id = uuid4(), uuid4()
    pulse_id, private_pulse_id, rumor_id = uuid4(), uuid4(), uuid4()
    state = WorldState.model_validate(
        {
            "player_id": str(actor_id),
            "current_tick": 1000,
            "entities": {
                str(region_id): {
                    "id": str(region_id),
                    "kind": "place",
                    "name": "老街市集",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(actor_id): {
                    "id": str(actor_id),
                    "kind": "character",
                    "name": "阿青",
                    "location_id": str(region_id),
                },
            },
        }
    )

    public_event = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=1000,
        add_pulse=WorldPulseNote(
            pulse_id=pulse_id,
            text="连绵梅雨让石板路泛着潮气，茶馆里挤满躲雨闲聊的街坊。",
            mood_hint="慵懒怀旧",
            expires_tick=1000 + 7 * 86400,
        ),
        add_rumor=RumorNote(
            rumor_id=rumor_id,
            text="听说北码头昨晚停了一艘挂蓝灯的怪船。",
            updated_tick=1000,
        ),
        reason="梅雨季市井气氛变化。",
    )
    private_event = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=1000,
        add_pulse=WorldPulseNote(
            pulse_id=private_pulse_id,
            text="地下暗渠里悄然聚集了异样雾气。",
            expires_tick=1000 + 7 * 86400,
        ),
        reason="非公开异常脉动。",
        visibility={"policy": "author_only"},
    )

    after = apply_event(apply_event(state, public_event), private_event)
    replayed = apply_event(apply_event(state, public_event), private_event)
    assert state_hash(after) == state_hash(replayed)

    raw_macro = after.entities[region_id].components["macro_state"]
    projected_now = project_public_macro_state(raw_macro, current_tick=1000 + 86400)
    assert projected_now is not None
    assert len(projected_now["active_pulses"]) == 1
    assert projected_now["active_pulses"][0]["pulse_id"] == str(pulse_id)
    assert projected_now["local_rumors"][0]["text"] == "听说北码头昨晚停了一艘挂蓝灯的怪船。"

    # Expired pulses automatically drop out of public projection without mutating history.
    projected_expired = project_public_macro_state(raw_macro, current_tick=1000 + 10 * 86400)
    assert projected_expired is not None
    assert "active_pulses" not in projected_expired
    assert len(projected_expired["local_rumors"]) == 1

    # Context builder surfaces both active_pulses and local_rumors.
    ctx = build_open_action_context(after, actor_id)
    macro_ctx = ctx["location"]["macro_atmosphere"]
    assert macro_ctx["active_pulses"][0]["mood_hint"] == "慵懒怀旧"
    assert "蓝灯" in macro_ctx["local_rumors"][0]


def test_open_action_core_memory_pursuit_reputation_rumor_and_echo_lifecycle():
    world_id, branch_id, command_id = uuid4(), uuid4(), uuid4()
    region_id, actor_id, friend_id = uuid4(), uuid4(), uuid4()
    ruleset_version = "0.1.0"
    start_tick = 10_000
    resolved_tick = start_tick + 600

    state = WorldState.model_validate(
        {
            "player_id": str(actor_id),
            "current_tick": resolved_tick,
            "entities": {
                str(region_id): {
                    "id": str(region_id),
                    "kind": "place",
                    "name": "钟楼广场",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(actor_id): {
                    "id": str(actor_id),
                    "kind": "character",
                    "name": "林舟",
                    "location_id": str(region_id),
                },
                str(friend_id): {
                    "id": str(friend_id),
                    "kind": "character",
                    "name": "沈禾",
                    "location_id": str(region_id),
                },
            },
        }
    )

    actor = state.entities[actor_id]
    chance = open_action_chance(actor, difficulty="standard")
    digest = open_action_roll_digest(
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version=ruleset_version,
    )
    roll = int(digest, 16) % 100 + 1
    outcome = open_action_outcome(roll, chance)
    event_id = uuid5(command_id, f"{ruleset_version}:open_action.resolved")

    event = OpenActionResolvedEvent(
        event_id=event_id,
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version=ruleset_version,
        policy_version=OPEN_ACTION_POLICY,
        actor_id=actor_id,
        location_id=region_id,
        participant_ids=(friend_id,),
        category="craft_repair",
        action_summary="林舟把钟楼广场那台停了十年的老座钟修活了。",
        difficulty="standard",
        started_tick=start_tick,
        resolved_tick=resolved_tick,
        chance_percent=chance,
        roll=roll,
        roll_digest=digest,
        outcome=outcome,
        resulting_mood="畅快",
        resulting_whim="想去听听老钟敲响整点",
        inscribe_core_memory="在沈禾的见证下亲手让停摆十年的钟楼老钟重新走动。",
        evolved_life_pursuit="修复整座城里被遗忘的旧机械与旧记忆",
        reputation_tag="修钟巧手",
        rumor_seed="林舟把钟楼广场那台停了十年的老座钟修活了。",
        echo_seed=PendingEchoSeed(
            target_id=friend_id,
            delay_days=3,
            window_days=10,
            seed_note="沈禾答应三天后带一盒旧齿轮来回礼。",
        ),
        visibility={"policy": "subject_ids", "subject_ids": sorted((str(actor_id), str(friend_id)))},
    )

    after = apply_event(state, event)
    assert state_hash(after) == state_hash(apply_event(state, event))

    actor_inner = NpcInnerStateComponent.model_validate(after.entities[actor_id].components["inner_state"])
    assert actor_inner.core_memories == ["在沈禾的见证下亲手让停摆十年的钟楼老钟重新走动。"]
    assert actor_inner.life_pursuit == "修复整座城里被遗忘的旧机械与旧记忆"
    assert actor_inner.public_reputation == ["修钟巧手"]

    friend_inner = NpcInnerStateComponent.model_validate(after.entities[friend_id].components["inner_state"])
    assert len(friend_inner.pending_echoes) == 1
    assert friend_inner.pending_echoes[0].seed_note == "沈禾答应三天后带一盒旧齿轮来回礼。"

    # Before 3 days: echo is NOT due yet.
    ctx_early = build_open_action_context(after, friend_id)
    assert "due_echoes" not in ctx_early["actor"]["inner_state"]
    # Co-located people see actor's public reputation and location's rumor_seed.
    co_actor = next(p for p in ctx_early["co_located_people"] if p["id"] == str(actor_id))
    assert co_actor["public_reputation"] == ["修钟巧手"]
    assert any("老座钟修活了" in r for r in ctx_early["location"]["macro_atmosphere"]["local_rumors"])

    # After 4 days: echo matures and surfaces in friend's context.
    matured_state = after.model_copy(update={"current_tick": resolved_tick + 4 * 86400})
    ctx_due = build_open_action_context(matured_state, friend_id)
    assert len(ctx_due["actor"]["inner_state"]["due_echoes"]) == 1
    assert "旧齿轮" in ctx_due["actor"]["inner_state"]["due_echoes"][0]["seed_note"]

    # Visibility projection exposes public_reputation without leaking private core_memories or echoes.
    projected = project_player_state(matured_state.model_dump(mode="json"), str(friend_id))
    actor_proj_inner = projected["entities"][str(actor_id)]["components"]["inner_state"]
    assert actor_proj_inner == {"mood": "畅快", "public_reputation": ["修钟巧手"]}


def test_social_tensions_summary_and_visibility_safety():
    place_a, place_b = uuid4(), uuid4()
    actor_id, sister_id, rival_id, hidden_id = uuid4(), uuid4(), uuid4(), uuid4()
    day = 86400
    state = WorldState.model_validate(
        {
            "player_id": str(actor_id),
            "current_tick": 20 * day,
            "entities": {
                str(place_a): {"id": str(place_a), "kind": "place", "name": "南巷"},
                str(place_b): {"id": str(place_b), "kind": "place", "name": "北港"},
                str(actor_id): {"id": str(actor_id), "kind": "character", "name": "周明", "location_id": str(place_a)},
                str(sister_id): {
                    "id": str(sister_id), "kind": "character", "name": "周岚",
                    "location_id": str(place_b), "components": {"public_role": "码头会计"},
                },
                str(rival_id): {
                    "id": str(rival_id), "kind": "character", "name": "赵岳",
                    "location_id": str(place_a), "components": {"public_role": "商会执事"},
                },
                str(hidden_id): {
                    "id": str(hidden_id), "kind": "character", "name": "暗影密探",
                    "location_id": str(place_a), "components": {"hidden": True},
                },
            },
            "relations": [
                {
                    "id": str(uuid4()), "from_id": str(actor_id), "to_id": str(sister_id),
                    "label": "family", "updated_tick": 5 * day,
                    "visibility": {"policy": "subject_ids", "subject_ids": [str(actor_id), str(sister_id)]},
                },
                {
                    "id": str(uuid4()), "from_id": str(actor_id), "to_id": str(rival_id),
                    "label": "rival", "updated_tick": 18 * day,
                    "visibility": {"policy": "public"},
                },
                {
                    "id": str(uuid4()), "from_id": str(actor_id), "to_id": str(hidden_id),
                    "label": "enemy", "updated_tick": 19 * day,
                    "visibility": {"policy": "public"},
                },
            ],
        }
    )

    ctx = build_open_action_context(state, actor_id)
    tensions = ctx["social_tensions"]
    names = {item["name"] for item in tensions}
    assert names == {"周岚", "赵岳"}
    sister_entry = next(item for item in tensions if item["name"] == "周岚")
    assert sister_entry["co_located"] is False
    assert sister_entry["days_since_update"] == 15
    assert "北港" not in str(sister_entry)
    rival_entry = next(item for item in tensions if item["name"] == "赵岳")
    assert rival_entry["co_located"] is True
    assert rival_entry["days_since_update"] == 2


def test_world_constraints_hard_guards_tiers_and_home_anchor():
    home_id, dock_id = uuid4(), uuid4()
    player_id, core_npc_id, passerby_id = uuid4(), uuid4(), uuid4()
    constraints = [
        WorldConstraint(
            text="所有关键NPC不得在常规冲突中意外死亡（自然寿限除外）。",
            scope="tier",
            target_tier="core",
            hard_guards=("no_death",),
        ).model_dump(mode="json"),
        WorldConstraint(
            text="沈禾保持单身，禁止恋爱或结婚。",
            scope="entity",
            target_entity_id=core_npc_id,
            hard_guards=("no_romance",),
        ).model_dump(mode="json"),
        WorldConstraint(
            text="保持现实主义日常基调，不出现超自然魔法。",
            scope="global",
        ).model_dump(mode="json"),
    ]
    state = WorldState.model_validate(
        {
            "player_id": str(player_id),
            "current_tick": 20 * 360 * 86_400,
            "metadata": {"world_constraints": constraints},
            "entities": {
                str(home_id): {"id": str(home_id), "kind": "place", "name": "钟楼南巷"},
                str(dock_id): {"id": str(dock_id), "kind": "place", "name": "北码头"},
                str(player_id): {
                    "id": str(player_id), "kind": "character", "name": "玩家",
                    "location_id": str(dock_id),
                    "components": {"life": {
                        "birth_tick": 0, "lifespan_ticks": 100 * 360 * 86_400,
                        "life_stage": "adult",
                    }},
                },
                str(core_npc_id): {
                    "id": str(core_npc_id),
                    "kind": "character",
                    "name": "沈禾",
                    "location_id": str(dock_id),
                    "components": {
                        "life": {
                            "birth_tick": 0, "lifespan_ticks": 100 * 360 * 86_400,
                            "life_stage": "adult",
                        },
                        "inner_state": NpcInnerStateComponent(
                            simulation_tier="core",
                            home_location_id=home_id,
                        ).model_dump(mode="json"),
                    },
                },
                str(passerby_id): {
                    "id": str(passerby_id),
                    "kind": "character",
                    "name": "老陈",
                    "location_id": str(dock_id),
                    "components": {
                        "inner_state": NpcInnerStateComponent(
                            public_reputation=["热心修船匠"],
                        ).model_dump(mode="json"),
                    },
                },
            },
        }
    )

    # Tier cadence & promotion: core stays core; passerby with reputation promotes to supporting (never core).
    assert recommended_beat_interval_days(state.entities[core_npc_id]) == 3
    assert recommended_beat_interval_days(state.entities[passerby_id]) == 30
    assert suggest_tier_for_npc(state, core_npc_id) == "core"
    assert suggest_tier_for_npc(state, passerby_id) == "supporting"

    # Hard guard: no_death activates combat death protection automatically for core NPC.
    assert actor_has_hard_guard(state, core_npc_id, "no_death") is True
    assert combat_death_protection_enabled(state, state.entities[core_npc_id]) is True
    assert combat_death_protection_enabled(state, state.entities[passerby_id]) is False

    # Context surfaces world_constraints, simulation_tier, and home_location outing status.
    ctx = build_open_action_context(state, core_npc_id)
    assert len(applicable_constraints_for_actor(state, core_npc_id)) == 3
    assert len(ctx["world_constraints"]) == 3
    assert ctx["actor"]["inner_state"]["simulation_tier"] == "core"
    assert ctx["actor"]["inner_state"]["home_location"] == {
        "id": str(home_id),
        "name": "钟楼南巷",
        "currently_at_home": False,
    }

    # Hard guard: no_romance blocks both romantic OpenActionIntent and partnership proposals in RuleEngine.
    engine = RuleEngine()
    rule_ctx = RuleContext(
        world_id=uuid4(),
        branch_id=uuid4(),
        command_id=uuid4(),
        actor_id=player_id,
        ruleset_version="0.1.0",
    )
    partnership_res = engine.evaluate(
        state,
        ProposeRelationshipPartnershipIntent(partner_id=core_npc_id),
        rule_ctx,
    )
    assert partnership_res.outcome.status == "rejected"
    assert partnership_res.outcome.code == "world_constraint_no_romance"

    romantic_open = OpenActionIntent(
        category="social_gathering",
        action_summary="在码头向沈禾表白试探",
        difficulty="standard",
        duration_seconds=300,
        participant_ids=(core_npc_id,),
        on_success=OpenOutcomePrimitives(
            relation_labels=(
                RelationLabelShiftPrimitive(target_id=core_npc_id, new_label="romantic_interest", reason="互生情愫"),
            ),
        ),
        on_partial=OpenOutcomePrimitives(),
        on_failure=OpenOutcomePrimitives(),
    )
    open_res = engine.evaluate(state, romantic_open, rule_ctx)
    assert open_res.outcome.status == "rejected"
    assert open_res.outcome.code == "open_action_constraint_no_romance"


def test_connected_places_travel_envelope_and_supporting_tier_promotion_planner():
    home_id, dock_id = uuid4(), uuid4()
    player_id, core_npc_id, passerby_id = uuid4(), uuid4(), uuid4()
    state = WorldState.model_validate(
        {
            "player_id": str(player_id),
            "entities": {
                str(home_id): {
                    "id": str(home_id),
                    "kind": "place",
                    "name": "老街",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(dock_id): {
                    "id": str(dock_id),
                    "kind": "place",
                    "name": "北码头",
                    "components": {
                        "place": {
                            "place_type": "site",
                            "routes": [{
                                "route_id": str(uuid4()),
                                "from_place_id": str(dock_id),
                                "to_place_id": str(home_id),
                                "travel_ticks": 1800,
                                "is_open": True,
                            }],
                        }
                    },
                },
                str(player_id): {"id": str(player_id), "kind": "character", "name": "玩家", "location_id": str(dock_id)},
                str(core_npc_id): {
                    "id": str(core_npc_id),
                    "kind": "character",
                    "name": "沈禾",
                    "location_id": str(dock_id),
                    "components": {
                        "inner_state": NpcInnerStateComponent(
                            simulation_tier="core",
                            home_location_id=home_id,
                        ).model_dump(mode="json"),
                    },
                },
                str(passerby_id): {
                    "id": str(passerby_id),
                    "kind": "character",
                    "name": "老陈",
                    "location_id": str(dock_id),
                    "components": {
                        "inner_state": NpcInnerStateComponent(
                            public_reputation=["热心修船匠"],
                        ).model_dump(mode="json"),
                    },
                },
            },
        }
    )

    ctx = build_open_action_context(state, core_npc_id)
    assert ctx["location"]["connected_places"] == [
        {"id": str(home_id), "name": "老街", "is_home": True},
    ]

    envelope = OpenActionAdjudicationEnvelope(
        decision="travel",
        reason="看完怪船准备回老街把听来的消息讲给街坊。",
        travel_destination_id=home_id,
        carried_rumor="沈禾回老街说北码头那艘蓝灯船其实装满了旧钟零件。",
    )
    assert envelope.decision == "travel"
    assert envelope.travel_destination_id == home_id

    promotions = plan_supporting_tier_promotions(state, first_tick=86400, max_supporting=4)
    assert len(promotions) == 1
    promoted_id, schedule = promotions[0]
    assert promoted_id == passerby_id
    assert schedule.payload["check_every_days"] == 10


def test_supporting_tier_promotion_is_a_replayable_persistent_state_transition():
    place_id, player_id, established_id, passerby_id = (uuid4() for _ in range(4))
    day = 86_400
    state = WorldState.model_validate(
        {
            "player_id": str(player_id),
            "current_tick": 5 * day,
            "metadata": {
                LIVING_WORLD_TIER_PROMOTION_METADATA_KEY: LIVING_WORLD_TIER_PROMOTION_POLICY,
            },
            "entities": {
                str(place_id): {"id": str(place_id), "kind": "place", "name": "老街"},
                str(player_id): {
                    "id": str(player_id), "kind": "character", "name": "玩家",
                    "location_id": str(place_id),
                },
                str(established_id): {
                    "id": str(established_id), "kind": "character", "name": "沈禾",
                    "location_id": str(place_id),
                    "components": {"inner_state": NpcInnerStateComponent(
                        simulation_tier="supporting",
                    ).model_dump(mode="json")},
                },
                str(passerby_id): {
                    "id": str(passerby_id), "kind": "character", "name": "老陈",
                    "location_id": str(place_id),
                    "components": {"inner_state": NpcInnerStateComponent(
                        public_reputation=["热心修船匠"], revision=4,
                    ).model_dump(mode="json")},
                },
            },
        }
    )
    world_id, branch_id, command_id = uuid4(), uuid4(), uuid4()

    # The cap includes already-supporting NPCs, and a candidate can never jump to core.
    assert plan_persisted_supporting_tier_promotions(
        state,
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version="1.0.0",
        max_supporting=1,
    ) == []
    promotions = plan_persisted_supporting_tier_promotions(
        state,
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version="1.0.0",
        max_supporting=2,
    )
    assert len(promotions) == 1
    promotion = promotions[0]
    assert isinstance(promotion, NpcSimulationTierPromotedEvent)
    assert promotion.actor_id == passerby_id
    assert promotion.schedule.payload["check_every_days"] == 10
    assert promotion.schedule.repeat_ticks == day * 10
    assert promotion.schedule.due_tick == state.current_tick + day * 10
    assert promotions == plan_persisted_supporting_tier_promotions(
        state,
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version="1.0.0",
        max_supporting=2,
    )

    after = apply_event(state, promotion)
    replayed = apply_event(state, promotion)
    assert state_hash(after) == state_hash(replayed)
    inner = NpcInnerStateComponent.model_validate(after.entities[passerby_id].components["inner_state"])
    assert inner.simulation_tier == "supporting"
    assert inner.revision == 5
    assert inner.last_event_id == promotion.event_id
    legacy_metadata = dict(state.metadata)
    legacy_metadata.pop(LIVING_WORLD_TIER_PROMOTION_METADATA_KEY)
    legacy = state.model_copy(update={"metadata": legacy_metadata})
    with pytest.raises(InvalidEvent, match="explicit living-world opt-in"):
        apply_event(legacy, promotion)
    assert not plan_persisted_supporting_tier_promotions(
        after,
        world_id=world_id,
        branch_id=branch_id,
        command_id=uuid4(),
        ruleset_version="1.0.0",
        max_supporting=2,
    )


def test_upcoming_commitments_conflict_detection_and_interrupt_envelope():
    place_id = uuid4()
    player_id, yy_id, stranger_id = uuid4(), uuid4(), uuid4()
    day = 86400
    now = 10 * day
    meeting_tick = 13 * day
    echo_tick = 15 * day
    long_span_echo_tick = now + 400 * day
    promisee_account_id = uuid4()
    promise = create_return_promise(
        promise_id=uuid4(),
        promisor_id=player_id,
        promisee_id=yy_id,
        private_text="答应在一百八十天内把借来的灵草还给 YY。",
        terms=ReturnItemTerms(
            resource_id="core.herb",
            quantity="1",
            promisee_account_id=promisee_account_id,
        ),
        created_tick=now,
        deadline_tick=now + 180 * day,
    )
    state = WorldState.model_validate(
        {
            "player_id": str(player_id),
            "current_tick": now,
            "entities": {
                str(place_id): {"id": str(place_id), "kind": "place", "name": "茶馆"},
                str(player_id): {
                    "id": str(player_id),
                    "kind": "character",
                    "name": "玩家",
                    "location_id": str(place_id),
                    "components": {
                        "inner_state": NpcInnerStateComponent(
                            pending_echoes=[
                                {
                                    "echo_id": str(uuid4()),
                                    "initiator_id": str(yy_id),
                                    "target_id": str(player_id),
                                    "trigger_after_tick": echo_tick,
                                    "expires_tick": echo_tick + 7 * day,
                                    "seed_note": "YY 会在五天后顺路来茶馆拿回借出的书。",
                                },
                                {
                                    "echo_id": str(uuid4()),
                                    "initiator_id": str(yy_id),
                                    "target_id": str(player_id),
                                    "trigger_after_tick": long_span_echo_tick,
                                    "expires_tick": long_span_echo_tick + 30 * day,
                                    "seed_note": "一年多后的山门大比之约。",
                                },
                            ],
                        ).model_dump(mode="json"),
                    },
                },
                str(yy_id): {"id": str(yy_id), "kind": "character", "name": "YY", "location_id": str(place_id)},
                str(stranger_id): {"id": str(stranger_id), "kind": "character", "name": "路人", "location_id": str(place_id)},
            },
            "relationship_invitations": [
                {
                    "invitation_id": str(uuid4()),
                    "proposer_id": str(player_id),
                    "invitee_id": str(yy_id),
                    "status": "accepted",
                    "proposed_tick": 9 * day,
                    "updated_tick": 9 * day + 600,
                    "revision": 2,
                    "meeting": {"venue_id": str(place_id), "start_tick": meeting_tick, "end_tick": meeting_tick + 600},
                },
                {
                    "invitation_id": str(uuid4()),
                    "proposer_id": str(yy_id),
                    "invitee_id": str(stranger_id),
                    "status": "accepted",
                    "proposed_tick": 9 * day,
                    "updated_tick": 9 * day + 600,
                    "revision": 2,
                    "meeting": {"venue_id": str(place_id), "start_tick": 12 * day, "end_tick": 12 * day + 600},
                },
            ],
            "relationship_promises": [promise.model_dump(mode="json")],
            "scheduled_events": [build_promise_deadline_schedule(promise).model_dump(mode="json")],
            "resources": {
                str(promisee_account_id): {
                    "resource_id": "core.herb", "balance": "0", "owner_id": str(yy_id),
                    "account_type": "holder",
                },
            },
        }
    )

    # Explicit short horizon still filters if requested; default (None) captures multi-year commitments too.
    short_commitments = collect_upcoming_commitments(state, player_id, horizon_days=10)
    assert [item["kind"] for item in short_commitments] == ["meeting", "echo"]

    all_commitments = collect_upcoming_commitments(state, player_id)
    assert [item["kind"] for item in all_commitments] == ["meeting", "echo", "promise", "echo"]
    assert all_commitments[0]["due_tick"] == meeting_tick
    assert all_commitments[0]["counterparty_name"] == "YY"
    assert all_commitments[0]["in_days"] == 3.0
    assert all_commitments[2]["due_tick"] == promise.deadline_tick + 1
    assert all_commitments[2]["in_days"] == 180.0
    assert all_commitments[3]["in_days"] == 400.0
    assert "in_years" in all_commitments[3]

    ctx = build_open_action_context(state, player_id)
    assert len(ctx["upcoming_commitments"]) == 4

    # Older snapshots without the optional promise list or v3 inner-state
    # fields still produce an empty, valid commitment projection.
    legacy = WorldState.model_validate(
        {
            "player_id": str(player_id),
            "current_tick": now,
            "entities": {
                str(player_id): {"id": str(player_id), "kind": "character", "name": "玩家"},
            },
        }
    )
    assert collect_upcoming_commitments(legacy, player_id) == []

    interrupt_env = OpenActionAdjudicationEnvelope(
        decision="interrupt",
        reason="三天后你与 YY 早有约在先，推进到第三天时 YY 按约找上门来。",
        interrupt_at_tick=meeting_tick,
        conflict_resolution="interrupt_before_completion",
    )
    assert interrupt_env.decision == "interrupt"
    assert interrupt_env.interrupt_at_tick == meeting_tick



