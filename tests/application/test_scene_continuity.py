from uuid import uuid4

import pytest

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


def test_public_change_details_compare_only_visible_item_posting_and_offer_values():
    from world_engine.application.scene_changes import visible_changes

    actor, place = "actor", "place"
    item, posting, listing = "item", "posting", "listing"

    def projection(description, skill, wage, unit_price):
        return {
            "entities": {
                place: {"id": place, "kind": "place", "status": "active", "name": "Quay"},
                item: {"id": item, "kind": "item", "status": "active", "location_id": place,
                      "name": "Board", "components": {"public_description": description, "private": "hidden"}},
            },
            "local_work_postings": [{
                "posting_id": posting, "title": "Dock worker",
                "required_skill": {"skill_id": skill, "minimum_level": "2"},
                "work_shift": {"duration_seconds": 3600, "resource_id": "coin", "wage": wage},
            }],
            "market_offers": {"currency_resource_id": "coin", "offers": [{
                "listing_id": listing, "resource_id": "timber", "unit_price_minor": unit_price,
                "minimum_quantity": "1",
            }]},
        }

    changes = visible_changes(
        projection("Old public detail", "carry", "4", "9"),
        projection("New public detail", "carpentry", "7", "12"), actor, place,
    )
    by_id = {row["id"]: row["description"] for row in changes}

    assert "Old public detail → New public detail" in by_id[item]
    assert "skill_id carry" in by_id[posting] and "skill_id carpentry" in by_id[posting]
    assert "wage 4" in by_id[posting] and "wage 7" in by_id[posting]
    assert "9 coin" in by_id[listing] and "12 coin" in by_id[listing]
    assert "hidden" not in str(changes)


def test_public_pulse_change_summaries_hide_internal_metadata_and_keep_full_text_on_return():
    from world_engine.application.scene_changes import change_matters, visible_changes
    from world_engine.application.visibility import scene_revisit_from_movements

    actor, place, away = (str(uuid4()) for _ in range(3))
    old_pulse_id, new_pulse_id = str(uuid4()), str(uuid4())
    old_text = "石板巷边仍是早市摊位。"
    new_text = (
        "石板巷从早市摊位延伸到茶屋和寺子屋；茶屋与寺子屋周边的街坊会在傍晚交换当天的消息，"
        "也有人沿后巷回家。这些来往让巷口整日都有人声。"
    )

    def projection(pulse_id, text, mood, expires_tick):
        return {"entities": {
            place: {"id": place, "name": "街区", "kind": "place", "status": "active",
                    "components": {"macro_state": {"active_pulses": [{
                        "pulse_id": pulse_id, "text": text, "mood_hint": mood,
                        "expires_tick": expires_tick, "author_note": "未公开作者备注",
                    }], "private_notes": "不应进入玩家摘要的消息"}}},
        }}

    changes = visible_changes(
        projection(old_pulse_id, old_text, "寻常日子", 1_814_400),
        projection(new_pulse_id, new_text, "巷口热闹", 5_185_800),
        actor, place,
    )
    assert len(changes) == 1
    description = changes[0]["description"]
    assert old_text in description and new_text in description
    assert "当地公开消息" in description and " → " in description
    for internal in ("active_pulses", "expires_tick", "pulse_id", old_pulse_id, new_pulse_id):
        assert internal not in description
    assert "未公开作者备注" not in description and "不应进入玩家摘要" not in description

    matter, = change_matters(changes, {place: {"kind": "place"}})
    assert matter["summary"] == description
    movements = [
        {"actor_id": actor, "kind": "direct", "movement_id": "depart", "from_place_id": place,
         "to_place_id": away, "departed_tick": 1, "arrived_tick": 2, "departure_sequence": 1,
         "arrival_sequence": 1, "departure_event_id": "depart-event", "arrival_event_id": "depart-event"},
        {"actor_id": actor, "kind": "direct", "movement_id": "return", "from_place_id": away,
         "to_place_id": place, "departed_tick": 2, "arrived_tick": 3, "departure_sequence": 2,
         "arrival_sequence": 2, "departure_event_id": "return-event", "arrival_event_id": "return-event"},
    ]
    revisit = scene_revisit_from_movements(movements, actor, place, 3, [])
    assert revisit is not None

    # Exercise the same read-only projection used by a world view. It consumes
    # only the current observer-visible snapshot and the prior visible snapshot.
    state = {
        "current_tick": 3,
        "entities": {
            actor: {"id": actor, "kind": "character", "status": "active", "location_id": place},
            place: {"id": place, "kind": "place", "status": "active", "name": "街区"},
        },
    }
    previous_projection = {
        "entities": {
            actor: {"id": actor, "kind": "character", "status": "active", "location_id": place},
            place: {"id": place, "kind": "place", "status": "active", "name": "街区",
                    "components": {"macro_state": {"active_pulses": [{
                        "pulse_id": old_pulse_id, "text": old_text, "mood_hint": "寻常日子",
                        "expires_tick": 1_814_400, "author_note": "未公开作者备注",
                    }], "private_notes": "不应进入玩家摘要的消息"}}},
        },
    }
    current_projection = {
        "own_active_travel": None,
        "entities": {
            actor: {"id": actor, "kind": "character", "status": "active", "location_id": place},
            place: {"id": place, "kind": "place", "status": "active", "name": "街区",
                    "components": {"macro_state": {"active_pulses": [{
                        "pulse_id": new_pulse_id, "text": new_text, "mood_hint": "巷口热闹",
                        "expires_tick": 5_185_800, "author_note": "未公开作者备注",
                    }], "private_notes": "不应进入玩家摘要的消息"}}},
        },
        "scene_revisit": revisit,
    }
    continuity = project_scene_continuity(
        state, actor, current_projection,
        previous_player_projection=previous_projection, previous_view_tick=1,
        previous_view_event_id=str(uuid4()), movement_history=movements,
    )

    projected_change, = continuity["scene_comparison"]["changes"]
    projected_matter = next(row for row in continuity["continuing_matters"] if row["id"] == place)
    revisit["observations"] = [
        *revisit.get("observations", ()),
        *({"id": row["id"], "title": row["name"] + " · " + row["description"]}
          for row in continuity["scene_comparison"]["changes"]),
    ]
    assert projected_change["description"] == description
    assert projected_matter["summary"] == description
    assert new_text in revisit["observations"][0]["title"]
    assert "未公开作者备注" not in str(continuity) and "不应进入玩家摘要" not in str(continuity)
    assert not any(internal in revisit["observations"][0]["title"] for internal in (
        "active_pulses", "expires_tick", "pulse_id", old_pulse_id, new_pulse_id,
    ))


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


@pytest.mark.parametrize("stable_count", [23, 24, 25])
def test_continuity_prioritizes_visible_changes_past_the_name_list_limit_and_reports_omissions(stable_count):
    from world_engine.application.scene_continuity import _compare_visible_scene

    actor_id, location_id = "actor", "place"
    previous_entities = {location_id: {"kind": "place", "name": "Quay"}}
    current_entities = {location_id: {"kind": "place", "name": "Quay"}}
    for index in range(stable_count):
        person_id, item_id = f"person-{index:02d}", f"item-{index:02d}"
        previous_entities[person_id] = current_entities[person_id] = {
            "id": person_id, "kind": "character", "status": "active", "location_id": location_id,
            "name": f"Person {index}",
        }
        previous_entities[item_id] = current_entities[item_id] = {
            "id": item_id, "kind": "item", "status": "active", "location_id": location_id,
            "name": f"Item {index}",
        }
    previous_entities["person-z"] = {
        "id": "person-z", "kind": "character", "status": "active", "location_id": location_id, "name": "Left person",
    }
    previous_entities["item-z"] = {
        "id": "item-z", "kind": "item", "status": "active", "location_id": location_id, "name": "Removed item",
    }
    current_entities["person-y"] = {
        "id": "person-y", "kind": "person", "status": "active", "location_id": location_id, "name": "New person",
    }
    current_entities["item-y"] = {
        "id": "item-y", "kind": "item", "status": "active", "location_id": location_id, "name": "New item",
    }

    comparison = _compare_visible_scene(
        {"entities": previous_entities}, {"entities": current_entities}, location_id,
        actor_id=actor_id, as_of_tick=10, current_tick=20, evidence_id=None,
    )

    assert comparison is not None
    assert comparison["newly_visible_people"] == [{"id": "person-y", "name": "New person"}]
    assert comparison["newly_visible_items"] == [{"id": "item-y", "name": "New item"}]
    assert comparison["no_longer_visible_people"] == [{"id": "person-z", "name": "Left person"}]
    assert comparison["no_longer_visible_items"] == [{"id": "item-z", "name": "Removed item"}]
    assert comparison["currently_visible_people"][0]["id"] == "person-y"
    assert comparison["previously_visible_people"][0]["id"] == "person-z"
    assert comparison["currently_visible_items"][0]["id"] == "item-y"
    assert comparison["previously_visible_items"][0]["id"] == "item-z"
    assert "omitted_counts" not in comparison


def test_continuity_diff_is_bounded_with_explicit_remaining_counts():
    from world_engine.application.scene_continuity import _compare_visible_scene

    current_entities = {
        f"person-{index:02d}": {
            "id": f"person-{index:02d}", "kind": "character", "status": "active",
            "location_id": "place", "name": f"Person {index}",
        }
        for index in range(25)
    }
    comparison = _compare_visible_scene(
        {"entities": {}}, {"entities": current_entities}, "place",
        actor_id="actor", as_of_tick=10, current_tick=20, evidence_id=None,
    )

    assert comparison is not None
    assert len(comparison["newly_visible_people"]) == 24
    assert comparison["omitted_counts"] == {"newly_visible_people": 1}


def test_continuity_uses_branch_ordered_direct_and_journey_movement_window():
    actor_id, place_id = str(uuid4()), str(uuid4())
    movements = [
        {"actor_id": actor_id, "movement_id": "earlier-arrival", "kind": "direct",
         "from_place_id": "old", "to_place_id": place_id, "departed_tick": 4, "arrived_tick": 6,
         "departure_sequence": 2, "arrival_sequence": 2, "departure_event_id": "earlier-arrival",
         "arrival_event_id": "earlier-arrival"},
        {"actor_id": actor_id, "movement_id": "earlier-departure", "kind": "direct",
         "from_place_id": place_id, "to_place_id": "old", "departed_tick": 6, "arrived_tick": 10,
         "departure_sequence": 3, "arrival_sequence": 3, "departure_event_id": "earlier-departure",
         "arrival_event_id": "earlier-departure"},
        {"actor_id": actor_id, "movement_id": "latest-departure", "kind": "direct",
         "from_place_id": place_id, "to_place_id": "hill", "departed_tick": 10, "arrived_tick": 15,
         "departure_sequence": 7, "arrival_sequence": 7, "departure_event_id": "latest-departure",
         "arrival_event_id": "latest-departure"},
        {"actor_id": actor_id, "movement_id": "latest-return", "kind": "journey",
         "from_place_id": "hill", "to_place_id": place_id, "departed_tick": 15, "arrived_tick": 21,
         "departure_sequence": 9, "arrival_sequence": 12, "departure_event_id": "journey-departure",
         "arrival_event_id": "journey-arrival"},
    ]
    state = {
        "current_tick": 22,
        "entities": {
            actor_id: {"id": actor_id, "kind": "character", "status": "active", "location_id": place_id},
            place_id: {"id": place_id, "kind": "place", "status": "active", "name": "Quay"},
        },
    }
    projection = {
        "own_active_travel": None,
        "entities": {
            actor_id: {"id": actor_id, "kind": "character", "status": "active", "location_id": place_id},
            place_id: {"id": place_id, "kind": "place", "status": "active", "name": "Quay"},
        },
        "scene_revisit": {
            "departed_tick": "10", "returned_tick": "21",
            "departure_event_id": "latest-departure", "arrival_event_id": "journey-arrival",
        },
        "local_ambient_observations": [
            {"id": "before", "title": "Before", "description": "Before leaving.", "start_tick": "9"},
            {"id": "during", "title": "During", "description": "While away.", "start_tick": "18"},
            {"id": "returned", "title": "Returned", "description": "At return.", "start_tick": "21"},
            {"id": "after", "title": "After", "description": "After return.", "start_tick": "22"},
        ],
    }

    continuity = project_scene_continuity(state, actor_id, projection, movement_history=movements)

    assert continuity["return_window"] == {
        "departure_tick": "10", "arrival_tick": "21",
        "departure_event_id": "latest-departure", "arrival_event_id": "journey-arrival",
        "departure_sequence": "7", "arrival_sequence": "12",
    }
    assert continuity["previous_visit"] == {
        "arrival_tick": "6", "departure_tick": "10",
        "arrival_event_id": "earlier-arrival", "departure_event_id": "latest-departure",
    }
    assert [row["id"] for row in continuity["since_return"]] == ["during", "returned"]

    no_departure = project_scene_continuity(
        state, actor_id, projection, movement_history=movements[:2] + movements[3:],
    )
    assert "return_window" not in no_departure and "previous_visit" not in no_departure


def test_continuity_reports_omitted_public_change_cards_after_24():
    from world_engine.application.scene_continuity import _compare_visible_scene

    old_entities = {"place": {"kind": "place", "name": "Quay"}}
    new_entities = {"place": {"kind": "place", "name": "Quay"}}
    for index in range(27):
        ident = f"item-{index:02d}"
        old_entities[ident] = {
            "id": ident, "kind": "item", "status": "active", "location_id": "place",
            "name": f"Item {index}", "components": {"public_description": "old public detail"},
        }
        new_entities[ident] = {
            "id": ident, "kind": "item", "status": "active", "location_id": "place",
            "name": f"Item {index}", "components": {"public_description": "new public detail"},
        }

    comparison = _compare_visible_scene(
        {"entities": old_entities}, {"entities": new_entities}, "place",
        actor_id="actor", as_of_tick=10, current_tick=20, evidence_id=None,
    )

    assert comparison is not None
    assert len(comparison["changes"]) == 24
    assert comparison["omitted_counts"] == {"changes": 3}
