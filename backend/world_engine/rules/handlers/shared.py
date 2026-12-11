"""Shared rule policies, numeric bounds and route access."""

from __future__ import annotations

from contextvars import ContextVar
from decimal import Decimal
from uuid import UUID
from world_engine.domain.safe_conduct import SAFE_CONDUCT_TAG, safe_conduct_allows_route
from world_engine.domain.components import CapabilitiesComponent, PlaceComponent, PlaceRoute
from world_engine.domain.investigation import known_observation
from world_engine.domain.models import WorldEntity, WorldState
from ..versions import LEGACY_RULESET_VERSION


RULES_VERSION = LEGACY_RULESET_VERSION
_DAY_SECONDS = 86_400
_HOUR_SECONDS = 3_600
_CONSUMPTION_SINK_TYPES = {"consumption_sink"}
_CAPTURE_VALIDATED_PROJECTION: ContextVar[bool] = ContextVar(
    "world_engine_capture_validated_projection", default=False,
)


class RuleInvariantError(RuntimeError):
    """Raised when an internal rule produces a batch rejected by domain reducers."""


def _observed_entities(state: WorldState, actor_id: UUID) -> set[UUID]:
    return {
        record.subject_id for record in state.knowledge
        if record.subject_id is not None and known_observation(record, actor_id, state.current_tick)
    }


def route_access_reason(
    state: WorldState,
    actor: WorldEntity,
    route: PlaceRoute,
    destination: WorldEntity | None = None,
) -> tuple[str, str] | None:
    """Explain why a route is inaccessible; shared by actions and player scene projection."""
    if actor.location_id != route.from_place_id:
        return "route_origin_mismatch", "The character is not at this route's origin."
    if not route.is_open:
        return "route_closed", "The registered route is closed."
    from world_engine.domain.world_constraints import actor_has_hard_guard

    if actor_has_hard_guard(state, actor.id, "no_departure"):
        return "world_constraint_no_departure", "依照当前设定，这个人物无法主动离开此地。"
    destination = destination or state.entities.get(route.to_place_id)
    if destination is None or destination.kind not in {"place", "location"}:
        return "destination_unavailable", "The route destination is not a registered place."
    if destination.status in {"dead", "retired"}:
        return "destination_unavailable", "The route destination is retired."
    if destination.status == "closed":
        return "destination_unavailable", "The route destination is closed."
    if destination.components.get("hidden") is True and destination.id not in _observed_entities(state, actor.id):
        return "destination_unseen", "The character has not discovered that destination."
    world_travel = state.metadata.get("travel")
    if world_travel is False or isinstance(world_travel, dict) and world_travel.get("enabled") is False:
        return "world_travel_disabled", "Travel is disabled by this world's policy."
    try:
        capabilities = CapabilitiesComponent.model_validate(actor.components.get("capabilities", {}))
    except Exception:
        return "travel_capability_required", "This character has no valid travel capabilities."
    grants = set(capabilities.grants)
    restrictions = set(capabilities.restrictions)
    if "world.travel" not in grants or "world.travel" in restrictions:
        return "travel_capability_required", "This character lacks permission to travel."
    if (SAFE_CONDUCT_TAG in route.access_tags and SAFE_CONDUCT_TAG not in grants
        and SAFE_CONDUCT_TAG not in restrictions
        and safe_conduct_allows_route(state, actor, route, state.safe_conduct_treaties)):
        grants.add(SAFE_CONDUCT_TAG)
    if set(route.access_tags) & restrictions or not set(route.access_tags).issubset(grants):
        return "route_access_denied", "The character lacks a required route capability."
    mode_map = {"travel.walk": "world.travel", "travel.ride": "travel.ride", "travel.boat": "travel.boat"}
    modes = {mode_map.get(mode, mode) for mode in route.travel_modes}
    if modes & restrictions or not modes.issubset(grants):
        return "travel_mode_unavailable", "The character cannot use this route's travel mode."
    try:
        place = PlaceComponent.model_validate(destination.components.get("place", {}))
    except Exception:
        place = None
    policy = place.access_policy if place is not None else "open"
    destination_required = {"restricted": "place.enter_restricted", "private": "place.enter_private"}.get(policy)
    if destination_required is not None and (
        destination_required in restrictions or destination_required not in grants
    ):
        return "destination_access_denied", "The destination requires an access capability."
    return None


def route_accessible(
    state: WorldState,
    actor: WorldEntity,
    route: PlaceRoute,
    destination: WorldEntity | None = None,
) -> bool:
    """Pure route predicate shared by rule resolution and action-scene projection."""
    return route_access_reason(state, actor, route, destination) is None


def _trunc_div(value: int, divisor: int) -> int:
    """Integer division rounded toward zero, preserving a signed exact remainder."""
    return value // divisor if value >= 0 else -((-value) // divisor)


def _fits_resource_balance(value: Decimal) -> bool:
    if not value.is_finite():
        return False
    digits = list(value.as_tuple().digits)
    exponent = value.as_tuple().exponent
    while digits and digits[-1] == 0:
        digits.pop()
        exponent += 1
    scale = max(0, -exponent)
    integer_digits = max(1, len(digits) + exponent)
    return scale <= 6 and integer_digits <= 30
