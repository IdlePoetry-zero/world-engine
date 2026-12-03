"""Ownership and location helpers for unique physical item entities."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID


ARTIFACT_TRACKING_VERSION = "held_item_location.v1"


def _field(entity: Any, name: str) -> Any:
    return entity.get(name) if isinstance(entity, Mapping) else getattr(entity, name, None)


def _uuid_or_none(value: Any) -> UUID | None:
    if value is None:
        return None
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def artifact_holder_id(entity: Any) -> UUID | None:
    """Read the validated holder reference without requiring a domain import."""
    if _field(entity, "kind") != "item":
        return None
    components = _field(entity, "components")
    artifact = components.get("narrative_artifact") if isinstance(components, Mapping) else None
    holder_id = artifact.get("holder_id") if isinstance(artifact, Mapping) else None
    return _uuid_or_none(holder_id)


def effective_artifact_location_id(entities: Mapping[UUID, Any], entity: Any) -> UUID | None:
    """Resolve where an item is now, including legacy items carried by a moving actor.

    Older artifact events stored the item's last place and did not move the entity
    while its holder travelled. Deriving their current location preserves those
    event payloads and hashes while keeping the object with its holder in views.
    New tracked artifacts also persist this location in movement reducers.
    """
    holder_id = artifact_holder_id(entity)
    if holder_id is None:
        return _uuid_or_none(_field(entity, "location_id"))
    holder = entities.get(holder_id) or entities.get(str(holder_id))
    if holder is None:
        return _uuid_or_none(_field(entity, "location_id"))
    holder_kind = _field(holder, "kind")
    if holder_kind in {"character", "person"}:
        return _uuid_or_none(_field(holder, "location_id"))
    if holder_kind in {"place", "location"}:
        return _uuid_or_none(_field(holder, "id"))
    return _uuid_or_none(_field(entity, "location_id"))


def synchronize_carried_artifacts(
    entities: dict[UUID, Any], holder_id: UUID, location_id: UUID | None,
) -> dict[UUID, Any]:
    """Move only versioned items with their holder; legacy events remain replayable."""
    updated = entities
    for item in entities.values():
        if artifact_holder_id(item) != holder_id:
            continue
        raw = _field(item, "components").get("narrative_artifact", {})
        if raw.get("tracking_version") != ARTIFACT_TRACKING_VERSION or _field(item, "location_id") == location_id:
            continue
        if updated is entities:
            updated = dict(entities)
        updated[_field(item, "id")] = item.model_copy(update={"location_id": location_id})
    return updated
