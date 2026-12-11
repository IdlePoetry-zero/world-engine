"""Authoring."""

from __future__ import annotations

from uuid import uuid5
from pydantic import TypeAdapter
from ..errors import InvalidEvent
from ..gameplay_events import (
    AuthorComponentRevisedEvent,
    ComponentReplacedEvent,
    HistoricalEvidenceDestroyedEvent,
    validate_author_replacement,
    validate_replacement,
)
from ..components import COMPONENT_REGISTRY, CapabilitiesComponent, LifeComponent, LifeComponent
from ..evidence_destruction import validate_destroyable_historical_item
from ..models import DomainEvent, WorldState
from . import _validated_state
from ._author_values import author_value_hash

def reduce_authoring(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, HistoricalEvidenceDestroyedEvent):
        if event.event_id != uuid5(event.command_id, f"{event.ruleset_version}:historical_evidence.destroyed"):
            raise InvalidEvent("Historical evidence destruction event is not bound to its command.")
        if event.destroyed_tick != state.current_tick:
            raise InvalidEvent("Historical evidence must be destroyed at the current world tick.")
        try:
            target, _artifact, location_id = validate_destroyable_historical_item(
                state,
                actor_id=event.actor_id,
                target_id=event.target_id,
                expected_evidence_id=event.historical_evidence_id,
                expected_evidence_hash=event.historical_evidence_hash,
            )
        except ValueError as exc:
            raise InvalidEvent("Historical evidence source is unavailable or has changed.") from exc
        if event.location_id != location_id:
            raise InvalidEvent("Historical evidence destruction location does not match the actor's current place.")
        entities = {
            **state.entities,
            target.id: target.model_copy(update={"status": "destroyed"}),
        }
        return _validated_state(state, {"entities": entities})

    if isinstance(event, ComponentReplacedEvent):
        entity = state.entities.get(event.entity_id)
        if entity is None:
            raise InvalidEvent(f"Entity {event.entity_id} does not exist.")
        if entity.status in {"dead", "retired"}:
            raise InvalidEvent(f"Entity {event.entity_id} is {entity.status}; its state is terminal.")
        try:
            replacement = validate_replacement(entity, event)
        except ValueError as exc:
            raise InvalidEvent(str(exc)) from exc
        if not hasattr(replacement, "model_dump"):
            raise InvalidEvent("Only registered typed components can be replaced.")
        if event.component_name == "life":
            raw_current_life = entity.components.get("life")
            current_origin = (
                LifeComponent.model_validate(raw_current_life).population_origin
                if isinstance(raw_current_life, dict) else None
            )
            if replacement.population_origin != current_origin:
                raise InvalidEvent("Population origin is reducer-owned and cannot be component-replaced.")
        components = {
            **entity.components,
            event.component_name: replacement.model_dump(mode="json"),
        }
        entities = {**state.entities, event.entity_id: entity.model_copy(update={"components": components})}
        return _validated_state(state, {"entities": entities})

    if isinstance(event, AuthorComponentRevisedEvent):
        entity = state.entities.get(event.entity_id)
        if entity is None:
            raise InvalidEvent(f"Entity {event.entity_id} does not exist.")
        current_value = entity.components.get(event.component_name)
        if author_value_hash(current_value, component_name=event.component_name) != event.expected_previous_hash:
            raise InvalidEvent("Author revision expected_previous_hash does not match stored value.")
        try:
            replacement = validate_author_replacement(entity, event)
        except ValueError as exc:
            raise InvalidEvent(str(exc)) from exc
        if (
            entity.id == state.player_id
            and isinstance(replacement, CapabilitiesComponent)
            and isinstance(event.replacement, dict)
            and event.replacement.get("combat_death_protection") is True
        ):
            raise InvalidEvent("Combat death protection can only be enabled for a non-player character.")
        if event.component_name == "life":
            raw_current_life = entity.components.get("life")
            current_origin = (
                LifeComponent.model_validate(raw_current_life).population_origin
                if isinstance(raw_current_life, dict) else None
            )
            if replacement.population_origin != current_origin:
                raise InvalidEvent("Population origin is reducer-owned and cannot be author-revised.")
        component_schema = COMPONENT_REGISTRY[event.component_name].schema
        if hasattr(replacement, "model_dump"):
            canonical_value = replacement.model_dump(mode="json")
        else:
            canonical_value = TypeAdapter(component_schema).dump_python(replacement, mode="json")
        updated_components = {**entity.components, event.component_name: canonical_value}
        updated_entity = entity.model_copy(update={"components": updated_components})
        entities = {**state.entities, event.entity_id: updated_entity}
        return _validated_state(state, {"entities": entities})
    raise InvalidEvent(f"Unexpected event {event.type!r} in authoring reducer.")
