from world_engine.application.visibility import _scene_revisit, scene_revisit_from_movements


def trip(origin, destination, start, end, status="arrived"):
    return {"from_place_id": origin, "to_place_id": destination, "departed_tick": start,
            "resolved_tick": end, "status": status}


def test_only_latest_completed_return_and_currently_visible_observations_in_its_interval():
    journeys = [trip("A", "B", 2, 4), trip("B", "A", 10, 12), trip("A", "C", 14, 16),
                trip("C", "A", 20, 22)]
    observations = [{"id": str(tick), "title": f"sighting {tick}", "start_tick": tick}
                    for tick in (3, 14, 15, 22, 23)]
    assert _scene_revisit(journeys, "A", 25, observations) == {
        "departed_tick": "14", "returned_tick": "22",
        "observations": [{"id": "15", "title": "sighting 15"}, {"id": "22", "title": "sighting 22"}]}
    assert _scene_revisit(journeys, "B", 25, observations) is None
    assert _scene_revisit(journeys[:1], "B", 4, observations) is None
    assert _scene_revisit([trip("A", "B", 2, 3, "interrupted"), journeys[1]], "A", 12, []) is None


def test_latest_scene_revisit_combines_direct_and_long_moves_in_event_order():
    actor = "player"
    movements = [
        {"actor_id": actor, "kind": "direct", "movement_id": "old-arrival",
         "from_place_id": "B", "to_place_id": "A", "departed_tick": 4, "arrived_tick": 6,
         "departure_sequence": 2, "arrival_sequence": 2, "departure_event_id": "old-arrival",
         "arrival_event_id": "old-arrival"},
        {"actor_id": actor, "kind": "direct", "movement_id": "old-departure",
         "from_place_id": "A", "to_place_id": "B", "departed_tick": 6, "arrived_tick": 10,
         "departure_sequence": 3, "arrival_sequence": 3, "departure_event_id": "old-departure",
         "arrival_event_id": "old-departure"},
        {"actor_id": actor, "kind": "direct", "movement_id": "latest-departure",
         "from_place_id": "A", "to_place_id": "C", "departed_tick": 10, "arrived_tick": 15,
         "departure_sequence": 7, "arrival_sequence": 7, "departure_event_id": "latest-departure",
         "arrival_event_id": "latest-departure"},
        {"actor_id": actor, "kind": "journey", "movement_id": "latest-return",
         "from_place_id": "C", "to_place_id": "A", "departed_tick": 15, "arrived_tick": 21,
         "departure_sequence": 9, "arrival_sequence": 12, "departure_event_id": "journey-departure",
         "arrival_event_id": "journey-arrival"},
        {"actor_id": "someone-else", "kind": "direct", "movement_id": "foreign",
         "from_place_id": "A", "to_place_id": "D", "departed_tick": 15, "arrived_tick": 22,
         "departure_sequence": 13, "arrival_sequence": 13, "departure_event_id": "foreign",
         "arrival_event_id": "foreign"},
        {"actor_id": actor, "kind": "journey", "movement_id": "incomplete",
         "from_place_id": "A", "to_place_id": "D", "departed_tick": 22, "arrived_tick": 24,
         "departure_sequence": 14, "arrival_sequence": 14, "departure_event_id": "incomplete",
         "arrival_event_id": "incomplete"},
    ]
    observations = [{"id": str(tick), "title": f"public {tick}", "start_tick": tick}
                    for tick in (9, 10, 15, 21, 22)]

    revisit = scene_revisit_from_movements(movements, actor, "A", 22, observations)

    assert revisit == {
        "departed_tick": "10", "returned_tick": "21",
        "departure_event_id": "latest-departure", "arrival_event_id": "journey-arrival",
        "departure_sequence": "7", "arrival_sequence": "12",
        "observations": [
            {"id": "15", "title": "public 15"}, {"id": "21", "title": "public 21"},
        ],
    }
    assert scene_revisit_from_movements(movements, actor, "A", 20, observations) is None
