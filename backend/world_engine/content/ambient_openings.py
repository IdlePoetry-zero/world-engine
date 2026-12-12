"""Optional calendar checks for existing settlements in a story pack."""
from collections import Counter

from world_engine.domain.ambient_events import AmbientEventPolicy, build_ambient_event_schedule


def gathering_opportunities(state, registered, *, interval_days=12, chance_basis_points=1800):
    locations = Counter(
        npc.location_id for npc in state.entities.values()
        if npc.status == "active" and npc.kind in {"person", "character"}
        and npc.id != state.player_id and npc.location_id is not None
    )
    for place_id in sorted(locations, key=str):
        place = state.entities.get(place_id)
        if (locations[place_id] < 2 or not place or place.status != "active"
                or place.kind not in {"location", "place"}):
            continue
        policy = AmbientEventPolicy(
            scope_kind="region", scope_id=place.id, check_every_days=interval_days,
            chance_basis_points=chance_basis_points, cooldown_days=3,
        )
        day = 1 + place.id.int % interval_days
        event = build_ambient_event_schedule(
            state, policy, first_tick=state.current_tick + day * state.calendar.day_seconds,
        )
        if event.id not in registered:
            yield event
