"""Common simulation boundary order and stale input signal."""

class StaleDecisionResponse(ValueError):
    """A model decision no longer matches the world snapshot that requested it."""


_PHASE_ORDER = {
    "environment": 0,
    "delivery": 1,
    "decision": 2,
    "resolution": 3,
    "observation": 4,
    "maintenance": 5,
}
