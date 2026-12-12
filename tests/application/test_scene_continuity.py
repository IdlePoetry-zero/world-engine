from uuid import uuid4

from world_engine.application.scene_continuity import project_scene_continuity


def _trip(actor_id, origin, destination, start, end):
    return {
        "journey_id": str(uuid4()),
        "actor_id": actor_id,
        "from_place_id": origin,
        "to_place_id": destination,
        "departed_tick": start,
        "arrival_tick": end,
        "resolved_tick": end,
        "status": "arrived",
    }


def test_continuity_reuses_real_visit_history_discovery_and_safe_scene_comparison():
    actor_id, place_id, other_place_id = (str(uuid4()) for _ in range(3))
    first_seen_id, second_seen_id, hidden_id = (str(uuid4()) for _ in range(3))
    previous_person_id = str(uuid4())
    previous_item_id, current_item_id = str(uuid4()), str(uuid4())
    organization_id = str(uuid4())
    observation_id, rumor_id = str(uuid4()), str(uuid4())
    topic_id, opportunity_id, remote_opportunity_id = (str(uuid4()) for _ in range(3))
    trips = [
        _trip(actor_id, place_id, other_place_id, 2, 4),
        _trip(actor_id, other_place_id, place_id, 10, 12),
        _trip(actor_id, place_id, other_place_id, 14, 16),
        _trip(actor_id, other_place_id, place_id, 20, 22),
    ]
    state = {
        "current_tick": 25,
        "entities": {
            actor_id: {"id": actor_id, "kind": "character", "status": "active", "location_id": place_id},
            place_id: {"id": place_id, "kind": "place", "status": "active", "name": "Harbor", "location_id": None},
            other_place_id: {"id": other_place_id, "kind": "place", "status": "active", "name": "Hill"},
            first_seen_id: {"id": first_seen_id, "kind": "character", "status": "active", "name": "Mira", "location_id": place_id},
            second_seen_id: {"id": second_seen_id, "kind": "person", "status": "active", "name": "Tao", "location_id": place_id},
            hidden_id: {"id": hidden_id, "kind": "character", "status": "active", "name": "Hidden Keeper", "location_id": place_id},
            previous_person_id: {"id": previous_person_id, "kind": "character", "status": "active", "name": "Old Neighbor", "location_id": place_id},
            previous_item_id: {"id": previous_item_id, "kind": "item", "status": "active", "name": "Old Crate", "location_id": place_id},
            current_item_id: {"id": current_item_id, "kind": "item", "status": "active", "name": "Blue Lantern", "location_id": place_id},
            organization_id: {"id": organization_id, "kind": "organization", "status": "active", "name": "Harbor Watch", "location_id": place_id},
        },
        "travel_journeys": trips,
        "ambient_events": [
            {
                "event_id": observation_id,
                "scope_id": organization_id,
                "proposal": {
                    "kind": "local_observation", "place_id": place_id,
                    "initiator_id": first_seen_id, "participant_ids": [second_seen_id, hidden_id],
                    "title": "The pier was repaired", "description": "A section of the pier has fresh boards.",
                },
            },
            {
                "event_id": rumor_id,
                "scope_id": organization_id,
                "proposal": {
                    "kind": "rumor", "place_id": place_id, "initiator_id": hidden_id,
                    "participant_ids": [], "title": "Unseen rumor", "description": "A private rumor.",
                },
            },
        ],
        "scheduled_events": [
            {
                "id": opportunity_id,
                "payload": {"opportunity": {"place_id": place_id, "contact_id": second_seen_id}},
            },
            {
                "id": remote_opportunity_id,
                "payload": {"opportunity": {"place_id": other_place_id, "contact_id": hidden_id}},
            },
        ],
    }
    player_projection = {
        "own_active_travel": None,
        "entities": {
            actor_id: {"id": actor_id, "kind": "character", "status": "active", "location_id": place_id},
            place_id: {"id": place_id, "kind": "place", "status": "active", "name": "Harbor", "location_id": None},
            first_seen_id: {"id": first_seen_id, "kind": "character", "status": "active", "name": "Mira", "location_id": place_id},
            second_seen_id: {"id": second_seen_id, "kind": "person", "status": "active", "name": "Tao", "location_id": place_id},
            current_item_id: {"id": current_item_id, "kind": "item", "status": "active", "name": "Blue Lantern", "location_id": place_id},
            organization_id: {"id": organization_id, "kind": "organization", "status": "active", "name": "Harbor Watch", "location_id": place_id},
        },
        "scene_revisit": {"departed_tick": "14", "returned_tick": "22"},
        "local_ambient_observations": [
            {"id": observation_id, "title": "The pier was repaired", "description": "A section of the pier has fresh boards.", "start_tick": "15"},
            {"id": str(uuid4()), "title": "Earlier", "description": "Before leaving.", "start_tick": "13"},
            {"id": str(uuid4()), "title": "Later", "description": "After returning.", "start_tick": "23"},
        ],
        "scene_followups": [
            {
                "id": topic_id, "person_id": first_seen_id, "person_name": "Mira",
                "summary": "Mira mentioned the tide ledger.", "source_label": "共同见闻",
                "tick": "18", "question": "I ask Mira about the tide ledger.",
            },
            {
                "id": str(uuid4()), "person_id": hidden_id, "person_name": "Hidden Keeper",
                "summary": "A hidden topic.", "source_label": "共同见闻", "tick": "18",
                "question": "This must not appear.",
            },
        ],
        "scene_opportunities": [
            {
                "opportunity_id": opportunity_id, "title": "Repair the public board",
                "detail": "The watch has posted a repair request.", "deadline_tick": "40",
                "draft": {"mode": "roleplay", "text": "I ask Tao about the repair request."},
            },
            {
                "opportunity_id": remote_opportunity_id, "title": "Hill meeting",
                "detail": "A distant meeting.", "deadline_tick": "40",
                "draft": {"mode": "ask_gm", "text": "Ask about the hill meeting."},
            },
        ],
    }
    previous_projection = {
        "entities": {
            actor_id: {"id": actor_id, "kind": "character", "status": "active", "location_id": place_id},
            place_id: {"id": place_id, "kind": "place", "status": "active", "name": "Harbor", "location_id": None},
            previous_person_id: {"id": previous_person_id, "kind": "character", "status": "active", "name": "Old Neighbor", "location_id": place_id},
            previous_item_id: {"id": previous_item_id, "kind": "item", "status": "active", "name": "Old Crate", "location_id": place_id},
        },
    }

    continuity = project_scene_continuity(
        state, actor_id, player_projection,
        previous_player_projection=previous_projection,
        previous_view_tick=14,
        previous_view_event_id=str(uuid4()),
    )

    assert continuity["previous_visit"] == {
        "arrival_tick": "12", "departure_tick": "14",
        "arrival_journey_id": trips[1]["journey_id"],
        "departure_journey_id": trips[2]["journey_id"],
    }
    assert continuity["return_window"] == {
        "departure_tick": "14", "arrival_tick": "22",
        "departure_journey_id": trips[2]["journey_id"],
        "arrival_journey_id": trips[3]["journey_id"],
    }
    assert [row["id"] for row in continuity["since_return"]] == [observation_id]
    by_kind = {row["kind"]: row for row in continuity["continuing_matters"]}
    local_matter = next(row for row in continuity["continuing_matters"] if row["id"] == observation_id)
    assert local_matter["people"] == [
        {"id": first_seen_id, "name": "Mira", "role": "initiator"},
        {"id": second_seen_id, "name": "Tao", "role": "participant"},
    ]
    assert local_matter["organization"] == {
        "id": organization_id, "name": "Harbor Watch",
    }
    assert by_kind["discovered_topic"]["followup"] == {
        "mode": "roleplay", "text": "I ask Mira about the tide ledger.",
    }
    assert by_kind["public_opportunity"]["followup"] == {
        "mode": "roleplay", "text": "I ask Tao about the repair request.",
    }
    comparison = continuity["scene_comparison"]
    assert comparison["as_of_tick"] == "14" and comparison["current_tick"] == "25"
    assert {(row["id"], row["name"]) for row in comparison["newly_visible_people"]} == {
        (first_seen_id, "Mira"), (second_seen_id, "Tao"),
    }
    assert comparison["no_longer_visible_people"] == [
        {"id": previous_person_id, "name": "Old Neighbor"},
    ]
    assert comparison["newly_visible_items"] == [{"id": current_item_id, "name": "Blue Lantern"}]
    assert comparison["no_longer_visible_items"] == [{"id": previous_item_id, "name": "Old Crate"}]
    encoded = str(continuity)
    assert hidden_id not in encoded
    assert rumor_id not in encoded and "Unseen rumor" not in encoded
    assert remote_opportunity_id not in encoded and "Hidden Keeper" not in encoded


def test_continuity_uses_no_inferred_witnesses_when_no_visible_contact_exists():
    actor_id, place_id, unknown_actor_id, notice_id = (str(uuid4()) for _ in range(4))
    state = {
        "current_tick": 5,
        "entities": {
            actor_id: {"id": actor_id, "kind": "character", "status": "active", "location_id": place_id},
            place_id: {"id": place_id, "kind": "place", "status": "active", "name": "Quay"},
            unknown_actor_id: {"id": unknown_actor_id, "kind": "character", "status": "active", "name": "Unseen", "location_id": place_id},
        },
        "ambient_events": [{
            "event_id": notice_id, "scope_id": place_id,
            "proposal": {"kind": "local_observation", "place_id": place_id,
                         "initiator_id": unknown_actor_id, "participant_ids": []},
        }],
    }
    projection = {
        "own_active_travel": None,
        "entities": {
            actor_id: {"id": actor_id, "kind": "character", "status": "active", "location_id": place_id},
            place_id: {"id": place_id, "kind": "place", "status": "active", "name": "Quay"},
        },
        "local_ambient_observations": [
            {"id": notice_id, "title": "A marked bollard", "description": "A bollard bears fresh paint.", "start_tick": "3"},
        ],
        "scene_followups": [],
    }

    continuity = project_scene_continuity(state, actor_id, projection)

    observation = continuity["continuing_matters"][0]
    assert observation["people"] == []
    assert observation["followup"]["mode"] == "ask_gm"
    assert "Unseen" not in str(continuity)
    assert "discovered_topic" not in str(continuity)


def test_return_notices_public_edits_and_changed_offers_but_no_hidden_attribution():
    from world_engine.application.scene_changes import public_snapshot, visible_changes

    me, place, contact, item, listing = [str(uuid4()) for _ in range(5)]
    def projection(description, mood, secret, price):
        return {"entities": {
            place: {"name": "Wharf", "kind": "place", "status": "active"},
            item: {"name": "Board", "kind": "item", "location_id": place, "status": "active",
                   "components": {"public_description": description, "private": secret}},
            contact: {"name": "A", "kind": "character", "location_id": place, "status": "active",
                      "components": {"inner_state": {"mood": mood, "life_pursuit": secret}}},
        }, "market_offers": {"offers": [{"listing_id": listing, "resource_id": "wood", "unit_price_minor": price}]}}
    old = public_snapshot(projection("blank", "happy", "secret", "9"), me, place)
    assert "secret" not in str(old)
    assert not visible_changes(old, projection("blank", "happy", "hidden", "9"), me, place)
    changes = visible_changes(old, projection("written", "sad", "hidden", "10"), me, place)
    assert {row["id"] for row in changes} == {item, contact, listing}
    assert "written" in str(changes) and "hidden" not in str(changes)


def test_changed_person_followup_opens_recent_history_without_implying_an_event():
    from world_engine.application.scene_changes import change_matters
    from world_engine.application.testimony_context import asks_for_recent_example, asks_open_personal_history

    key = str(uuid4())
    changes = [{"id": key, "name": "Jo", "description": "神情发生了变化。"}]
    matter, = change_matters(changes, {key: {"kind": "character"}})
    prompt = matter["followup"]["text"]
    assert matter["followup"]["mode"] == "roleplay" and matter["people"][0]["id"] == key
    assert asks_for_recent_example(prompt, "Jo") and asks_open_personal_history(prompt)
    assert "神情" not in prompt
