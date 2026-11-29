from uuid import uuid4

from world_engine.content.organization_practices import install_versioned_organization_practices
from world_engine.domain.components import DailyRoutineComponent, NeedPressureComponent, NeedsComponent
from world_engine.domain.models import WorldEntity, WorldState


def test_opt_in_practices_vary_existing_needs_without_adding_food():
    place_id, person_id = uuid4(), uuid4()
    place = WorldEntity(id=place_id, kind="place", name="North Station")
    person = WorldEntity(
        id=person_id,
        kind="character",
        name="Mina",
        location_id=place_id,
        components={
            "needs": {"rest": {"value": 70}},
            "public_role": "night rail dispatcher",
        },
    )
    state = WorldState(entities={place_id: place, person_id: person})

    result = install_versioned_organization_practices(state, pack_version="2.16.0")
    needs = NeedsComponent.model_validate(result.entities[person_id].components["needs"])
    pressure = NeedPressureComponent.model_validate(result.entities[person_id].components["need_pressure"])
    routine = DailyRoutineComponent.model_validate(result.entities[person_id].components["daily_routine"])

    assert needs.food is None
    assert set(pressure.rates_per_day) == {"rest"}
    assert len(routine.windows) == 1
    assert routine.windows[0].activity == "work"
    assert routine.windows[0].rest_strain_per_day > 0


def test_legacy_pack_version_does_not_apply_personal_pressure_practices():
    place_id, person_id = uuid4(), uuid4()
    state = WorldState(entities={
        place_id: WorldEntity(id=place_id, kind="place", name="Old Town"),
        person_id: WorldEntity(
            id=person_id,
            kind="character",
            name="Ari",
            location_id=place_id,
            components={"needs": {"rest": {"value": 70}}},
        ),
    })

    result = install_versioned_organization_practices(state, pack_version="2.15.9")

    assert result == state
    assert "need_pressure" not in result.entities[person_id].components
    assert "daily_routine" not in result.entities[person_id].components


def test_gensokyo_19_gets_routine_pressure_without_creating_food_needs():
    place_id, person_id = uuid4(), uuid4()
    place = WorldEntity(id=place_id, kind="place", name="Night market")
    person = WorldEntity(
        id=person_id,
        kind="character",
        name="Mystia",
        location_id=place_id,
        components={
            "needs": {"rest": {"value": 70}},
            "daily_routine": {"windows": [
                {
                    "window_id": str(uuid4()), "start_second": 7 * 3_600,
                    "duration_seconds": 5 * 3_600, "activity": "rest", "place_id": str(place_id),
                },
                {
                    "window_id": str(uuid4()), "start_second": 20 * 3_600,
                    "duration_seconds": 2 * 3_600, "activity": "work", "place_id": str(place_id),
                },
            ]},
            "decision_availability": {
                "version": "decision_availability.v1",
                "windows": [
                    {"start_second": 0, "duration_seconds": 6 * 3_600},
                    {"start_second": 18 * 3_600, "duration_seconds": 6 * 3_600},
                ],
            },
        },
    )
    state = WorldState(entities={place_id: place, person_id: person})

    result = install_versioned_organization_practices(
        state, pack_version="1.9.0", pack_id="author.gensokyo-world",
    )
    needs = NeedsComponent.model_validate(result.entities[person_id].components["needs"])
    routine = DailyRoutineComponent.model_validate(result.entities[person_id].components["daily_routine"])

    assert needs.food is None
    assert routine.windows[1].rest_strain_per_day > 0
    assert result.entities[person_id].components["decision_availability"] == person.components["decision_availability"]
