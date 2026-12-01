"""Macro-level world evolution: regional atmosphere, progress clocks, and irreversible world scars.

Unlike short-lived zero-side-effect ambient notices that vanish after 14 days,
macro evolution tracks slow structural drift (prosperity, order, tension, cultural_shift),
multi-segment Progress Clocks (4..12 segments) that advance or recede from real world
conditions and actor interventions, and irreversible World Scars that visibly reshape
a world over years and decades.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .json_types import JsonObject

if TYPE_CHECKING:
    from .components import ScheduledEventRecord
    from .models import WorldState


MACRO_EVOLUTION_EVENT_TYPE = "core.macro_evolution_recorded.v1"
MACRO_EVOLUTION_BEAT_HANDLER = "world.macro_evolution_beat"
MACRO_EVOLUTION_BEAT_VERSION = "1.0.0"
MAX_CLOCKS_PER_REGION = 12
MAX_WORLD_SCARS_PER_REGION = 32

MacroClockCategory = Literal[
    "economy",
    "order_and_security",
    "faction_power",
    "culture_and_ideology",
    "ecology_and_anomaly",
    "infrastructure",
]
MacroClockStatus = Literal["active", "resolved", "triggered"]
MacroTagToken = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_.:-]+$")]


class _MacroModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class MacroProgressClock(_MacroModel):
    """A multi-stage structural arc (e.g., canal siltation 2/6, trade boom 3/6)."""

    clock_id: UUID
    title: str = Field(min_length=1, max_length=120)
    category: MacroClockCategory
    progress: StrictInt = Field(default=0, ge=0, le=12)
    segments: StrictInt = Field(default=6, ge=4, le=12)
    status: MacroClockStatus = "active"
    consequence_summary: str = Field(min_length=1, max_length=320)

    @model_validator(mode="after")
    def progress_within_segments(self) -> MacroProgressClock:
        if self.progress > self.segments:
            raise ValueError("clock progress cannot exceed segments")
        return self


class WorldScarRecord(_MacroModel):
    """An irreversible historical mark left on a place/region when a clock triggers."""

    scar_id: UUID
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=360)
    applied_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)
    source_clock_id: UUID | None = None
    tags: tuple[MacroTagToken, ...] = Field(default=(), max_length=6)


class MacroStateComponent(_MacroModel):
    """Reducer-owned structural macro state attached to a place or region."""

    prosperity: StrictInt = Field(default=50, ge=0, le=100)
    order: StrictInt = Field(default=50, ge=0, le=100)
    tension: StrictInt = Field(default=20, ge=0, le=100)
    cultural_shift: StrictInt = Field(default=0, ge=0, le=100)
    clocks: tuple[MacroProgressClock, ...] = Field(default=(), max_length=MAX_CLOCKS_PER_REGION)
    world_scars: tuple[WorldScarRecord, ...] = Field(default=(), max_length=MAX_WORLD_SCARS_PER_REGION)
    revision: StrictInt = Field(default=1, ge=1)
    last_event_id: UUID | None = None


class MacroEvolutionRecordedEvent(_MacroModel):
    """Auditable, replayable structural update to a region's macro indicators, clocks, or scars."""

    type: Literal["core.macro_evolution_recorded.v1"] = MACRO_EVOLUTION_EVENT_TYPE
    event_id: UUID = Field(default_factory=uuid4)
    region_id: UUID
    recorded_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)
    prosperity_delta: StrictInt = Field(default=0, ge=-25, le=25)
    order_delta: StrictInt = Field(default=0, ge=-25, le=25)
    tension_delta: StrictInt = Field(default=0, ge=-25, le=25)
    cultural_shift_delta: StrictInt = Field(default=0, ge=-25, le=25)
    upsert_clock: MacroProgressClock | None = None
    clock_tick_id: UUID | None = None
    clock_tick_delta: StrictInt = Field(default=0, ge=-3, le=3)
    new_scar: WorldScarRecord | None = None
    reason: str = Field(min_length=1, max_length=320)
    visibility: JsonObject = Field(default_factory=lambda: {"policy": "public"})

    @model_validator(mode="after")
    def has_meaningful_change(self) -> MacroEvolutionRecordedEvent:
        if (
            self.prosperity_delta == 0
            and self.order_delta == 0
            and self.tension_delta == 0
            and self.cultural_shift_delta == 0
            and self.upsert_clock is None
            and self.clock_tick_id is None
            and self.new_scar is None
        ):
            raise ValueError("macro evolution event must carry at least one indicator, clock, or scar change")
        if self.clock_tick_id is not None and self.clock_tick_delta == 0:
            raise ValueError("clock_tick_id requires a non-zero clock_tick_delta")
        return self


def apply_macro_evolution_to_component(
    raw_component: object | None, event: MacroEvolutionRecordedEvent,
) -> dict[str, object]:
    """Deterministically advance regional atmosphere, clocks, and irreversible world scars."""
    current = (
        MacroStateComponent.model_validate(raw_component)
        if raw_component is not None
        else MacroStateComponent()
    )
    clocks = list(current.clocks)
    scars = list(current.world_scars)

    if event.upsert_clock is not None:
        replaced = False
        for idx, existing in enumerate(clocks):
            if existing.clock_id == event.upsert_clock.clock_id:
                clocks[idx] = event.upsert_clock
                replaced = True
                break
        if not replaced:
            clocks.append(event.upsert_clock)
        if len(clocks) > MAX_CLOCKS_PER_REGION:
            clocks = clocks[-MAX_CLOCKS_PER_REGION:]

    if event.clock_tick_id is not None:
        for idx, existing in enumerate(clocks):
            if existing.clock_id == event.clock_tick_id and existing.status == "active":
                next_progress = max(0, min(existing.segments, existing.progress + event.clock_tick_delta))
                next_status: MacroClockStatus = (
                    "triggered" if next_progress >= existing.segments
                    else "resolved" if next_progress == 0 and event.clock_tick_delta < 0
                    else "active"
                )
                clocks[idx] = existing.model_copy(
                    update={"progress": next_progress, "status": next_status},
                )
                if next_status == "triggered" and event.new_scar is None:
                    scars.append(
                        WorldScarRecord(
                            scar_id=event.event_id,
                            title=existing.title,
                            summary=existing.consequence_summary,
                            applied_tick=event.recorded_tick,
                            source_clock_id=existing.clock_id,
                            tags=(f"clock.{existing.category}",),
                        )
                    )
                break

    if event.new_scar is not None and not any(s.scar_id == event.new_scar.scar_id for s in scars):
        scars.append(event.new_scar)
    if len(scars) > MAX_WORLD_SCARS_PER_REGION:
        scars = scars[-MAX_WORLD_SCARS_PER_REGION:]

    updated = MacroStateComponent(
        prosperity=max(0, min(100, current.prosperity + event.prosperity_delta)),
        order=max(0, min(100, current.order + event.order_delta)),
        tension=max(0, min(100, current.tension + event.tension_delta)),
        cultural_shift=max(0, min(100, current.cultural_shift + event.cultural_shift_delta)),
        clocks=tuple(clocks),
        world_scars=tuple(scars),
        revision=current.revision + 1,
        last_event_id=event.event_id,
    )
    return updated.model_dump(mode="json")


def build_macro_evolution_schedule(
    state: WorldState,
    region_id: UUID,
    *,
    first_tick: int,
    check_every_days: int = 30,
    max_runs: int = 100_000,
) -> ScheduledEventRecord:
    """Create a monthly/quarterly macro evolution beat schedule for one region/place."""
    from .components import ScheduledEventRecord

    region = state.entities.get(region_id)
    if region is None or region.kind not in {"place", "location"}:
        raise ValueError("Macro evolution beat requires a registered place or region entity")
    interval = state.calendar.day_seconds * max(1, check_every_days)
    return ScheduledEventRecord(
        id=uuid5(region_id, f"{MACRO_EVOLUTION_BEAT_HANDLER}:{MACRO_EVOLUTION_BEAT_VERSION}"),
        due_tick=first_tick,
        phase="decision",
        priority=-15,
        handler_id=MACRO_EVOLUTION_BEAT_HANDLER,
        handler_version=MACRO_EVOLUTION_BEAT_VERSION,
        repeat_ticks=interval,
        max_runs=max_runs,
        payload={
            "region_id": str(region_id),
            "check_every_days": max(1, check_every_days),
        },
    )
