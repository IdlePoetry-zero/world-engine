"""Visibility-safe mail cues shared by autonomous NPC decision paths."""

from __future__ import annotations

from collections import deque
from typing import Any
from uuid import UUID

from world_engine.domain.async_letters import project_async_letters_for_actor
from world_engine.domain.components import DailyRoutineComponent, PlaceComponent, RoutineMobilityComponent
from world_engine.domain.models import WorldEntity, WorldState


def npc_private_letter_context(state: WorldState, actor_id: UUID) -> list[dict[str, Any]]:
    """Expose only envelopes for unread incoming mail and never duplicate reply bodies."""
    rows = project_async_letters_for_actor(state, actor_id)
    for row in rows:
        # The domain projection also adds a convenience copy on the parent
        # outgoing letter after a reply is delivered. NPCs must read the
        # separately projected incoming reply before seeing that body.
        row.pop("reply_text", None)
        if (
            row.get("recipient_id") == str(actor_id)
            and row.get("delivery_status") == "delivered"
            and row.get("can_read") is True
        ):
            row.pop("text", None)
            row["sealed"] = True
        elif row.get("delivery_status") == "available_for_pickup":
            # Pending local mail is discoverable only while physically present.
            # Its sender and location may be known, but its contents remain sealed.
            row.pop("text", None)
            row["sealed"] = True
    return rows


def mail_check_opportunities(
    state: WorldState,
    actor: WorldEntity,
    private_letters: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Offer optional checks at known original drop-off places without implying a reply exists."""
    current_location = state.entities.get(actor.location_id) if actor.location_id is not None else None
    current_place_component = None
    if current_location is not None:
        try:
            current_place_component = PlaceComponent.model_validate(current_location.components.get("place", {}))
        except (TypeError, ValueError):
            current_place_component = None

    try:
        routine = DailyRoutineComponent.model_validate(actor.components.get("daily_routine", {}))
        mobility = RoutineMobilityComponent.model_validate(actor.components.get("routine_mobility", {}))
    except (TypeError, ValueError):
        routine = DailyRoutineComponent()
        mobility = RoutineMobilityComponent()

    from world_engine.rules.engine import route_access_reason

    known_place_ids: set[UUID] = set()
    raw_known_places = actor.components.get("known_places", [])
    if isinstance(raw_known_places, (list, tuple, set)):
        for raw_id in raw_known_places:
            try:
                known_place_ids.add(raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id)))
            except (TypeError, ValueError):
                continue
    known_place_ids.update(
        place_id for window in routine.windows
        for place_id in (window.place_id, *mobility.alternatives.get(window.window_id, []))
    )
    if current_location is not None:
        known_place_ids.add(current_location.id)
        if current_place_component is not None:
            known_place_ids.update(route.to_place_id for route in current_place_component.routes)

    def route_plan_to(target_id: UUID) -> list[dict[str, Any]]:
        if current_location is None or current_location.id == target_id:
            return []
        # Search only the actor's known places, their scheduled routine places,
        # and places directly named by the current location's visible routes.
        # Each first hop is checked with the same movement guard as a real trip.
        frontier = deque([(current_location.id, [])])
        visited = {current_location.id}
        while frontier:
            source_id, path = frontier.popleft()
            source = state.entities.get(source_id)
            if source is None or source.status != "active":
                continue
            try:
                source_place = PlaceComponent.model_validate(source.components.get("place", {}))
            except (TypeError, ValueError):
                continue
            hypothetical_actor = actor.model_copy(update={"location_id": source_id})
            for route in sorted(source_place.routes, key=lambda item: (item.travel_ticks, str(item.route_id))):
                destination = state.entities.get(route.to_place_id)
                if (
                    destination is None or destination.kind not in {"place", "location"}
                    or destination.status != "active"
                    or route_access_reason(state, hypothetical_actor, route, destination) is not None
                ):
                    continue
                if (
                    source_id != current_location.id
                    and destination.id not in known_place_ids
                    and destination.id != target_id
                ):
                    continue
                segment = {
                    "from_place_id": str(source_id),
                    "to_place_id": str(destination.id),
                    "to_place_name": destination.name or str(destination.id),
                    "route_id": str(route.route_id),
                    "travel_ticks": route.travel_ticks,
                }
                candidate_path = [*path, segment]
                if destination.id == target_id:
                    return candidate_path
                if destination.id not in visited:
                    visited.add(destination.id)
                    frontier.append((destination.id, candidate_path))
        return []

    opportunities: list[dict[str, Any]] = []
    for letter in private_letters:
        address_id_raw = letter.get("pickup_place_id")
        if (
            letter.get("sender_id") != str(actor.id)
            or letter.get("delivery_method") != "local_pickup"
            or letter.get("reply_received") is True
            or not isinstance(address_id_raw, str)
        ):
            continue
        try:
            address_id = UUID(address_id_raw)
        except ValueError:
            continue
        address = state.entities.get(address_id)
        if address is None or address.kind not in {"place", "location"}:
            continue

        route_plan = route_plan_to(address_id)
        next_step = route_plan[0] if route_plan else None
        if current_location is not None and current_location.id == address_id:
            next_step = {"already_here": True}

        routine_visits = []
        if mobility.enabled:
            for window in routine.windows:
                destinations = {window.place_id, *mobility.alternatives.get(window.window_id, [])}
                if address_id not in destinations:
                    continue
                cadence = mobility.cadences.get(window.window_id)
                routine_visits.append({
                    "activity": window.activity,
                    "every_days": cadence.every_days if cadence is not None else 1,
                    "phase_day": cadence.phase_day if cadence is not None else 0,
                })

        opportunities.append({
            "letter_id": letter["letter_id"],
            "person_name": letter.get("recipient_name") or "收件人",
            "known_pickup_place_id": str(address_id),
            "known_pickup_place_name": address.name or str(address.id),
            "reply_status": "unknown_until_checked",
            "next_step": next_step,
            "route_plan": route_plan,
            "routine_visits": routine_visits,
        })
        if len(opportunities) >= 8:
            break
    return opportunities
