"""Combat."""

from __future__ import annotations

from uuid import UUID, uuid5
from ..errors import InvalidEvent
from ..gameplay_events import CombatCoverResolvedEvent, CombatExchangeResolvedEvent, CombatRetreatResolvedEvent
from ..components import (
    CapabilitiesComponent,
    CombatCoverComponent,
    CombatEncounterComponent,
    HealthComponent,
    PlaceComponent,
)
from ..macro_evolution import (
    MacroEvolutionRecordedEvent,
    ORGANIZATION_KINDS,
    apply_macro_evolution_to_component,
)
from ..combat_truce import CombatTruceChangedEvent, plan_combat_truce
from ..combat import (
    COMBAT_ATTACK_POLICIES,
    COMBAT_ATTACK_POLICY,
    COMBAT_ATTACK_POLICY_COVER,
    COMBAT_COVER_DURATION,
    COMBAT_EXCHANGE_DURATION,
    active_combat_opponent,
    combat_attack_chance,
    combat_cover_for_exchange,
    combat_covered_attack_chance,
    combat_damage,
)
from ..models import DomainEvent, WorldEntity, WorldState
from . import _validated_state

def _close_combat_cover_for_encounter(
    entity: WorldEntity, *, event_id: UUID, encounter_id: UUID,
) -> WorldEntity:
    raw = entity.components.get("combat_cover")
    if raw is None:
        return entity
    try:
        cover = CombatCoverComponent.model_validate(raw)
    except Exception as exc:
        raise InvalidEvent("Combat participant cover state is invalid.") from exc
    if not cover.active or cover.encounter_id != encounter_id:
        return entity
    if cover.revision >= 2**63 - 1:
        raise InvalidEvent("Combat cover component revision is exhausted.")
    components = dict(entity.components)
    components["combat_cover"] = cover.model_copy(update={
        "revision": cover.revision + 1,
        "active": False,
        "last_event_id": event_id,
    }).model_dump(mode="json")
    return entity.model_copy(update={"components": components})


def reduce_combat(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, MacroEvolutionRecordedEvent):
        try:
            event = MacroEvolutionRecordedEvent.model_validate(event.model_dump(mode="python"))
        except Exception as exc:
            raise InvalidEvent(f"Macro evolution event failed validation: {exc}") from exc
        region = state.entities.get(event.region_id)
        if region is None or region.kind not in {"place", "location"} or region.status != "active":
            raise InvalidEvent("Macro evolution requires an active place or region entity.")
        entities = dict(state.entities)
        stance = event.add_org_stance
        if stance is not None and stance.organization_id is not None:
            author = entities.get(stance.organization_id)
            if (author is None or author.kind not in ORGANIZATION_KINDS or author.location_id != region.id
                    or author.status != "active" or stance.org_name != (author.name or str(author.id))
                    or (author.components.get("hidden") and event.visibility.get("policy") == "public")):
                raise InvalidEvent("The stance must belong to its registered local organization.")
        region_components = dict(region.components)
        region_components["macro_state"] = apply_macro_evolution_to_component(
            region_components.get("macro_state"), event,
        )
        entities[region.id] = region.model_copy(update={"components": region_components})
        return _validated_state(state, {"entities": entities})

    if isinstance(event, CombatCoverResolvedEvent):
        try:
            event = CombatCoverResolvedEvent.model_validate(event.model_dump(mode="python"))
        except Exception as exc:
            raise InvalidEvent(f"Combat cover failed registered-policy validation: {exc}") from exc
        if event.event_id != uuid5(event.command_id, f"{event.ruleset_version}:combat.cover"):
            raise InvalidEvent("Combat cover event ID must be bound to its command.")
        actor = state.entities.get(event.actor_id)
        protected = state.entities.get(event.protected_id)
        opponent = state.entities.get(event.opponent_id)
        if any(
            entity is None or entity.kind not in {"character", "person"} or entity.status != "active"
            for entity in (actor, protected, opponent)
        ):
            raise InvalidEvent("Combat cover participants must be active characters.")
        if len({event.actor_id, event.protected_id, event.opponent_id}) != 3:
            raise InvalidEvent("Combat cover requires a third party outside the active pair.")
        if state.current_tick != event.resolved_tick or event.started_tick != state.current_tick - COMBAT_COVER_DURATION:
            raise InvalidEvent("Combat cover must resolve at its recorded ten-second world-time boundary.")
        if any(entity.location_id != event.location_id for entity in (actor, protected, opponent)):
            raise InvalidEvent("Combat cover participants must remain together at the encounter location.")
        if active_combat_opponent(state, actor) is not None:
            raise InvalidEvent("A combat participant cannot act as a third-party cover provider.")
        try:
            pair = active_combat_opponent(state, protected)
        except Exception as exc:
            raise InvalidEvent("Combat cover target has invalid encounter state.") from exc
        if pair is None or pair[0].encounter_id != event.encounter_id or pair[1].id != opponent.id:
            raise InvalidEvent("Combat cover must bind to the target's exact active encounter.")
        if any(
            entity.components.get("hidden") is True
            and not any(
                record.subject_id == entity.id
                and actor.id in {record.holder_id, record.owner_id}
                and record.kind == "observation"
                and record.received_tick <= event.started_tick
                and (record.valid_from_tick is None or record.valid_from_tick <= event.started_tick)
                for record in state.knowledge
            )
            for entity in (protected, opponent)
        ):
            raise InvalidEvent("A cover provider must have discovered the covered participant and its opponent.")

        previous: CombatCoverComponent | None = None
        raw_previous = protected.components.get("combat_cover")
        if raw_previous is not None:
            try:
                previous = CombatCoverComponent.model_validate(raw_previous)
            except Exception as exc:
                raise InvalidEvent("Combat cover compare-and-swap component is invalid.") from exc
        if (previous.revision if previous is not None else None) != event.expected_cover_revision:
            raise InvalidEvent("Combat cover component revision is stale.")
        if previous is not None and previous.revision >= 2**63 - 1:
            raise InvalidEvent("Combat cover component revision is exhausted.")
        if (
            previous is not None
            and previous.active
            and previous.encounter_id == event.encounter_id
            and previous.opponent_id == event.opponent_id
            and previous.expires_tick >= event.resolved_tick
        ):
            raise InvalidEvent("An unexpired cover already protects this participant in this encounter.")
        for candidate in state.entities.values():
            if candidate.id == protected.id:
                continue
            raw_cover = candidate.components.get("combat_cover")
            if raw_cover is None:
                continue
            try:
                cover = CombatCoverComponent.model_validate(raw_cover)
            except Exception:
                continue
            candidate_pair = active_combat_opponent(state, candidate)
            if (
                cover.active
                and cover.protector_id == actor.id
                and cover.expires_tick >= event.resolved_tick
                and candidate.location_id == event.location_id
                and candidate_pair is not None
                and candidate_pair[0].encounter_id == cover.encounter_id
                and candidate_pair[1].id == cover.opponent_id
            ):
                raise InvalidEvent("A cover provider may protect only one active participant at a time.")

        cover = CombatCoverComponent(
            revision=previous.revision + 1 if previous is not None else 1,
            cover_event_id=event.event_id,
            encounter_id=event.encounter_id,
            protector_id=event.actor_id,
            protected_id=event.protected_id,
            opponent_id=event.opponent_id,
            location_id=event.location_id,
            placed_tick=event.resolved_tick,
            expires_tick=event.expires_tick,
            active=True,
            last_event_id=event.event_id,
        ).model_dump(mode="json")
        updated = protected.model_copy(update={
            "components": {**protected.components, "combat_cover": cover},
        })
        return _validated_state(state, {"entities": {**state.entities, protected.id: updated}})

    if isinstance(event, CombatExchangeResolvedEvent):
        try:
            event = CombatExchangeResolvedEvent.model_validate(event.model_dump(mode="python"))
        except Exception as exc:
            raise InvalidEvent(f"Combat exchange failed registered-policy validation: {exc}") from exc
        if event.event_id != uuid5(event.command_id, f"{event.ruleset_version}:combat.exchange"):
            raise InvalidEvent("Combat exchange event id must be bound to its command.")
        actor = state.entities.get(event.actor_id)
        target = state.entities.get(event.target_id)
        if (
            actor is None or actor.kind not in {"character", "person"} or actor.status != "active"
            or target is None or target.kind not in {"character", "person"} or target.status != "active"
        ):
            raise InvalidEvent("Combat participants must be active characters.")
        if (
            state.current_tick != event.resolved_tick
            or event.started_tick != state.current_tick - COMBAT_EXCHANGE_DURATION
        ):
            raise InvalidEvent("Combat exchange must resolve at its recorded ten-second world-time boundary.")
        if actor.location_id != event.location_id or target.location_id != event.location_id:
            raise InvalidEvent("Combat participants must remain together at the recorded encounter location.")
        location = state.entities.get(event.location_id)
        if location is None or location.kind not in {"place", "location"} or location.status in {"dead", "retired"}:
            raise InvalidEvent("Combat location must be an active registered place.")
        if target.components.get("hidden") is True and not any(
            record.subject_id == target.id
            and actor.id in {record.holder_id, record.owner_id}
            and record.kind == "observation"
            and record.received_tick <= state.current_tick
            and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
            for record in state.knowledge
        ):
            raise InvalidEvent("A hidden combat target must have been discovered by the actor.")
        try:
            capabilities = CapabilitiesComponent.model_validate(actor.components.get("capabilities", {}))
            target_health = HealthComponent.model_validate(target.components.get("health"))
        except Exception as exc:
            raise InvalidEvent("Combat requires valid actor capabilities and target health.") from exc
        if "world.combat" in capabilities.restrictions:
            raise InvalidEvent("This actor is restricted from combat.")
        if event.policy_version not in COMBAT_ATTACK_POLICIES:
            raise InvalidEvent("Combat chance does not match the current registered attack policy.")
        weapon_for_policy = (
            event.weapon_resource_id
            if event.policy_version in {COMBAT_ATTACK_POLICY, COMBAT_ATTACK_POLICY_COVER} else None
        )
        try:
            active_cover = combat_cover_for_exchange(
                state,
                target,
                attacker_id=actor.id,
                encounter_id=event.encounter_id,
                location_id=event.location_id,
                started_tick=event.started_tick,
            )
        except (TypeError, ValueError) as exc:
            raise InvalidEvent("Combat cover state is invalid.") from exc
        if active_cover is not None:
            if event.policy_version != COMBAT_ATTACK_POLICY_COVER:
                raise InvalidEvent("An active cover must use the registered cover-aware attack policy.")
            expected_chance = combat_covered_attack_chance(
                combat_attack_chance(actor, target, weapon_resource_id=weapon_for_policy)
            )
        else:
            if event.policy_version == COMBAT_ATTACK_POLICY_COVER:
                raise InvalidEvent("The cover-aware attack policy requires an active matching cover.")
            expected_chance = combat_attack_chance(actor, target, weapon_resource_id=weapon_for_policy)
        if event.chance_percent != expected_chance:
            raise InvalidEvent("Combat chance does not match the current registered attack policy.")
        if event.outcome == "hit":
            expected_damage = combat_damage(actor, weapon_resource_id=weapon_for_policy)
            if (
                target_health.revision != event.expected_target_health_revision
                or event.damage != expected_damage
                or event.encounter_status != ("resolved" if event.damage >= target_health.current else "active")
            ):
                raise InvalidEvent("Combat hit damage or target health revision is stale or inconsistent.")
        elif event.encounter_status != "active":
            raise InvalidEvent("A missed exchange cannot resolve an encounter.")

        actor_raw = actor.components.get("combat_encounter")
        target_raw = target.components.get("combat_encounter")
        try:
            actor_encounter = CombatEncounterComponent.model_validate(actor_raw) if actor_raw is not None else None
            target_encounter = CombatEncounterComponent.model_validate(target_raw) if target_raw is not None else None
        except Exception as exc:
            raise InvalidEvent("Combat participant encounter state is invalid.") from exc
        if (actor_encounter.revision if actor_encounter else None) != event.expected_actor_encounter_revision:
            raise InvalidEvent("Combat actor encounter revision is stale.")
        if (target_encounter.revision if target_encounter else None) != event.expected_target_encounter_revision:
            raise InvalidEvent("Combat target encounter revision is stale.")
        actor_pair = active_combat_opponent(state, actor)
        target_pair = active_combat_opponent(state, target)
        if actor_pair is not None and actor_pair[1].id != target.id:
            raise InvalidEvent("An active combatant cannot begin a second encounter.")
        if target_pair is not None and target_pair[1].id != actor.id:
            raise InvalidEvent("An active target cannot begin a second encounter.")
        if actor_pair is not None:
            if (
                target_pair is None
                or actor_pair[0].encounter_id != event.encounter_id
                or target_pair[0].encounter_id != event.encounter_id
                or actor_pair[0].exchange_count + 1 != event.exchange_number
                or actor_pair[0].started_tick >= event.started_tick
            ):
                raise InvalidEvent("Combat continuation does not match the active encounter history.")
            encounter_started_tick = actor_pair[0].started_tick
        else:
            expected_encounter_id = uuid5(event.command_id, f"{event.ruleset_version}:combat.encounter")
            if event.encounter_id != expected_encounter_id or event.exchange_number != 1:
                raise InvalidEvent("A new encounter must start with the registered command-bound identity.")
            encounter_started_tick = event.started_tick

        def next_component(previous: CombatEncounterComponent | None, opponent_id: UUID) -> dict[str, object]:
            return CombatEncounterComponent(
                revision=(previous.revision + 1 if previous else 1),
                encounter_id=event.encounter_id,
                opponent_id=opponent_id,
                location_id=event.location_id,
                started_tick=encounter_started_tick,
                status=event.encounter_status,
                exchange_count=event.exchange_number,
                last_event_id=event.event_id,
                last_damage_event_id=event.damage_event_id,
                last_outcome=event.outcome,
                resolved_tick=(event.resolved_tick if event.encounter_status == "resolved" else None),
            ).model_dump(mode="json")

        def updated_participant(
            participant: WorldEntity,
            previous: CombatEncounterComponent | None,
            other_id: UUID,
        ) -> WorldEntity:
            components = {
                **participant.components,
                "combat_encounter": next_component(previous, other_id),
            }
            raw_cover = participant.components.get("combat_cover")
            if raw_cover is not None:
                try:
                    cover = CombatCoverComponent.model_validate(raw_cover)
                except Exception as exc:
                    raise InvalidEvent("Combat participant cover state is invalid.") from exc
                same_encounter = (
                    cover.protected_id == participant.id
                    and cover.encounter_id == event.encounter_id
                    and cover.opponent_id == other_id
                    and cover.location_id == event.location_id
                )
                consumed = (
                    participant.id == target.id
                    and active_cover is not None
                    and cover.cover_event_id == active_cover.cover_event_id
                )
                expired = cover.active and same_encounter and cover.expires_tick < event.started_tick
                closed = cover.active and same_encounter and event.encounter_status == "resolved"
                if consumed or expired or closed:
                    if cover.revision >= 2**63 - 1:
                        raise InvalidEvent("Combat cover component revision is exhausted.")
                    components["combat_cover"] = cover.model_copy(update={
                        "revision": cover.revision + 1,
                        "active": False,
                        "last_event_id": event.event_id,
                    }).model_dump(mode="json")
            return participant.model_copy(update={"components": components})

        updated_actor = updated_participant(actor, actor_encounter, target.id)
        updated_target = updated_participant(target, target_encounter, actor.id)
        return _validated_state(state, {"entities": {
            **state.entities,
            actor.id: updated_actor,
            target.id: updated_target,
        }})

    if isinstance(event, CombatTruceChangedEvent):
        offer = event.resulting_offer
        expected = plan_combat_truce(
            state, operation=event.operation, actor_id=event.actor_id,
            world_id=event.world_id, branch_id=event.branch_id,
            command_id=event.command_id, ruleset_version=event.ruleset_version,
            existing_offers=state.combat_truce_offers,
            offer_id=None if event.operation == "offer" else offer.offer_id,
            requested_by=event.requested_by,
        )
        if event != expected:
            raise InvalidEvent("Stored truce does not match its authoritative transition.")
        offers = ([*state.combat_truce_offers, offer] if event.operation == "offer" else [
            offer if item.offer_id == offer.offer_id else item for item in state.combat_truce_offers
        ])
        if event.operation != "accept":
            return _validated_state(state, {"combat_truce_offers": offers})
        entities = dict(state.entities)
        for participant_id in (offer.proposer_id, offer.recipient_id):
            participant = entities[participant_id]
            encounter = CombatEncounterComponent.model_validate(participant.components["combat_encounter"])
            closed = encounter.model_copy(update={
                "revision": encounter.revision + 1, "status": "resolved",
                "last_event_id": event.event_id, "last_outcome": "truce",
                "resolved_tick": state.current_tick,
            }).model_dump(mode="json")
            participant = _close_combat_cover_for_encounter(
                participant, event_id=event.event_id, encounter_id=offer.encounter_id,
            )
            entities[participant_id] = participant.model_copy(update={
                "components": {**participant.components, "combat_encounter": closed},
            })
        return _validated_state(state, {"combat_truce_offers": offers, "entities": entities})

    if isinstance(event, CombatRetreatResolvedEvent):
        try:
            event = CombatRetreatResolvedEvent.model_validate(event.model_dump(mode="python"))
        except Exception as exc:
            raise InvalidEvent(f"Combat retreat failed registered-policy validation: {exc}") from exc
        if event.event_id != uuid5(event.command_id, f"{event.ruleset_version}:combat.retreat"):
            raise InvalidEvent("Combat retreat event id must be bound to its command.")
        actor = state.entities.get(event.actor_id)
        opponent = state.entities.get(event.opponent_id)
        if (
            actor is None or actor.kind not in {"character", "person"} or actor.status != "active"
            or opponent is None or opponent.kind not in {"character", "person"} or opponent.status != "active"
        ):
            raise InvalidEvent("Both retreat participants must be active characters.")
        if actor.location_id != event.from_place_id or opponent.location_id != event.from_place_id:
            raise InvalidEvent("A retreat must begin while both participants remain at the encounter location.")
        if event.arrived_tick != state.current_tick:
            raise InvalidEvent("Retreat outcome must commit at the recorded route arrival tick.")
        origin = state.entities.get(event.from_place_id)
        destination = state.entities.get(event.to_place_id)
        if origin is None or destination is None or destination.kind not in {"place", "location"}:
            raise InvalidEvent("Retreat endpoints must be registered places.")
        try:
            place = PlaceComponent.model_validate(origin.components.get("place", {}))
        except Exception as exc:
            raise InvalidEvent("Retreat origin has no registered route map.") from exc
        route = next((item for item in place.routes if item.route_id == event.route_id), None)
        if (
            route is None or not route.is_open
            or route.from_place_id != event.from_place_id
            or route.to_place_id != event.to_place_id
            or route.travel_ticks != event.arrived_tick - event.started_tick
        ):
            raise InvalidEvent("Retreat must use an open registered route and its exact duration.")
        if destination.status in {"dead", "retired"}:
            raise InvalidEvent("Retreat destination is retired.")
        if destination.components.get("hidden") is True and not any(
            record.subject_id == destination.id
            and actor.id in {record.holder_id, record.owner_id}
            and record.kind == "observation"
            and record.received_tick <= state.current_tick
            and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
            for record in state.knowledge
        ):
            raise InvalidEvent("Retreat cannot use an undiscovered destination.")
        travel_config = state.metadata.get("travel")
        if travel_config is False or isinstance(travel_config, dict) and travel_config.get("enabled") is False:
            raise InvalidEvent("Retreat is disabled by this world's travel policy.")
        try:
            capabilities = CapabilitiesComponent.model_validate(actor.components.get("capabilities", {}))
        except Exception as exc:
            raise InvalidEvent("Retreat actor has invalid travel capabilities.") from exc
        grants = set(capabilities.grants)
        restrictions = set(capabilities.restrictions)
        if "world.travel" not in grants or "world.travel" in restrictions:
            raise InvalidEvent("Retreat actor lacks registered travel capability.")
        if set(route.access_tags) & restrictions or not set(route.access_tags).issubset(grants):
            raise InvalidEvent("Retreat actor lacks a registered route access capability.")
        mode_map = {"travel.walk": "world.travel", "travel.ride": "travel.ride", "travel.boat": "travel.boat"}
        modes = {mode_map.get(mode, mode) for mode in route.travel_modes}
        if modes & restrictions or not modes.issubset(grants):
            raise InvalidEvent("Retreat actor cannot use this route's registered travel mode.")
        try:
            destination_place = PlaceComponent.model_validate(destination.components.get("place", {}))
        except Exception:
            destination_place = None
        policy = destination_place.access_policy if destination_place is not None else "open"
        required_access = {"restricted": "place.enter_restricted", "private": "place.enter_private"}.get(policy)
        if required_access is not None and (
            required_access in restrictions or required_access not in grants
        ):
            raise InvalidEvent("Retreat destination requires an unavailable access capability.")
        try:
            actor_encounter = CombatEncounterComponent.model_validate(actor.components.get("combat_encounter"))
            opponent_encounter = CombatEncounterComponent.model_validate(opponent.components.get("combat_encounter"))
        except Exception as exc:
            raise InvalidEvent("Retreat requires the registered participant encounter state.") from exc
        if (
            actor_encounter.status != "active" or opponent_encounter.status != "active"
            or actor_encounter.encounter_id != event.encounter_id
            or opponent_encounter.encounter_id != event.encounter_id
            or actor_encounter.opponent_id != opponent.id
            or opponent_encounter.opponent_id != actor.id
            or actor_encounter.location_id != event.from_place_id
            or opponent_encounter.location_id != event.from_place_id
            or actor_encounter.exchange_count != opponent_encounter.exchange_count
            or actor_encounter.last_event_id != opponent_encounter.last_event_id
            or actor_encounter.revision != event.expected_actor_encounter_revision
            or opponent_encounter.revision != event.expected_opponent_encounter_revision
        ):
            raise InvalidEvent("Retreat encounter identity or compare-and-swap data is stale.")

        def close_encounter(current: CombatEncounterComponent) -> dict[str, object]:
            return current.model_copy(update={
                "revision": current.revision + 1,
                "status": "retreated",
                "last_event_id": event.event_id,
                "last_outcome": "retreated",
                "resolved_tick": event.arrived_tick,
            }).model_dump(mode="json")

        updated_actor = actor.model_copy(update={
            "components": {**actor.components, "combat_encounter": close_encounter(actor_encounter)},
        })
        updated_opponent = opponent.model_copy(update={
            "components": {**opponent.components, "combat_encounter": close_encounter(opponent_encounter)},
        })
        updated_actor = _close_combat_cover_for_encounter(
            updated_actor, event_id=event.event_id, encounter_id=event.encounter_id,
        )
        updated_opponent = _close_combat_cover_for_encounter(
            updated_opponent, event_id=event.event_id, encounter_id=event.encounter_id,
        )
        return _validated_state(state, {"entities": {
            **state.entities,
            actor.id: updated_actor,
            opponent.id: updated_opponent,
        }})
    raise InvalidEvent(f"Unexpected event {event.type!r} in combat reducer.")
