"""Bounded policy for read-only living NPC decision prefetch."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NpcBeatPrefetchPolicy:
    """Production defaults parallelize only engine-approved living-beat batches."""

    enabled: bool = True
    max_concurrency: int = 3
    max_batch_size: int = 4
    max_window_days: int = 7
    max_total_prefetch_calls: int = 12
    deadline_seconds: float = 90.0

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ValueError("NPC prefetch enabled must be a boolean")
        if not 1 <= self.max_concurrency <= 4:
            raise ValueError("NPC prefetch concurrency must be between 1 and 4")
        if not 1 <= self.max_batch_size <= 4:
            raise ValueError("NPC prefetch batch size must be between 1 and 4")
        if not 1 <= self.max_window_days <= 7:
            raise ValueError("NPC prefetch window must be between 1 and 7 days")
        if not 0 <= self.max_total_prefetch_calls <= 64:
            raise ValueError("NPC prefetch total call budget must be between 0 and 64")
        if not 1.0 <= self.deadline_seconds <= 180.0:
            raise ValueError("NPC prefetch deadline must be between 1 and 180 seconds")

    @classmethod
    def from_environment(cls) -> NpcBeatPrefetchPolicy:
        enabled_value = os.environ.get("WORLD_ENGINE_LIVING_NPC_PREFETCH", "on").strip().lower()
        enabled = enabled_value not in {"0", "false", "no", "off", "disabled"}
        concurrency = int(os.environ.get("WORLD_ENGINE_LIVING_NPC_PREFETCH_CONCURRENCY", "3"))
        batch_size = int(os.environ.get("WORLD_ENGINE_LIVING_NPC_PREFETCH_BATCH_SIZE", "4"))
        window_days = int(os.environ.get("WORLD_ENGINE_LIVING_NPC_PREFETCH_WINDOW_DAYS", "7"))
        total_budget = int(os.environ.get("WORLD_ENGINE_LIVING_NPC_PREFETCH_TOTAL_BUDGET", "12"))
        deadline = float(os.environ.get("WORLD_ENGINE_LIVING_NPC_PREFETCH_DEADLINE_SECONDS", "90"))
        return cls(
            enabled=enabled,
            max_concurrency=concurrency,
            max_batch_size=batch_size,
            max_window_days=window_days,
            max_total_prefetch_calls=total_budget,
            deadline_seconds=deadline,
        )
