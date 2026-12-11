"""Visibility-safe mail cues shared by autonomous NPC decision paths."""

from __future__ import annotations

from collections import deque
from typing import Any
from uuid import UUID, uuid5

from world_engine.domain.async_letters import (
    ASYNC_LETTER_DELIVERY_NOTICE_SUMMARY,
    project_async_letters_for_actor,
)
from world_engine.domain.components import DailyRoutineComponent, PlaceComponent, PlaceRoute, RoutineMobilityComponent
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


def pending_mail_hints(state: WorldState, actor: WorldEntity) -> list[dict[str, Any]]:
    """Offer checks from prior correspondence, authorized pickup notices or private receipts."""
    if actor.location_id is None:
        return []
    origin = state.entities.get(actor.location_id)
    if origin is None or origin.status != "active":
        return []
    try:
        origin_place = PlaceComponent.model_validate(origin.components.get("place", {}))
    except (TypeError, ValueError):
        return []

    from world_engine.rules.engine import route_access_reason

    day_seconds = state.calendar.day_seconds
    if day_seconds <= 0:
        return []
    # Only the actor's own projected outgoing envelopes establish a place they
    # already know as a possible correspondence point. An incoming letter is
    # eligible below only after a matching actor-private arrival receipt proves
    # the exact delivery event; an undelivered local letter cannot trigger it.
    known_letters = npc_private_letter_context(state, actor.id)
    opportunities_by_place: dict[UUID, dict[str, Any]] = {}
    routes = sorted(origin_place.routes, key=lambda route: (route.travel_ticks, str(route.route_id)))

    def reachable_step(destination_id: UUID) -> tuple[WorldEntity, PlaceRoute] | None:
        if destination_id == origin.id:
            return None
        destination = state.entities.get(destination_id)
        if (
            destination is None or destination.kind not in {"place", "location"}
            or destination.status != "active" or destination.components.get("hidden") is True
        ):
            return None
        route = next((
            item for item in routes
            if item.to_place_id == destination_id
            and route_access_reason(state, actor, item, destination) is None
        ), None)
        return (destination, route) if route is not None else None

    for letter in known_letters:
        if (
            letter.get("sender_id") != str(actor.id)
            or letter.get("delivery_method") != "local_pickup"
            or letter.get("reply_received") is True
        ):
            continue
        try:
            sent_tick = int(str(letter.get("sent_tick")))
            destination_id = UUID(str(letter.get("pickup_place_id")))
        except (TypeError, ValueError):
            continue
        if sent_tick > state.current_tick or state.current_tick - sent_tick <= 7 * day_seconds:
            continue
        if destination_id == origin.id or destination_id in opportunities_by_place:
            continue
        reachable = reachable_step(destination_id)
        if reachable is None:
            continue
        destination, route = reachable
        opportunities_by_place[destination.id] = {
            "basis": "own_older_local_letter",
            "known_place_id": str(destination.id),
            "known_place_name": (destination.name or str(destination.id))[:120],
            "message": "若顺路，可以看看你以前寄信的地点有没有后续消息；目前不知道那里是否有新的信件。",
            "next_step": {"route_id": str(route.route_id), "to_place_id": str(destination.id)},
        }

    # A world may explicitly provide addressed collection notices at its
    # registered pickup point. The service can reveal the existence of an
    # envelope only to the addressee, without marking it delivered or read.
    from world_engine.domain.async_letters import letter_delivery_settings

    delivery = state.metadata.get("async_letter_delivery")
    if isinstance(delivery, dict) and delivery.get("recipient_pickup_notices") is True:
        mode, pickup_id = letter_delivery_settings(state.metadata)
        adjacent = reachable_step(pickup_id) if pickup_id is not None and mode == "local_pickup" else None
        if adjacent is not None and any(
            item.recipient_id == actor.id and item.delivery_method == "local_pickup"
            and item.delivery_place_id == pickup_id and item.delivered_tick is None
            and item.read_tick is None and state.current_tick - item.sent_tick > 7 * day_seconds
            for item in state.async_letters
        ):
            destination, route = adjacent
            opportunities_by_place[destination.id] = {
                "basis": "addressed_pickup_notice",
                "known_place_id": str(destination.id),
                "known_place_name": (destination.name or str(destination.id))[:120],
                "message": "收信点捎来一条给你的取件提醒。若顺路，可以去问问。",
                "next_step": {"route_id": str(route.route_id), "to_place_id": str(destination.id)},
            }

    def actor_private_notice(record: Any) -> bool:
        return (
            (record.holder_id == actor.id or (record.owner_id == actor.id and record.holder_id is None))
            and record.kind == "memory"
            and record.summary == ASYNC_LETTER_DELIVERY_NOTICE_SUMMARY
            and record.visibility.policy in {"private", "subject_ids"}
            and (record.visibility.policy != "subject_ids" or record.visibility.subject_ids == [actor.id])
            and record.received_tick <= state.current_tick
            and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
        )

    valid_notices = {record.id: record for record in state.knowledge if actor_private_notice(record)}
    for letter in state.async_letters:
        if (
            letter.recipient_id != actor.id or letter.delivery_method != "local_pickup"
            or letter.delivered_tick is None or letter.read_tick is not None
            or letter.sent_tick > state.current_tick
            or state.current_tick - letter.delivered_tick <= 7 * day_seconds
            or letter.delivery_place_id is None or letter.last_event_id is None
        ):
            continue
        expected_notice_id = uuid5(
            letter.last_event_id,
            f"{ASYNC_LETTER_DELIVERY_NOTICE_SUMMARY}:record:{letter.letter_id}",
        )
        notice = valid_notices.get(expected_notice_id)
        if (
            notice is None or notice.subject_id != letter.delivery_place_id
            or notice.source_event_id != letter.last_event_id
            or notice.received_tick != letter.delivered_tick
            or not any(
                source.kind == "event" and source.reference_id == str(letter.last_event_id)
                for source in notice.provenance
            )
        ):
            continue
        reachable = reachable_step(letter.delivery_place_id)
        if reachable is None:
            continue
        destination, route = reachable
        opportunities_by_place[destination.id] = {
            "basis": "recipient_private_delivery_notice",
            "known_place_id": str(destination.id),
            "known_place_name": (destination.name or str(destination.id))[:120],
            "message": "你此前在这里收到过一封封好的本地信，尚未阅读正文；若顺路可去看看，是否还有别的消息未知。",
            "next_step": {"route_id": str(route.route_id), "to_place_id": str(destination.id)},
        }
    return [opportunities_by_place[key] for key in sorted(opportunities_by_place, key=str)[:8]]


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
