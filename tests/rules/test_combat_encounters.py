from __future__ import annotations

from uuid import UUID, uuid4, uuid5

import pytest

from world_engine.application.actions import action_scene
from world_engine.domain.combat import (
    COMBAT_ATTACK_POLICY_COVER,
    COMBAT_ATTACK_POLICY_V1,
    COMBAT_ATTACK_ROLL_LABEL,
    combat_attack_chance,
    combat_covered_attack_chance,
    combat_roll_digest,
    combat_roll_value,
)
from world_engine.domain.components import CombatCoverComponent
from world_engine.domain.combat_validation import validate_combat_batch
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.gameplay_events import (
    CombatCoverResolvedEvent,
    CombatExchangeResolvedEvent,
    CombatRetreatResolvedEvent,
    DamageAppliedEvent,
    MovementCompletedEvent,
)
from world_engine.domain.models import TimeAdvancedEvent, WorldEntity, WorldState
from world_engine.domain.reducers import apply_event
from world_engine.rules import RuleContext, RuleEngine


def _state(
    *, destination_hidden: bool = False, route_risk: str = "0", opponent_health: int = 1000,
    protection: bool | None = None, opponent_is_player: bool = False, actor_lifespan: int | None = None,
):
    location_id, destination_id, route_id, actor_id, opponent_id = (uuid4() for _ in range(5))
    state = WorldState.model_validate({
        "player_id": str(opponent_id if opponent_is_player else actor_id),
        "entities": {
            str(location_id): {
                "id": str(location_id),
                "kind": "place",
                "components": {"place": {"place_type": "site", "routes": [{
                    "route_id": str(route_id),
                    "from_place_id": str(location_id),
                    "to_place_id": str(destination_id),
                    "travel_ticks": 3600,
                    "risk": route_risk,
                }] }},
            },
            str(destination_id): {
                "id": str(destination_id),
                "kind": "place",
                "name": "South Road",
                "components": {
                    "place": {"place_type": "site", "access_policy": "open"},
                    **({"hidden": True} if destination_hidden else {}),
                },
            },
            str(actor_id): {
                "id": str(actor_id),
                "kind": "character",
                "name": "Aster",
                "location_id": str(location_id),
                "components": {
                    "health": {"current": 80, "maximum": 100},
                    "capabilities": {"grants": ["world.travel"], "restrictions": []},
                    "skills": {"skills": {"skill.combat": {"level": "20"}}},
                    **({"life": {"birth_tick": 0, "lifespan_ticks": actor_lifespan}} if actor_lifespan else {}),
                },
            },
            str(opponent_id): {
                "id": str(opponent_id),
                "kind": "character",
                "name": "Bran",
                "location_id": str(location_id),
                "components": {
                    "health": {"current": opponent_health, "maximum": 1000},
                    **({"capabilities": {"combat_death_protection": protection}} if protection is not None else {}),
                },
            },
        },
    })
    return state, location_id, destination_id, route_id, actor_id, opponent_id


def _context(actor_id: UUID, command_id: UUID) -> RuleContext:
    return RuleContext(
        world_id=UUID(int=1),
        branch_id=UUID(int=2),
        command_id=command_id,
        actor_id=actor_id,
        ruleset_version="1.0.0",
    )


def _replay(state: WorldState, events):
    current = state
    for event in events:
        current = apply_event(current, event)
    return current


def _local_character(ident: UUID, location_id: UUID, name: str) -> WorldEntity:
    return WorldEntity(
        id=ident,
        kind="character",
        name=name,
        location_id=location_id,
        components={"health": {"current": 1000, "maximum": 1000}},
    )


def test_attack_persists_the_seeded_exchange_and_symmetric_encounter_state():
    state, location_id, _, _, actor_id, opponent_id = _state()
    command_id = UUID(int=3)
    context = _context(actor_id, command_id)
    result = RuleEngine().evaluate(state, {"kind": "attack", "target_id": str(opponent_id)}, context)

    exchanges = [event for event in result.events if isinstance(event, CombatExchangeResolvedEvent)]
    assert len(exchanges) == 1
    exchange = exchanges[0]
    assert exchange.world_id == context.world_id
    assert exchange.branch_id == context.branch_id
    assert exchange.command_id == command_id
    assert exchange.location_id == location_id
    assert exchange.roll == result.rolls[0].value
    assert exchange.roll_digest == result.rolls[0].digest
    assert exchange.outcome == result.rolls[0].outcome
    assert exchange.encounter_status == "active"
    after = _replay(state, result.events)
    actor_encounter = after.entities[actor_id].components["combat_encounter"]
    opponent_encounter = after.entities[opponent_id].components["combat_encounter"]
    assert actor_encounter["encounter_id"] == opponent_encounter["encounter_id"] == str(exchange.encounter_id)
    assert actor_encounter["opponent_id"] == str(opponent_id)
    assert opponent_encounter["opponent_id"] == str(actor_id)
    assert actor_encounter["exchange_count"] == opponent_encounter["exchange_count"] == 1
    assert actor_encounter["status"] == opponent_encounter["status"] == "active"
    if exchange.outcome == "hit":
        damage = next(event for event in result.events if isinstance(event, DamageAppliedEvent))
        assert damage.event_id == exchange.damage_event_id
        assert damage.source_event_ids == [exchange.event_id]
        assert damage.target_id == opponent_id

    validate_combat_batch(
        result.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=command_id,
        ruleset_version=context.ruleset_version,
        actor_id=actor_id,
        command_type="action.attack",
        command_payload={"kind": "attack", "target_id": str(opponent_id), "weapon_resource_id": None},
        state=state,
    )


@pytest.mark.parametrize(("protection", "opponent_is_player", "expected_status", "expected_code"), [
    (None, False, "dead", "attack_hit"),
    (False, False, "dead", "attack_hit"),
    (True, True, "dead", "attack_hit"),
    (True, False, "incapacitated", "combat_target_incapacitated"),
])
def test_lethal_attack_ends_encounter_with_opt_in_protection_for_npcs_only(
    protection, opponent_is_player, expected_status, expected_code,
):
    state, _, _, route_id, actor_id, opponent_id = _state(
        opponent_health=6, protection=protection, opponent_is_player=opponent_is_player,
    )
    engine = RuleEngine()
    context = _context(actor_id, UUID(int=400))
    intent = {"kind": "attack", "target_id": str(opponent_id)}
    result = engine.evaluate(state, intent, context)

    assert result.outcome.code == expected_code
    exchange = next(event for event in result.events if isinstance(event, CombatExchangeResolvedEvent))
    assert exchange.damage == 6
    assert exchange.encounter_status == "resolved"
    validate_combat_batch(
        result.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        ruleset_version=context.ruleset_version,
        actor_id=actor_id,
        command_type="action.attack",
        command_payload=intent,
        state=state,
    )
    after = _replay(state, result.events)
    opponent = after.entities[opponent_id]
    assert opponent.status == expected_status
    assert opponent.components["combat_encounter"]["status"] == "resolved"
    assert after.entities[actor_id].components["combat_encounter"]["status"] == "resolved"
    health = opponent.components["health"]
    if expected_status == "dead":
        assert health["current"] == 0
        assert "target_incapacitated" not in result.outcome.details
        return

    assert result.outcome.details["target_incapacitated"] is True
    assert health["current"] == 1
    assert health["incapacitating_injury_id"] == health["injuries"][0]["injury_id"]
    assert engine.evaluate(after, intent, context).outcome.code == "target_unavailable"
    blocked = engine.evaluate(after, {"kind": "wait", "duration_ticks": 100}, _context(opponent_id, UUID(int=402)))
    assert blocked.outcome.code == "actor_incapacitated"
    assert blocked.events == []
    departure = engine.evaluate_travel_departure(after, route_id, _context(opponent_id, UUID(int=403)))
    assert departure.outcome.code == "actor_incapacitated"
    assert departure.events == []


@pytest.mark.parametrize(("opponent_health", "command_number", "expected_code", "expected_health"), [
    (6, 401, "attack_missed", 6),
    (7, 400, "attack_hit", 1),
])
def test_protected_active_npc_keeps_active_encounter_after_miss_or_nonlethal_hit(
    opponent_health, command_number, expected_code, expected_health,
):
    state, _, _, _, actor_id, opponent_id = _state(opponent_health=opponent_health, protection=True)
    result = RuleEngine().evaluate(
        state, {"kind": "attack", "target_id": str(opponent_id)}, _context(actor_id, UUID(int=command_number)),
    )
    assert result.outcome.code == expected_code
    assert "target_incapacitated" not in result.outcome.details
    opponent = _replay(state, result.events).entities[opponent_id]
    assert opponent.status == "active"
    assert opponent.components["combat_encounter"]["status"] == "active"
    assert opponent.components["health"]["current"] == expected_health


def test_attack_reports_actor_lifespan_expiration_alongside_target_incapacitation():
    state, _, _, _, actor_id, opponent_id = _state(opponent_health=6, protection=True, actor_lifespan=10)
    result = RuleEngine().evaluate(
        state, {"kind": "attack", "target_id": str(opponent_id)}, _context(actor_id, UUID(int=400)),
    )

    assert result.outcome.status == "partial"
    assert result.outcome.code == "lifespan_expired"
    assert result.outcome.details["target_incapacitated"] is True
    after = _replay(state, result.events)
    assert after.entities[actor_id].status == "dead"
    assert after.entities[opponent_id].status == "incapacitated"


def test_follow_up_attack_advances_the_same_encounter_and_ordinary_move_is_rejected():
    state, location_id, destination_id, _route_id, actor_id, opponent_id = _state()
    engine = RuleEngine()
    first = engine.evaluate(state, {"kind": "attack", "target_id": str(opponent_id)}, _context(actor_id, UUID(int=4)))
    after_first = _replay(state, first.events)
    first_component = after_first.entities[actor_id].components["combat_encounter"]

    move = engine.evaluate(after_first, {"kind": "move", "destination_id": str(destination_id)}, _context(actor_id, UUID(int=5)))
    assert move.outcome.code == "combat_encounter_active"
    assert move.events == []
    assert move.elapsed_ticks == 0

    second = engine.evaluate(after_first, {"kind": "attack", "target_id": str(opponent_id)}, _context(actor_id, UUID(int=6)))
    assert second.outcome.status != "rejected"
    second_exchange = next(event for event in second.events if isinstance(event, CombatExchangeResolvedEvent))
    assert second_exchange.encounter_id == UUID(first_component["encounter_id"])
    assert second_exchange.exchange_number == 2
    after_second = _replay(after_first, second.events)
    assert after_second.entities[actor_id].components["combat_encounter"]["exchange_count"] == 2
    assert after_second.entities[opponent_id].components["combat_encounter"]["exchange_count"] == 2
    assert after_second.entities[actor_id].location_id == location_id


def test_cover_is_one_shot_bound_to_its_encounter_and_has_a_real_effect():
    state, location_id, _, _, actor_id, target_id = _state()
    other_actor_id, other_target_id, protector_id = uuid4(), uuid4(), uuid4()
    state = state.model_copy(update={
        "entities": {
            **state.entities,
            other_actor_id: _local_character(other_actor_id, location_id, "Cato"),
            other_target_id: _local_character(other_target_id, location_id, "Dara"),
            protector_id: _local_character(protector_id, location_id, "Eli"),
        },
    })
    engine = RuleEngine()
    first = engine.evaluate(state, {"kind": "attack", "target_id": str(target_id)},
                            _context(actor_id, UUID(int=10)))
    engaged = _replay(state, first.events)
    other = engine.evaluate(engaged, {"kind": "attack", "target_id": str(other_target_id)},
                            _context(other_actor_id, UUID(int=11)))
    engaged = _replay(engaged, other.events)

    scene = action_scene(engaged.model_dump(mode="json"), str(protector_id), authoritative=engaged)
    choices = scene.get("combat_cover_options")
    assert choices is not None
    assert {row["protected_id"] for row in choices["targets"]} == {
        str(actor_id), str(target_id), str(other_actor_id), str(other_target_id),
    }
    selected = next(row for row in choices["targets"] if row["protected_id"] == str(target_id))
    command_id = UUID(int=12)
    context = _context(protector_id, command_id)
    intent = {"kind": "cover_ally", "protected_id": str(target_id)}
    cover = engine.evaluate(engaged, intent, context)
    assert cover.outcome.code == "combat_cover_registered"
    assert cover.elapsed_ticks == 10
    event = next(row for row in cover.events if isinstance(row, CombatCoverResolvedEvent))
    assert event.encounter_id == UUID(engaged.entities[target_id].components["combat_encounter"]["encounter_id"])
    assert event.opponent_id == actor_id
    validate_combat_batch(
        cover.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=command_id,
        ruleset_version=context.ruleset_version,
        actor_id=protector_id,
        command_type="action.cover_ally",
        command_payload=intent,
        state=engaged,
    )
    covered = _replay(engaged, cover.events)
    active_cover = CombatCoverComponent.model_validate(covered.entities[target_id].components["combat_cover"])
    assert active_cover.active
    assert active_cover.protector_id == protector_id
    assert active_cover.placed_tick == covered.current_tick
    assert active_cover.expires_tick == covered.current_tick + 300
    assert selected["opponent_id"] == str(actor_id)

    # An attack in a different active pair at the same location keeps its old policy.
    unrelated_base = combat_attack_chance(covered.entities[other_actor_id], covered.entities[other_target_id])
    unrelated = engine.evaluate(
        covered,
        {"kind": "attack", "target_id": str(other_target_id)},
        _context(other_actor_id, UUID(int=13)),
    )
    unrelated_exchange = next(row for row in unrelated.events if isinstance(row, CombatExchangeResolvedEvent))
    assert unrelated_exchange.policy_version == COMBAT_ATTACK_POLICY_V1
    assert unrelated_exchange.chance_percent == unrelated_base
    after_unrelated = _replay(covered, unrelated.events)
    assert after_unrelated.entities[target_id].components["combat_cover"]["active"] is True

    base_chance = combat_attack_chance(after_unrelated.entities[actor_id], after_unrelated.entities[target_id])
    covered_chance = combat_covered_attack_chance(base_chance)
    roll_command = next(
        UUID(int=1000 + number) for number in range(100_000)
        if covered_chance < combat_roll_value(combat_roll_digest(
            world_id=UUID(int=1), branch_id=UUID(int=2), command_id=UUID(int=1000 + number),
            ruleset_version="1.0.0", label=COMBAT_ATTACK_ROLL_LABEL,
        ), 100) <= base_chance
    )
    targeted = engine.evaluate(
        after_unrelated,
        {"kind": "attack", "target_id": str(target_id)},
        _context(actor_id, roll_command),
    )
    targeted_exchange = next(row for row in targeted.events if isinstance(row, CombatExchangeResolvedEvent))
    assert targeted_exchange.policy_version == COMBAT_ATTACK_POLICY_COVER
    assert targeted_exchange.chance_percent == covered_chance
    assert targeted_exchange.outcome == "miss"
    after_targeted = _replay(after_unrelated, targeted.events)
    assert after_targeted.entities[target_id].components["health"]["current"] == 1000
    assert after_targeted.entities[target_id].components["combat_cover"]["active"] is False

    next_attack = engine.evaluate(
        after_targeted,
        {"kind": "attack", "target_id": str(target_id)},
        _context(actor_id, UUID(int=200000)),
    )
    next_exchange = next(row for row in next_attack.events if isinstance(row, CombatExchangeResolvedEvent))
    assert next_exchange.policy_version == COMBAT_ATTACK_POLICY_V1
    assert next_exchange.chance_percent == base_chance


def _covered_active_encounter(command_offset: int = 0):
    state, location_id, destination_id, route_id, actor_id, opponent_id = _state()
    protector_id = uuid4()
    state = state.model_copy(update={
        "entities": {
            **state.entities,
            protector_id: _local_character(protector_id, location_id, "Mira"),
        },
    })
    engine = RuleEngine()
    attack = engine.evaluate(state, {"kind": "attack", "target_id": str(opponent_id)},
                             _context(actor_id, UUID(int=30 + command_offset)))
    engaged = _replay(state, attack.events)
    cover = engine.evaluate(engaged, {"kind": "cover_ally", "protected_id": str(opponent_id)},
                            _context(protector_id, UUID(int=31 + command_offset)))
    covered = _replay(engaged, cover.events)
    return engine, covered, location_id, destination_id, route_id, actor_id, opponent_id, protector_id


def test_truce_acceptance_clears_the_matching_cover():
    engine, covered, _location, _destination, _route, actor, opponent, _protector = _covered_active_encounter(0)
    last_event_id = UUID(covered.entities[actor].components["combat_encounter"]["last_event_id"])
    offer = engine.evaluate(
        covered, {"kind": "offer_combat_truce", "expected_last_event_id": str(last_event_id)},
        _context(actor, UUID(int=32)),
    )
    offered = _replay(covered, offer.events)
    offer_id = offer.events[0].resulting_offer.offer_id
    acceptance = engine.evaluate(
        offered, {"kind": "resolve_combat_truce", "offer_id": str(offer_id), "operation": "accept"},
        _context(opponent, UUID(int=33)),
    )
    after = _replay(offered, acceptance.events)
    assert after.entities[opponent].components["combat_encounter"]["status"] == "resolved"
    assert after.entities[opponent].components["combat_cover"]["active"] is False


def test_retreat_clears_the_matching_cover_when_movement_resolves_the_encounter():
    engine, covered, _location, destination, route, actor, opponent, _protector = _covered_active_encounter(2)
    retreat = engine.evaluate(
        covered,
        {"kind": "retreat", "destination_id": str(destination), "route_id": str(route)},
        _context(actor, UUID(int=34)),
    )
    after = _replay(covered, retreat.events)
    assert after.entities[actor].location_id == destination
    assert after.entities[actor].components["combat_encounter"]["status"] == "retreated"
    assert after.entities[opponent].components["combat_encounter"]["status"] == "retreated"
    assert after.entities[opponent].components["combat_cover"]["active"] is False


def test_retreat_uses_the_existing_route_and_closes_the_active_encounter():
    state, location_id, destination_id, route_id, actor_id, opponent_id = _state()
    engine = RuleEngine()
    attack = engine.evaluate(state, {"kind": "attack", "target_id": str(opponent_id)}, _context(actor_id, UUID(int=7)))
    engaged = _replay(state, attack.events)
    command_id = UUID(int=8)
    context = _context(actor_id, command_id)
    retreat = engine.evaluate(
        engaged,
        {"kind": "retreat", "destination_id": str(destination_id), "route_id": str(route_id)},
        context,
    )

    assert retreat.outcome.code == "retreated"
    assert retreat.elapsed_ticks == 3600
    retreat_event = next(event for event in retreat.events if isinstance(event, CombatRetreatResolvedEvent))
    movement = next(event for event in retreat.events if isinstance(event, MovementCompletedEvent))
    assert retreat.events.index(retreat_event) < retreat.events.index(movement)
    assert retreat_event.route_id == movement.route_id == route_id
    assert retreat_event.from_place_id == location_id
    assert retreat_event.to_place_id == destination_id
    after = _replay(engaged, retreat.events)
    assert after.entities[actor_id].location_id == destination_id
    assert after.entities[opponent_id].location_id == location_id
    assert after.entities[actor_id].components["combat_encounter"]["status"] == "retreated"
    assert after.entities[opponent_id].components["combat_encounter"]["status"] == "retreated"
    validate_combat_batch(
        retreat.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=command_id,
        ruleset_version=context.ruleset_version,
        actor_id=actor_id,
        command_type="action.retreat",
        command_payload={"kind": "retreat", "destination_id": str(destination_id), "route_id": str(route_id)},
        state=engaged,
    )


def test_retreat_does_not_bypass_hidden_destination_or_route_hazards():
    hidden_state, _, destination_id, route_id, actor_id, opponent_id = _state(destination_hidden=True)
    engine = RuleEngine()
    attack = engine.evaluate(hidden_state, {"kind": "attack", "target_id": str(opponent_id)}, _context(actor_id, UUID(int=9)))
    engaged = _replay(hidden_state, attack.events)
    hidden_retreat = engine.evaluate(
        engaged,
        {"kind": "retreat", "destination_id": str(destination_id), "route_id": str(route_id)},
        _context(actor_id, UUID(int=10)),
    )
    assert hidden_retreat.outcome.code == "destination_unseen"
    assert hidden_retreat.events == []

    # A forged event batch cannot use the same hidden destination via the
    # reducer path either; only the existing observed/open-route rules apply.
    active = next(event for event in attack.events if isinstance(event, CombatExchangeResolvedEvent))
    actor_encounter = engaged.entities[actor_id].components["combat_encounter"]
    opponent_encounter = engaged.entities[opponent_id].components["combat_encounter"]
    command_id = UUID(int=101)
    arrival_tick = engaged.current_tick + 3600
    event = CombatRetreatResolvedEvent(
        event_id=uuid5(command_id, "1.0.0:combat.retreat"),
        world_id=active.world_id,
        branch_id=active.branch_id,
        command_id=command_id,
        ruleset_version="1.0.0",
        encounter_id=active.encounter_id,
        actor_id=actor_id,
        opponent_id=opponent_id,
        route_id=route_id,
        from_place_id=engaged.entities[actor_id].location_id,
        to_place_id=destination_id,
        expected_actor_encounter_revision=actor_encounter["revision"],
        expected_opponent_encounter_revision=opponent_encounter["revision"],
        started_tick=engaged.current_tick,
        arrived_tick=arrival_tick,
        visibility={"policy": "subject_ids", "subject_ids": sorted((str(actor_id), str(opponent_id)))},
    )
    advanced = apply_event(engaged, TimeAdvancedEvent(to_tick=arrival_tick))
    with pytest.raises(InvalidEvent, match="undiscovered destination"):
        apply_event(advanced, event)

    risky_state, location_id, destination_id, route_id, actor_id, opponent_id = _state(route_risk="1")
    attack = engine.evaluate(risky_state, {"kind": "attack", "target_id": str(opponent_id)}, _context(actor_id, UUID(int=11)))
    engaged = _replay(risky_state, attack.events)
    retreat = engine.evaluate(
        engaged,
        {"kind": "retreat", "destination_id": str(destination_id), "route_id": str(route_id)},
        _context(actor_id, UUID(int=12)),
    )
    assert retreat.outcome.code == "retreat_interrupted"
    after = _replay(engaged, retreat.events)
    assert after.entities[actor_id].location_id == location_id
    assert after.entities[actor_id].components["health"]["current"] < 80
    assert after.entities[actor_id].components["health"]["injuries"]
    assert after.entities[actor_id].components["combat_encounter"]["status"] == "active"
    assert after.entities[opponent_id].components["combat_encounter"]["status"] == "active"


def test_commit_batch_hook_requires_attack_command_and_matching_hit_damage():
    state, _, _, _, actor_id, opponent_id = _state()
    engine = RuleEngine()
    result = None
    context = None
    for command_number in range(200, 400):
        context = _context(actor_id, UUID(int=command_number))
        candidate = engine.evaluate(state, {"kind": "attack", "target_id": str(opponent_id)}, context)
        exchange = next(event for event in candidate.events if isinstance(event, CombatExchangeResolvedEvent))
        if exchange.outcome == "hit":
            result = candidate
            break
    assert result is not None and context is not None
    with pytest.raises(InvalidEvent, match="attack action"):
        validate_combat_batch(
            result.events,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            actor_id=actor_id,
            command_type="action.move",
            command_payload={"kind": "attack", "target_id": str(opponent_id), "weapon_resource_id": None},
            state=state,
        )
    without_damage = [event for event in result.events if not isinstance(event, DamageAppliedEvent)]
    with pytest.raises(InvalidEvent, match="matching damage event"):
        validate_combat_batch(
            without_damage,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            actor_id=actor_id,
            command_type="action.attack",
            command_payload={"kind": "attack", "target_id": str(opponent_id), "weapon_resource_id": None},
            state=state,
        )


def test_combat_event_hash_and_encounter_transition_are_checked_during_replay():
    state, _, _, _, actor_id, opponent_id = _state()
    attack = RuleEngine().evaluate(state, {"kind": "attack", "target_id": str(opponent_id)}, _context(actor_id, UUID(int=13)))
    event = next(event for event in attack.events if isinstance(event, CombatExchangeResolvedEvent))
    tampered_roll = event.model_copy(update={"roll": event.roll % 100 + 1})
    with pytest.raises(InvalidEvent, match="deterministic command seed|roll and chance"):
        apply_event(state, tampered_roll)

    after = _replay(state, attack.events)
    stale = event.model_copy(update={"expected_actor_encounter_revision": 7})
    with pytest.raises(InvalidEvent, match="revision is stale"):
        apply_event(after, stale)


def test_attack_with_weapon_applies_hit_and_damage_bonuses_and_replays_cleanly():
    from world_engine.domain.combat import (
        COMBAT_ATTACK_POLICY,
        COMBAT_WEAPON_DAMAGE_BONUS,
        COMBAT_WEAPON_HIT_BONUS,
        combat_attack_chance,
        combat_damage,
    )

    state, _, _, _, actor_id, opponent_id = _state()
    weapon_id = "weapon.iron_dagger"
    holder_id = str(uuid4())
    sink_id = str(uuid4())
    payload = state.model_dump(mode="json")
    payload["resources"][holder_id] = {
        "resource_id": weapon_id,
        "balance": "2",
        "owner_id": str(actor_id),
        "account_type": "holder",
    }
    payload["resources"][sink_id] = {
        "resource_id": weapon_id,
        "balance": "0",
        "owner_id": None,
        "account_type": "consumption_sink",
    }
    payload["entities"][str(actor_id)]["components"]["inventory"] = {
        "lots": [{
            "lot_id": str(uuid4()),
            "account_id": holder_id,
            "resource_id": weapon_id,
            "quantity": "2",
        }],
    }
    armed_state = WorldState.model_validate(payload)
    actor = armed_state.entities[actor_id]
    target = armed_state.entities[opponent_id]

    unarmed_chance = combat_attack_chance(actor, target)
    armed_chance = combat_attack_chance(actor, target, weapon_resource_id=weapon_id)
    assert armed_chance == min(95, unarmed_chance + COMBAT_WEAPON_HIT_BONUS)

    unarmed_damage = combat_damage(actor)
    armed_damage = combat_damage(actor, weapon_resource_id=weapon_id)
    assert armed_damage == unarmed_damage + COMBAT_WEAPON_DAMAGE_BONUS

    command_id = UUID(int=400)
    context = _context(actor_id, command_id)
    result = RuleEngine().evaluate(
        armed_state,
        {"kind": "attack", "target_id": str(opponent_id), "weapon_resource_id": weapon_id},
        context,
    )
    exchange = next(event for event in result.events if isinstance(event, CombatExchangeResolvedEvent))
    assert exchange.policy_version == COMBAT_ATTACK_POLICY
    assert exchange.chance_percent == armed_chance
    assert exchange.outcome == "hit"
    assert exchange.damage == armed_damage

    validate_combat_batch(
        result.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=command_id,
        ruleset_version=context.ruleset_version,
        actor_id=actor_id,
        command_type="action.attack",
        command_payload={"kind": "attack", "target_id": str(opponent_id), "weapon_resource_id": weapon_id},
        state=armed_state,
    )
    after = _replay(armed_state, result.events)
    assert after.entities[opponent_id].components["health"]["current"] == 1000 - armed_damage
    assert after.resources[UUID(holder_id)].balance == 1
    assert after.entities[actor_id].components["inventory"]["lots"][0]["quantity"] == "1"
