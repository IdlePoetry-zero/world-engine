"""Compatibility path for users of the public progress functions."""
from world_engine.simulation.progress import (
    build_simulation_job_progress_for_target,
    initial_living_beat_run_baseline,
)

__all__ = ["build_simulation_job_progress_for_target", "initial_living_beat_run_baseline"]
