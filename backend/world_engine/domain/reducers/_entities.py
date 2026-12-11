"""Entities."""

from __future__ import annotations

from ..async_letters import deliver_letters_for_actor, metadata_with_async_letters
from ..errors import InvalidEvent
from ..gameplay_events import EntityDiscoveredEvent, MovementCompletedEvent
from ..artifacts import synchronize_carried_artifacts
from ..components import HealthComponent, LifeComponent, PlaceComponent, LifeComponent
from ..combat import active_combat_opponent
from ..models import DomainEvent, EntityCreatedEvent, EntityFieldChangedEvent, WorldState
from ._population import _apply_population_departure
from . import _require_location, _validated_state

def reduce_entities(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, EntityCreatedEvent):
        if event.entity.id in state.entities:
            raise InvalidEvent(f"Entity {event.entity.id} already exists.")
        raw_life = event.entity.components.get("life")
        if isinstance(raw_life, dict) and LifeComponent.model_validate(raw_life).population_origin is not None:
            raise InvalidEvent("Population origin can only be recorded by a registered cohort promotion event.")
        raw_health = event.entity.components.get("health")
        if isinstance(raw_health, dict) and raw_health.get("incapacitating_injury_id") is not None:
            raise InvalidEvent("An incapacitating injury must be recorded by a combat damage event.")
        if event.entity.location_id is not None:
            _require_location(state, event.entity.location_id)
        new_entities = {**state.entities, event.entity.id: event.entity}
        return _validated_state(state, {"entities": new_entities})

    if isinstance(event, EntityFieldChangedEvent):
        entity = state.entities.get(event.entity_id)
        if entity is None:
            raise InvalidEvent(f"Entity {event.entity_id} does not exist.")
        if entity.status in {"dead", "retired"}:
            raise InvalidEvent(f"Entity {event.entity_id} is {entity.status}; its state is terminal.")
        value: object = event.value
        if event.field_name == "name":
            if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > 240):
                raise InvalidEvent("Entity name must be non-empty text of at most 240 characters.")
        elif event.field_name == "status":
            if value is None or not isinstance(value, str) or not value.strip() or len(value) > 64:
                raise InvalidEvent("Entity status must be non-empty text of at most 64 characters.")
            if entity.status == "dead" and value != "dead":
                raise InvalidEvent("A dead entity cannot be revived by a core field change.")
        updated_components = dict(entity.components)
        if event.field_name == "status" and value in {"dead", "retired"} and updated_components.get("health") is not None:
            try:
                health = HealthComponent.model_validate(updated_components["health"])
            except Exception as exc:
                raise InvalidEvent("A terminal status transition has an invalid health component.") from exc
            if (value == "dead" and health.current > 0) or health.incapacitating_injury_id is not None:
                updated_components["health"] = health.model_copy(
                    update={
                        "current": 0 if value == "dead" else health.current,
                        "incapacitating_injury_id": None,
                        "revision": health.revision + 1,
                    }
                ).model_dump(mode="json")
        updated_entity = entity.model_copy(
            update={
                event.field_name: value,
                "components": updated_components,
            }
        )
        new_entities = {**state.entities, event.entity_id: updated_entity}
        if event.field_name == "status" and value in {"dead", "retired"}:
            new_entities = _apply_population_departure(
                state,
                entity,
                updated_entity,
                expected_population_revision=event.expected_population_revision,
            )
        return _validated_state(state, {"entities": new_entities})

    if isinstance(event, MovementCompletedEvent):
        actor = state.entities.get(event.actor_id)
        if actor is None or actor.kind not in {"character", "person"}:
            raise InvalidEvent("Movement actor must be an existing character.")
        if actor.status in {"dead", "retired"}:
            raise InvalidEvent("A terminal character cannot complete movement.")
        from ..world_constraints import actor_has_hard_guard

        if actor_has_hard_guard(state, actor.id, "no_departure"):
            raise InvalidEvent("A world constraint prohibits this character from departing.")
        if active_combat_opponent(state, actor) is not None:
            raise InvalidEvent("An active combatant must resolve a registered retreat before movement.")
        if actor.location_id != event.from_place_id:
            raise InvalidEvent("Movement origin does not match the character's current location.")
        if event.arrived_tick != state.current_tick or event.arrived_tick <= event.started_tick:
            raise InvalidEvent("Movement arrival must match the current tick and follow departure.")
        origin = state.entities.get(event.from_place_id)
        destination = state.entities.get(event.to_place_id)
        if origin is None or destination is None or origin.kind not in {"place", "location"} or destination.kind not in {"place", "location"}:
            raise InvalidEvent("Movement endpoints must be registered places.")
        try:
            place = PlaceComponent.model_validate(origin.components.get("place", {}))
        except Exception as exc:
            raise InvalidEvent("Movement origin has no valid registered place component.") from exc
        route = next((item for item in place.routes if item.route_id == event.route_id), None)
        if route is None or not route.is_open:
            raise InvalidEvent("Movement route is not registered and open at its origin.")
        if route.from_place_id != event.from_place_id or route.to_place_id != event.to_place_id:
            raise InvalidEvent("Movement route endpoints do not match the event.")
        if event.arrived_tick - event.started_tick != route.travel_ticks:
            raise InvalidEvent("Movement duration must match the registered route duration in seconds.")
        if destination.status in {"dead", "retired"}:
            raise InvalidEvent("Movement destination is retired.")
        capacity = PlaceComponent.model_validate(destination.components.get("place", {})).capacity
        occupants = sum(1 for entity in state.entities.values() if entity.location_id == event.to_place_id)
        if capacity is not None and occupants >= capacity:
            raise InvalidEvent("Movement destination has reached its registered capacity.")
        entities = {
            **state.entities,
            event.actor_id: actor.model_copy(update={"location_id": event.to_place_id}),
        }
        entities = synchronize_carried_artifacts(entities, actor.id, event.to_place_id)
        letters = deliver_letters_for_actor(
            state.async_letters, actor_id=actor.id, place_id=event.to_place_id,
            tick=event.arrived_tick, event_id=event.event_id,
        )
        updates: dict[str, object] = {"entities": entities}
        if letters != state.async_letters:
            updates["metadata"] = metadata_with_async_letters(state.metadata, letters)
        updated = _validated_state(state, updates)
        from ..npc_plan_review import wake_npc_social_response_after_scene_change

        return wake_npc_social_response_after_scene_change(updated, actor.id)

    if isinstance(event, EntityDiscoveredEvent):
        if event.roll > event.chance_percent:
            raise InvalidEvent("Discovery roll does not meet the recorded success threshold.")
        discoverer = state.entities.get(event.discoverer_id)
        target = state.entities.get(event.entity_id)
        if discoverer is None or discoverer.kind not in {"character", "person"}:
            raise InvalidEvent("Discovery actor must be an existing character.")
        if target is None:
            raise InvalidEvent("Discovery target does not exist.")
        if discoverer.status in {"dead", "retired"} or discoverer.location_id != event.place_id:
            raise InvalidEvent("Discovery actor must be active and present at the stated place.")
        target_parent = target.components.get("parent_id")
        target_place = target.components.get("place")
        nested_parent = target_place.get("parent_id") if isinstance(target_place, dict) else None
        if target.location_id != event.place_id and str(target_parent or nested_parent) != str(event.place_id):
            raise InvalidEvent("Discovery target is not at the actor's current place.")
        if target.components.get("hidden") is not True:
            raise InvalidEvent("Discovery target is not hidden or has already been discovered.")
        known_places = list(discoverer.components.get("known_places", []))
        if str(event.place_id) not in {str(item) for item in known_places}:
            known_places.append(str(event.place_id))
        discoverer_components = {**discoverer.components, "known_places": known_places}
        entities = {
            **state.entities,
            discoverer.id: discoverer.model_copy(update={"components": discoverer_components}),
        }
        if event.reveal_scope == "world":
            entities[target.id] = target.model_copy(update={"components": {**target.components, "hidden": False}})
        return _validated_state(state, {"entities": entities})
    raise InvalidEvent(f"Unexpected event {event.type!r} in entities reducer.")
