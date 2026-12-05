from world_engine.application.visibility import _scene_revisit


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
