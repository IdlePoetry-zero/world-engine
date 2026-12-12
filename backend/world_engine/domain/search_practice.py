"""Deterministic searches vary with available evidence, context and approach."""
from decimal import Decimal


def choose_search_target(state, actor_id, place, targets, focus):
    recent = state.current_tick - state.calendar.day_seconds * 3
    attempts = sum(
        record.search_focus == focus and record.subject_id == place.id and
        (record.holder_id or record.owner_id) == actor_id and recent <= record.received_tick <= state.current_tick
        for record in state.knowledge
    )

    def difficulty(item):
        level = item.components.get("search_difficulty", 50)
        modifier = place.components.get("search_difficulty_modifier", 0)
        return max(0, min(100, (level if type(level) is int else 50) +
                          (modifier if type(modifier) is int else 0)))

    # Try other reachable leads after a failed method rather than permanently
    # hiding them behind the lexically first entity.
    candidates = sorted(targets, key=lambda item: (difficulty(item), str(item.id)))
    chosen = candidates[attempts % len(candidates)]
    return chosen, difficulty(chosen), attempts


def search_chance(skill: Decimal, difficulty: int, attempts: int, *, focused: bool, has_lead: bool) -> int:
    situational = 6 * int(focused) + 12 * int(has_lead) + 3 * min(3, attempts)
    return max(5, min(95, 40 + int(skill // Decimal("2")) - difficulty * 2 // 5 + situational))
