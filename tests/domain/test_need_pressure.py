from uuid import uuid4

from world_engine.domain.background_routine import advance_background_routine
from world_engine.domain.components import (
    DailyRoutineComponent,
    DailyRoutineWindow,
    NeedPressureComponent,
    NeedValue,
    NeedsComponent,
)
from world_engine.domain.needs import advance_passive_needs, next_deprivation_damage_tick


def test_pressure_changes_only_needs_already_present_and_can_remove_food_decay():
    pressure = NeedPressureComponent(rates_per_day={"rest": 0}, rest_recovery_per_day=0)
    needs = NeedsComponent(rest=NeedValue(value=50))

    advanced = advance_passive_needs(
        needs, from_tick=0, to_tick=86_400, day_seconds=86_400, pressure=pressure,
    ).needs

    assert advanced.food is None
    assert advanced.rest is not None and advanced.rest.value == 50


def test_deprivation_boundary_uses_personal_food_and_water_rates():
    needs = NeedsComponent(
        food=NeedValue(value=10, critical_below=20),
        water=NeedValue(value=10, critical_below=20),
    )
    pressure = NeedPressureComponent(rates_per_day={"food": 10, "water": 0})

    assert next_deprivation_damage_tick(
        needs, from_tick=0, day_seconds=86_400, pressure=pressure,
    ) == 86_400


def test_work_window_adds_personal_rest_strain_at_its_registered_place():
    place_id = uuid4()
    needs = NeedsComponent(rest=NeedValue(value=50))
    routine = DailyRoutineComponent(windows=[DailyRoutineWindow(
        window_id=uuid4(),
        start_second=0,
        duration_seconds=86_400,
        activity="work",
        place_id=place_id,
        rest_strain_per_day=24,
    )])

    result = advance_background_routine(
        needs,
        inventory=None,
        resources={},
        metadata={},
        routine=routine,
        pressure=NeedPressureComponent(rates_per_day={"rest": 0}, rest_recovery_per_day=0),
        location_id=place_id,
        from_tick=0,
        to_tick=86_400,
        day_seconds=86_400,
    )

    assert result.needs.rest is not None and result.needs.rest.value == 26
