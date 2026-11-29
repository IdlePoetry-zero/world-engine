"""Small shared policy for whether an NPC has a concrete health concern to review."""

from __future__ import annotations

from .components import HealthComponent


# A health deficit alone is weak evidence of a new injury. Only a plainly
# substantial deficit may act as a health concern without an injury record.
SEVERE_HEALTH_REVIEW_FRACTION_NUMERATOR = 1
SEVERE_HEALTH_REVIEW_FRACTION_DENOMINATOR = 2


def needs_health_response_choice(health: HealthComponent) -> bool:
    """Return true for untreated injuries or a declared severe health deficit.

    Ordinary initialization variance (for example 92/100) does not imply a new
    injury. Damage events create explicit untreated injury records; for an
    otherwise unannotated deficit, the half-health threshold is deliberately
    conservative and leaves minor deficits out of the injury-choice path.
    """
    if any(not injury.treated for injury in health.injuries):
        return True
    return (
        health.current * SEVERE_HEALTH_REVIEW_FRACTION_DENOMINATOR
        <= health.maximum * SEVERE_HEALTH_REVIEW_FRACTION_NUMERATOR
    )
