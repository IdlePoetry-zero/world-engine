"""Player-safe continuity facts for the ordinary location scene card."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .scene_changes import change_matters, visible_changes
from .scene_leads import observation_leads, participant_leads


_PERSON_KINDS = frozenset({"character", "person"})
_ORG_KINDS = frozenset({"organization", "polity", "faction", "company", "government"})
_MAX_NOTICES = 8
_MAX_MATTERS = 24


def project_scene_continuity(
    state: Mapping[str, Any], actor_id: str, player_projection: Mapping[str, Any], *,
    previous_player_projection: Mapping[str, Any] | None = None,
    previous_view_tick: int | None = None,
    previous_view_event_id: str | None = None,
    movement_history: object | None = None,
) -> dict[str, Any] | None:
    """Build a bounded, read-only continuation card from already visible facts.

    The only source for a visit boundary is this actor's completed, persisted
    journey history. Current notices and follow-up topics are accepted only
    from the ordinary player projection, where visibility and discovery have
    already been checked.
    """

    if player_projection.get("own_active_travel") is not None:
        return None
    raw_entities = state.get("entities")
    visible_entities = player_projection.get("entities")
    if not isinstance(raw_entities, Mapping) or not isinstance(visible_entities, Mapping):
        return None
    actor = raw_entities.get(actor_id)
    if not isinstance(actor, Mapping):
        return None
    location_id = actor.get("location_id")
    if not isinstance(location_id, str) or location_id not in visible_entities:
        return None

    tick = _as_int(state.get("current_tick"))
    visible_notices = _visible_notices(player_projection, location_id, tick)
    scene_revisit = player_projection.get("scene_revisit")
    if movement_history is None:
        return_window = _return_window(
            scene_revisit, tick, state.get("travel_journeys", ()), actor_id, location_id,
        )
        previous_visit = _previous_visit(
            state.get("travel_journeys", ()), actor_id, location_id, return_window,
        ) if return_window is not None else None
    else:
        return_window = _movement_return_window(scene_revisit, tick, movement_history, actor_id, location_id)
        previous_visit = _movement_previous_visit(movement_history, actor_id, location_id, return_window)
        if return_window is None:
            previous_visit = None

    since_return: list[dict[str, str]] = []
    if return_window is not None:
        left_tick = _as_int(return_window["departure_tick"])
        arrived_tick = _as_int(return_window["arrival_tick"])
        since_return = [
            {key: row[key] for key in ("id", "title", "description", "observed_tick")}
            for row in visible_notices
            if left_tick < _as_int(row["observed_tick"]) <= arrived_tick
        ][-_MAX_NOTICES:]

    matters = _local_observation_matters(
        state, visible_entities, location_id, visible_notices,
    )
    matters.extend(observation_leads(player_projection, actor_id, location_id, tick))
    matters.extend(participant_leads(player_projection, actor_id, location_id, tick))
    matters.extend(_discovered_topic_matters(player_projection, visible_entities, location_id))
    # A newly made object can be examined without knowing who made it.
    # Do not infer witnesses, provenance or historical ownership from presence.
    for key, item in visible_entities.items():
        if (not isinstance(item, Mapping) or item.get("kind") != "item"
                or item.get("location_id") != location_id or item.get("status") != "active"):
            continue
        raw = raw_entities.get(key, {})
        tracking = raw.get("components", {}).get("narrative_artifact") or {}
        if not tracking.get("origin_event_id") or str(tracking.get("holder_id")) != location_id:
            continue
        title = item.get("name")
        if not title:
            continue
        matters.append({
            "id": key, "kind": "public_change", "title": title,
            "summary": str(item.get("components", {}).get("public_description") or "一件留在当地的物品。")[:360],
            "people": [], "evidence_ids": [key],
            "followup": {"mode": "ask_gm", "text": f"我能在这里看到「{title}」的什么细节？哪些来历还无法确认？"},
        })
    matters.extend(_public_opportunity_matters(
        state, player_projection, visible_entities, location_id,
    ))
    deduplicated: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for matter in matters:
        key = (str(matter.get("kind", "")), str(matter.get("id", "")))
        if not key[1] or key in seen:
            continue
        seen.add(key)
        deduplicated.append(matter)
        if len(deduplicated) >= _MAX_MATTERS:
            break

    result: dict[str, Any] = {
        "location_id": location_id,
        "continuing_matters": deduplicated,
    }
    if previous_visit is not None:
        result["previous_visit"] = previous_visit
    if return_window is not None:
        result["return_window"] = return_window
    if since_return:
        result["since_return"] = since_return
    if previous_player_projection is not None and previous_view_tick is not None:
        comparison = _compare_visible_scene(
            previous_player_projection, player_projection, location_id, actor_id=actor_id,
            as_of_tick=previous_view_tick,
            current_tick=tick,
            evidence_id=previous_view_event_id,
        )
        if comparison is not None:
            result["scene_comparison"] = comparison
            extra = change_matters(comparison.get("changes", ()), visible_entities)
            additions = list(extra)
            changed_ids = {r["id"] for r in additions}
            result["continuing_matters"] = [
                *additions, *(row for row in deduplicated if row["id"] not in changed_ids),
            ][:_MAX_MATTERS]
    return result


def _visible_notices(
    projection: Mapping[str, Any], location_id: str, tick: int,
) -> list[dict[str, str]]:
    rows = []
    for raw in projection.get("local_ambient_observations", ()):
        if not isinstance(raw, Mapping):
            continue
        ident, title, description = raw.get("id"), raw.get("title"), raw.get("description")
        start_tick = _as_int(raw.get("start_tick"))
        if (
            not isinstance(ident, str) or not isinstance(title, str) or not title.strip()
            or not isinstance(description, str) or not description.strip()
            or start_tick > tick
        ):
            continue
        rows.append({
            "id": ident,
            "title": title.strip(),
            "description": description.strip(),
            "observed_tick": str(start_tick),
        })
    return sorted(rows, key=lambda row: (int(row["observed_tick"]), row["id"]))[-_MAX_NOTICES:]


def _return_window(
    raw: object, tick: int, raw_journeys: object, actor_id: str, location_id: str,
) -> dict[str, str] | None:
    if not isinstance(raw, Mapping):
        return None
    departure, arrival = raw.get("departed_tick"), raw.get("returned_tick")
    if departure is None or arrival is None:
        return None
    departure_tick, arrival_tick = _as_int(departure), _as_int(arrival)
    if departure_tick >= arrival_tick or arrival_tick > tick:
        return None
    if not isinstance(raw_journeys, (list, tuple)):
        return None
    journeys = [
        row for row in raw_journeys
        if isinstance(row, Mapping)
        and str(row.get("actor_id", "")) == actor_id
        and row.get("status") == "arrived"
        and row.get("resolved_tick") is not None
    ]
    arrival_journey = max(
        (row for row in journeys
         if str(row.get("to_place_id", "")) == location_id
         and _as_int(row.get("resolved_tick")) == arrival_tick),
        key=lambda row: _as_int(row.get("departed_tick")), default=None,
    )
    departure_journey = max(
        (row for row in journeys
         if str(row.get("from_place_id", "")) == location_id
         and _as_int(row.get("departed_tick")) == departure_tick
         and arrival_journey is not None
         and _as_int(row.get("resolved_tick")) <= _as_int(arrival_journey.get("departed_tick"))),
        key=lambda row: _as_int(row.get("departed_tick")), default=None,
    )
    if arrival_journey is None or departure_journey is None:
        return None
    return {
        "departure_tick": str(departure_tick),
        "arrival_tick": str(arrival_tick),
        "departure_journey_id": str(departure_journey["journey_id"]),
        "arrival_journey_id": str(arrival_journey["journey_id"]),
    }


def _previous_visit(
    raw_journeys: object, actor_id: str, location_id: str,
    return_window: Mapping[str, str] | None,
) -> dict[str, str] | None:
    """Return the previous completed stay only when both boundaries are logged."""

    if return_window is None or not isinstance(raw_journeys, (list, tuple)):
        return None
    departed_tick = _as_int(return_window["departure_tick"])
    journeys = [
        row for row in raw_journeys
        if isinstance(row, Mapping)
        and str(row.get("actor_id", "")) == actor_id
        and row.get("status") == "arrived"
        and row.get("resolved_tick") is not None
        and _as_int(row.get("resolved_tick")) <= _as_int(return_window["arrival_tick"])
    ]
    prior_departure = max(
        (row for row in journeys
         if str(row.get("from_place_id", "")) == location_id
         and _as_int(row.get("departed_tick")) == departed_tick),
        key=lambda row: _as_int(row.get("departed_tick")), default=None,
    )
    if prior_departure is None:
        return None
    last_arrival = max(
        (row for row in journeys
         if str(row.get("to_place_id", "")) == location_id
         and _as_int(row.get("resolved_tick")) <= departed_tick),
        key=lambda row: _as_int(row.get("resolved_tick")), default=None,
    )
    if last_arrival is None:
        return None
    arrival_tick = _as_int(last_arrival.get("resolved_tick"))
    if arrival_tick > departed_tick:
        return None
    result = {
        "arrival_tick": str(arrival_tick),
        "departure_tick": str(departed_tick),
    }
    for field, row in (("arrival_journey_id", last_arrival), ("departure_journey_id", prior_departure)):
        journey_id = row.get("journey_id")
        if isinstance(journey_id, str):
            result[field] = journey_id
    return result


def _movement_return_window(
    raw: object, tick: int, raw_movements: object, actor_id: str, location_id: str,
) -> dict[str, str] | None:
    if not isinstance(raw, Mapping) or not isinstance(raw_movements, (list, tuple)):
        return None
    try:
        departure_tick, arrival_tick = _as_int(raw["departed_tick"]), _as_int(raw["returned_tick"])
        departure_event_id, arrival_event_id = raw["departure_event_id"], raw["arrival_event_id"]
    except (KeyError, TypeError):
        return None
    if (
        departure_tick >= arrival_tick or arrival_tick > tick
        or not isinstance(departure_event_id, str) or not departure_event_id
        or not isinstance(arrival_event_id, str) or not arrival_event_id
    ):
        return None
    movements = [row for row in raw_movements if isinstance(row, Mapping) and str(row.get("actor_id", "")) == actor_id]
    departure = next((row for row in movements if row.get("departure_event_id") == departure_event_id), None)
    arrival = next((row for row in movements if row.get("arrival_event_id") == arrival_event_id), None)
    if departure is None or arrival is None:
        return None
    departure_sequence = _as_int(departure.get("departure_sequence"))
    departure_arrival_sequence = _as_int(departure.get("arrival_sequence"))
    arrival_departure_sequence = _as_int(arrival.get("departure_sequence"))
    arrival_sequence = _as_int(arrival.get("arrival_sequence"))
    if (
        str(departure.get("from_place_id", "")) != location_id
        or str(arrival.get("to_place_id", "")) != location_id
        or _as_int(departure.get("departed_tick")) != departure_tick
        or _as_int(arrival.get("arrived_tick")) != arrival_tick
        or departure_arrival_sequence > arrival_departure_sequence
        or departure_sequence <= 0 or arrival_sequence < arrival_departure_sequence
    ):
        return None
    return {
        "departure_tick": str(departure_tick), "arrival_tick": str(arrival_tick),
        "departure_event_id": departure_event_id, "arrival_event_id": arrival_event_id,
        "departure_sequence": str(departure_sequence), "arrival_sequence": str(arrival_sequence),
    }


def _movement_previous_visit(
    raw_movements: object, actor_id: str, location_id: str,
    return_window: Mapping[str, str] | None,
) -> dict[str, str] | None:
    if return_window is None or not isinstance(raw_movements, (list, tuple)):
        return None
    try:
        departure_event_id = return_window["departure_event_id"]
        departure_sequence = int(return_window["departure_sequence"])
        departure_tick = int(return_window["departure_tick"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    movements = [row for row in raw_movements if isinstance(row, Mapping) and str(row.get("actor_id", "")) == actor_id]
    departure = next((row for row in movements if row.get("departure_event_id") == departure_event_id), None)
    if departure is None or str(departure.get("from_place_id", "")) != location_id:
        return None
    arrivals = [row for row in movements
                if str(row.get("to_place_id", "")) == location_id
                and _as_int(row.get("arrival_sequence")) < departure_sequence
                and _as_int(row.get("arrived_tick")) <= departure_tick
                and isinstance(row.get("arrival_event_id"), str)]
    previous = max(arrivals, key=lambda row: (_as_int(row.get("arrival_sequence")), str(row.get("movement_id", ""))), default=None)
    if previous is None:
        return None
    return {
        "arrival_tick": str(_as_int(previous.get("arrived_tick"))),
        "departure_tick": str(departure_tick),
        "arrival_event_id": str(previous["arrival_event_id"]),
        "departure_event_id": str(departure["departure_event_id"]),
    }


def _local_observation_matters(
    state: Mapping[str, Any], visible_entities: Mapping[str, Any], location_id: str,
    notices: list[dict[str, str]],
) -> list[dict[str, Any]]:
    events: dict[str, Mapping[str, Any]] = {}
    for row in state.get("ambient_events", ()):
        if isinstance(row, Mapping) and isinstance(row.get("event_id"), str):
            events[row["event_id"]] = row

    matters = []
    for notice in notices:
        event = events.get(notice["id"])
        proposal = event.get("proposal") if isinstance(event, Mapping) else None
        if not isinstance(proposal, Mapping) or proposal.get("kind") != "local_observation":
            proposal = {}
        people = _visible_proposal_people(proposal, visible_entities, location_id)
        matter: dict[str, Any] = {
            "id": notice["id"],
            "kind": "local_observation",
            "title": notice["title"],
            "summary": notice["description"],
            "updated_tick": notice["observed_tick"],
            "evidence_ids": [notice["id"]],
            "people": people,
            "followup": {
                "mode": "ask_gm",
                "text": f"关于「{notice['title']}」，我想确认目前能直接观察到哪些情况。",
            },
        }
        if isinstance(event, Mapping):
            scope_id = event.get("scope_id")
            scope = visible_entities.get(str(scope_id)) if scope_id is not None else None
            if (
                isinstance(scope, Mapping) and scope.get("kind") in _ORG_KINDS
                and isinstance(scope.get("name"), str) and scope.get("name", "").strip()
            ):
                matter["organization"] = {"id": str(scope_id), "name": scope["name"]}
        matters.append(matter)
    return matters


def _visible_proposal_people(
    proposal: Mapping[str, Any], visible_entities: Mapping[str, Any], location_id: str,
) -> list[dict[str, str]]:
    people = []
    raw_ids: list[tuple[object, str]] = [(proposal.get("initiator_id"), "initiator")]
    participants = proposal.get("participant_ids", ())
    if isinstance(participants, (list, tuple)):
        raw_ids.extend((person_id, "participant") for person_id in participants)
    seen: set[str] = set()
    for raw_id, role in raw_ids:
        ident = str(raw_id) if raw_id is not None else ""
        entity = visible_entities.get(ident)
        if (
            not ident or ident in seen or not isinstance(entity, Mapping)
            or entity.get("kind") not in _PERSON_KINDS or entity.get("status") != "active"
            or str(entity.get("location_id", "")) != location_id
            or not isinstance(entity.get("name"), str) or not entity["name"].strip()
        ):
            continue
        people.append({"id": ident, "name": entity["name"], "role": role})
        seen.add(ident)
    return people


def _discovered_topic_matters(
    projection: Mapping[str, Any], visible_entities: Mapping[str, Any], location_id: str,
) -> list[dict[str, Any]]:
    matters = []
    for row in projection.get("scene_followups", ()):
        if not isinstance(row, Mapping):
            continue
        ident, person_id = row.get("id"), row.get("person_id")
        person = visible_entities.get(str(person_id)) if person_id is not None else None
        summary, question = row.get("summary"), row.get("question")
        if (
            not isinstance(ident, str) or not isinstance(summary, str) or not summary.strip()
            or not isinstance(question, str) or not question.strip()
            or not isinstance(person, Mapping) or person.get("kind") not in _PERSON_KINDS
            or person.get("status") != "active" or str(person.get("location_id", "")) != location_id
            or not isinstance(person.get("name"), str) or not person["name"].strip()
        ):
            continue
        tick = row.get("tick")
        matter: dict[str, Any] = {
            "id": ident,
            "kind": "discovered_topic",
            "title": summary.strip()[:100],
            "summary": summary.strip()[:180],
            "evidence_ids": [ident],
            "people": [{"id": str(person_id), "name": person["name"], "role": "contact"}],
            "followup": {"mode": "roleplay", "text": question.strip()[:260]},
        }
        if isinstance(tick, str) and tick.isdecimal():
            matter["updated_tick"] = tick
        matters.append(matter)
    return matters


def _public_opportunity_matters(
    state: Mapping[str, Any], projection: Mapping[str, Any],
    visible_entities: Mapping[str, Any], location_id: str,
) -> list[dict[str, Any]]:
    scheduled = {
        str(row.get("id")): row for row in state.get("scheduled_events", ())
        if isinstance(row, Mapping) and isinstance(row.get("id"), str)
    }
    matters = []
    for row in projection.get("scene_opportunities", ()):
        if not isinstance(row, Mapping):
            continue
        ident, title, summary = row.get("opportunity_id"), row.get("title"), row.get("detail")
        source = scheduled.get(str(ident)) if ident is not None else None
        payload = source.get("payload") if isinstance(source, Mapping) else None
        opportunity = payload.get("opportunity") if isinstance(payload, Mapping) else None
        if (
            not isinstance(ident, str) or not isinstance(title, str) or not title.strip()
            or not isinstance(summary, str) or not summary.strip()
            or not isinstance(opportunity, Mapping)
            or str(opportunity.get("place_id", "")) != location_id
        ):
            continue
        draft = row.get("draft")
        if not isinstance(draft, Mapping) or draft.get("mode") not in {"ask_gm", "roleplay"}:
            continue
        text = draft.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        people: list[dict[str, str]] = []
        contact_id = opportunity.get("contact_id")
        contact = visible_entities.get(str(contact_id)) if contact_id is not None else None
        if (
            isinstance(contact, Mapping) and contact.get("kind") in _PERSON_KINDS
            and contact.get("status") == "active" and isinstance(contact.get("name"), str)
            and contact["name"].strip() and str(contact.get("location_id", "")) == location_id
        ):
            people.append({"id": str(contact_id), "name": contact["name"], "role": "contact"})
        matter: dict[str, Any] = {
            "id": ident,
            "kind": "public_opportunity",
            "title": title.strip(),
            "summary": summary.strip()[:420],
            "evidence_ids": [ident],
            "people": people,
            "followup": {"mode": draft["mode"], "text": text.strip()[:260]},
        }
        deadline = row.get("deadline_tick")
        if isinstance(deadline, str) and deadline.isdecimal():
            matter["deadline_tick"] = deadline
        matters.append(matter)
    return matters


def _compare_visible_scene(
    previous_projection: Mapping[str, Any], current_projection: Mapping[str, Any],
    location_id: str, *, actor_id: str, as_of_tick: int, current_tick: int,
    evidence_id: str | None,
) -> dict[str, Any] | None:
    """Compare two player-scoped scenes without reading hidden location state."""

    previous_entities = previous_projection.get("entities")
    current_entities = current_projection.get("entities")
    if not isinstance(previous_entities, Mapping) or not isinstance(current_entities, Mapping):
        return None

    def visible(kind: str, entities: Mapping[str, Any]) -> dict[str, dict[str, str]]:
        rows = {}
        for ident, entity in entities.items():
            if (
                not isinstance(ident, str) or ident == actor_id or not isinstance(entity, Mapping)
                or entity.get("kind") != kind or entity.get("status") != "active"
                or str(entity.get("location_id", "")) != location_id
                or not isinstance(entity.get("name"), str) or not entity["name"].strip()
            ):
                continue
            rows[ident] = {"id": ident, "name": entity["name"]}
        return rows

    previous_people = visible("person", previous_entities) | visible("character", previous_entities)
    current_people = visible("person", current_entities) | visible("character", current_entities)
    previous_items = visible("item", previous_entities)
    current_items = visible("item", current_entities)
    newly_visible_people = sorted(
        (row for ident, row in current_people.items() if ident not in previous_people),
        key=lambda row: row["id"],
    )
    no_longer_visible_people = sorted(
        (row for ident, row in previous_people.items() if ident not in current_people),
        key=lambda row: row["id"],
    )
    newly_visible_items = sorted(
        (row for ident, row in current_items.items() if ident not in previous_items),
        key=lambda row: row["id"],
    )
    no_longer_visible_items = sorted(
        (row for ident, row in previous_items.items() if ident not in current_items),
        key=lambda row: row["id"],
    )

    def changed_first(changed: list[dict[str, str]], rows: Mapping[str, dict[str, str]]) -> list[dict[str, str]]:
        changed_ids = {row["id"] for row in changed}
        stable = sorted((row for ident, row in rows.items() if ident not in changed_ids), key=lambda row: row["id"])
        return [*changed, *stable][:24]

    comparison: dict[str, Any] = {
        "as_of_tick": str(as_of_tick),
        "current_tick": str(current_tick),
        "comparison_scope": ["visible_people", "visible_items"],
        "previously_visible_people": changed_first(no_longer_visible_people, previous_people),
        "currently_visible_people": changed_first(newly_visible_people, current_people),
        "newly_visible_people": newly_visible_people[:24],
        "no_longer_visible_people": no_longer_visible_people[:24],
        "previously_visible_items": changed_first(no_longer_visible_items, previous_items),
        "currently_visible_items": changed_first(newly_visible_items, current_items),
        "newly_visible_items": newly_visible_items[:24],
        "no_longer_visible_items": no_longer_visible_items[:24],
    }
    omitted_counts = {
        key: max(0, len(rows) - 24)
        for key, rows in (
            ("newly_visible_people", newly_visible_people),
            ("no_longer_visible_people", no_longer_visible_people),
            ("newly_visible_items", newly_visible_items),
            ("no_longer_visible_items", no_longer_visible_items),
        )
        if len(rows) > 24
    }
    changes = visible_changes(previous_projection, current_projection, actor_id, location_id, limit=None)
    if changes:
        comparison["changes"] = changes[:24]
        if len(changes) > 24:
            omitted_counts["changes"] = len(changes) - 24
    if omitted_counts:
        comparison["omitted_counts"] = omitted_counts
    if isinstance(evidence_id, str) and evidence_id:
        comparison["evidence_ids"] = [evidence_id]
    return comparison


def _as_int(value: object) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
