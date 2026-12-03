"""Macro-level world evolution: regional atmosphere, progress clocks, and irreversible world scars.

Unlike short-lived zero-side-effect ambient notices that vanish after 14 days,
macro evolution tracks slow structural drift (prosperity, order, tension, cultural_shift),
multi-segment Progress Clocks (4..12 segments) that advance or recede from real world
conditions and actor interventions, and irreversible World Scars that visibly reshape
a world over years and decades.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal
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
MAX_PULSES_PER_REGION = 3
MAX_RUMORS_PER_REGION = 8
MAX_ORG_STANCES_PER_REGION = 6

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
MacroIndicatorName = Literal["prosperity", "order", "tension", "cultural_shift"]
MACRO_INDICATORS: tuple[MacroIndicatorName, ...] = ("prosperity", "order", "tension", "cultural_shift")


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


class WorldPulseNote(_MacroModel):
    """Genre-agnostic atmospheric or rhythmic pulse note for a place or region."""

    pulse_id: UUID
    text: str = Field(min_length=1, max_length=240)
    mood_hint: str = Field(default="", max_length=64)
    expires_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)


class RumorNote(_MacroModel):
    """Lightweight local word-of-mouth note circulating in a place or region."""

    rumor_id: UUID
    text: str = Field(min_length=1, max_length=240)
    subject_ids: tuple[UUID, ...] = Field(default=(), max_length=4)
    source_refs: tuple[UUID, ...] = Field(default=(), max_length=16, exclude_if=lambda value: not value)
    source_event_id: UUID | None = None
    updated_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)


ORGANIZATION_KINDS = frozenset({"organization", "government", "company", "faction", "polity"})


class OrgStanceNote(_MacroModel):
    """Meso-level collective stance or public notice from a local organization or community."""

    stance_id: UUID
    organization_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    org_name: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=240)
    related_clock_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    updated_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)


class MacroStateComponent(_MacroModel):
    """Reducer-owned structural macro state attached to a place or region."""

    prosperity: StrictInt = Field(default=50, ge=0, le=100)
    order: StrictInt = Field(default=50, ge=0, le=100)
    tension: StrictInt = Field(default=20, ge=0, le=100)
    cultural_shift: StrictInt = Field(default=0, ge=0, le=100)
    clocks: tuple[MacroProgressClock, ...] = Field(default=(), max_length=MAX_CLOCKS_PER_REGION)
    world_scars: tuple[WorldScarRecord, ...] = Field(default=(), max_length=MAX_WORLD_SCARS_PER_REGION)
    active_pulses: tuple[WorldPulseNote, ...] = Field(
        default=(), max_length=MAX_PULSES_PER_REGION, exclude_if=lambda value: not value,
    )
    local_rumors: tuple[RumorNote, ...] = Field(
        default=(), max_length=MAX_RUMORS_PER_REGION, exclude_if=lambda value: not value,
    )
    org_stances: tuple[OrgStanceNote, ...] = Field(
        default=(), max_length=MAX_ORG_STANCES_PER_REGION, exclude_if=lambda value: not value,
    )
    # These IDs/field names are reducer-owned publication metadata. Public views
    # always read their values from the authoritative state above.
    public_indicators: tuple[MacroIndicatorName, ...] = Field(
        default=(), max_length=4, exclude_if=lambda value: not value,
    )
    public_clock_ids: tuple[UUID, ...] = Field(
        default=(), max_length=MAX_CLOCKS_PER_REGION, exclude_if=lambda value: not value,
    )
    public_scar_ids: tuple[UUID, ...] = Field(
        default=(), max_length=MAX_WORLD_SCARS_PER_REGION, exclude_if=lambda value: not value,
    )
    public_pulse_ids: tuple[UUID, ...] = Field(
        default=(), max_length=MAX_PULSES_PER_REGION, exclude_if=lambda value: not value,
    )
    public_rumor_ids: tuple[UUID, ...] = Field(
        default=(), max_length=MAX_RUMORS_PER_REGION, exclude_if=lambda value: not value,
    )
    public_org_stance_ids: tuple[UUID, ...] = Field(
        default=(), max_length=MAX_ORG_STANCES_PER_REGION, exclude_if=lambda value: not value,
    )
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
    add_pulse: WorldPulseNote | None = Field(default=None, exclude_if=lambda value: value is None)
    add_rumor: RumorNote | None = Field(default=None, exclude_if=lambda value: value is None)
    add_org_stance: OrgStanceNote | None = Field(default=None, exclude_if=lambda value: value is None)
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
            and self.add_pulse is None
            and self.add_rumor is None
            and self.add_org_stance is None
        ):
            raise ValueError(
                "macro evolution event must carry at least one indicator, clock, scar, pulse, rumor, or org stance change"
            )
        if self.clock_tick_id is not None and self.clock_tick_delta == 0:
            raise ValueError("clock_tick_id requires a non-zero clock_tick_delta")
        return self


def apply_macro_evolution_to_component(
    raw_component: object | None, event: MacroEvolutionRecordedEvent,
) -> dict[str, object]:
    """Deterministically advance regional atmosphere, clocks, world scars, pulses, and local rumors."""
    current = (
        MacroStateComponent.model_validate(raw_component)
        if raw_component is not None
        else MacroStateComponent()
    )
    updated_values = _apply_macro_change(current, event)
    public_indicators = set(current.public_indicators)
    public_clock_ids = set(current.public_clock_ids)
    public_scar_ids = set(current.public_scar_ids)
    public_pulse_ids = set(current.public_pulse_ids)
    public_rumor_ids = set(current.public_rumor_ids)
    public_org_stance_ids = set(current.public_org_stance_ids)
    if event.visibility.get("policy") == "public":
        # A public upsert explicitly publishes that clock. A tick only remains
        # public when the clock was already public; its truth comes from the
        # reducer's authoritative after-state, never an independently advanced copy.
        if event.upsert_clock is not None:
            public_clock_ids.add(event.upsert_clock.clock_id)
        if event.new_scar is not None and any(
            scar.scar_id == event.new_scar.scar_id and scar == event.new_scar
            for scar in updated_values["world_scars"]
        ):
            public_scar_ids.add(event.new_scar.scar_id)
        # A scar created by an actually triggered clock is public only when this
        # event itself is public. It is taken from the real reducer result.
        if event.new_scar is None and any(
            scar.scar_id == event.event_id for scar in updated_values["world_scars"]
        ):
            public_scar_ids.add(event.event_id)
        if event.add_pulse is not None:
            public_pulse_ids.add(event.add_pulse.pulse_id)
        if event.add_rumor is not None:
            public_rumor_ids.add(event.add_rumor.rumor_id)
        if event.add_org_stance is not None:
            public_org_stance_ids.add(event.add_org_stance.stance_id)
    else:
        for name, delta in (
            ("prosperity", event.prosperity_delta),
            ("order", event.order_delta),
            ("tension", event.tension_delta),
            ("cultural_shift", event.cultural_shift_delta),
        ):
            if delta:
                public_indicators.discard(name)
        if event.clock_tick_id is not None:
            public_clock_ids.discard(event.clock_tick_id)
        if event.upsert_clock is not None:
            public_clock_ids.discard(event.upsert_clock.clock_id)
        if event.add_pulse is not None:
            public_pulse_ids.discard(event.add_pulse.pulse_id)
        if event.add_rumor is not None:
            public_rumor_ids.discard(event.add_rumor.rumor_id)
        if event.add_org_stance is not None:
            public_org_stance_ids.discard(event.add_org_stance.stance_id)

    # Eviction from the bounded authoritative history also evicts publication.
    current_clock_ids = {clock.clock_id for clock in updated_values["clocks"]}
    current_scar_ids = {scar.scar_id for scar in updated_values["world_scars"]}
    current_pulse_ids = {pulse.pulse_id for pulse in updated_values["active_pulses"]}
    current_rumor_ids = {rumor.rumor_id for rumor in updated_values["local_rumors"]}
    current_org_stance_ids = {stance.stance_id for stance in updated_values["org_stances"]}
    public_clock_ids.intersection_update(current_clock_ids)
    public_scar_ids.intersection_update(current_scar_ids)
    public_pulse_ids.intersection_update(current_pulse_ids)
    public_rumor_ids.intersection_update(current_rumor_ids)
    public_org_stance_ids.intersection_update(current_org_stance_ids)

    updated = MacroStateComponent(
        **updated_values,
        public_indicators=tuple(name for name in MACRO_INDICATORS if name in public_indicators),
        public_clock_ids=tuple(sorted(public_clock_ids, key=str)),
        public_scar_ids=tuple(sorted(public_scar_ids, key=str)),
        public_pulse_ids=tuple(sorted(public_pulse_ids, key=str)),
        public_rumor_ids=tuple(sorted(public_rumor_ids, key=str)),
        public_org_stance_ids=tuple(sorted(public_org_stance_ids, key=str)),
        revision=current.revision + 1,
        last_event_id=event.event_id,
    )
    return updated.model_dump(mode="json")


def _apply_macro_change(
    current: MacroStateComponent, event: MacroEvolutionRecordedEvent,
) -> dict[str, object]:
    """Apply one event to the authoritative macro values."""
    clocks = list(current.clocks)
    scars = list(current.world_scars)
    pulses = [pulse for pulse in current.active_pulses if pulse.expires_tick > event.recorded_tick]
    rumors = list(current.local_rumors)
    org_stances = list(current.org_stances)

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

    if event.add_pulse is not None:
        pulses = [p for p in pulses if p.pulse_id != event.add_pulse.pulse_id]
        if event.add_pulse.expires_tick > event.recorded_tick:
            pulses.append(event.add_pulse)
        if len(pulses) > MAX_PULSES_PER_REGION:
            pulses = pulses[-MAX_PULSES_PER_REGION:]

    if event.add_rumor is not None:
        rumors = [r for r in rumors if r.rumor_id != event.add_rumor.rumor_id]
        rumors.append(event.add_rumor)
        if len(rumors) > MAX_RUMORS_PER_REGION:
            rumors = rumors[-MAX_RUMORS_PER_REGION:]

    if event.add_org_stance is not None:
        org_stances = [s for s in org_stances if s.stance_id != event.add_org_stance.stance_id]
        org_stances.append(event.add_org_stance)
        if len(org_stances) > MAX_ORG_STANCES_PER_REGION:
            org_stances = org_stances[-MAX_ORG_STANCES_PER_REGION:]

    return {
        "prosperity": max(0, min(100, current.prosperity + event.prosperity_delta)),
        "order": max(0, min(100, current.order + event.order_delta)),
        "tension": max(0, min(100, current.tension + event.tension_delta)),
        "cultural_shift": max(0, min(100, current.cultural_shift + event.cultural_shift_delta)),
        "clocks": tuple(clocks),
        "world_scars": tuple(scars),
        "active_pulses": tuple(pulses),
        "local_rumors": tuple(rumors),
        "org_stances": tuple(org_stances),
    }


def append_local_rumor_to_macro_component(
    raw_component: object | None,
    rumor: RumorNote,
    *,
    is_public: bool = True,
) -> dict[str, object]:
    """Deterministically append a local word-of-mouth rumor into a place's macro_state."""
    current = (
        MacroStateComponent.model_validate(raw_component)
        if raw_component is not None
        else MacroStateComponent()
    )
    rumors = [r for r in current.local_rumors if r.rumor_id != rumor.rumor_id]
    rumors.append(rumor)
    if len(rumors) > MAX_RUMORS_PER_REGION:
        rumors = rumors[-MAX_RUMORS_PER_REGION:]
    surviving_ids = {r.rumor_id for r in rumors}
    public_rumor_ids = set(current.public_rumor_ids)
    if is_public:
        public_rumor_ids.add(rumor.rumor_id)
    else:
        public_rumor_ids.discard(rumor.rumor_id)
    public_rumor_ids.intersection_update(surviving_ids)
    updated = current.model_copy(
        update={
            "local_rumors": tuple(rumors),
            "public_rumor_ids": tuple(sorted(public_rumor_ids, key=str)),
            "revision": current.revision + 1,
            "last_event_id": rumor.source_event_id or current.last_event_id,
        }
    )
    return updated.model_dump(mode="json")


def project_public_macro_state(
    raw_component: object | None,
    *,
    current_tick: int | None = None,
) -> dict[str, Any] | None:
    """Project only explicitly published facts from the authoritative macro state.

    Legacy components without publication metadata fail closed. Active clocks omit
    their consequence summary; it becomes public only if the reducer records a scar.
    """
    if raw_component is None:
        return None
    try:
        component = MacroStateComponent.model_validate(raw_component)
    except (TypeError, ValueError):
        return None
    public_indicators = set(component.public_indicators)
    clocks = [
        {
            "clock_id": str(clock.clock_id),
            "title": clock.title,
            "category": clock.category,
            "progress": clock.progress,
            "segments": clock.segments,
        }
        for clock in component.clocks
        if clock.clock_id in component.public_clock_ids and clock.status == "active"
    ]
    scars = [
        {
            "scar_id": str(scar.scar_id),
            "title": scar.title,
            "summary": scar.summary,
            "applied_tick": str(scar.applied_tick),
        }
        for scar in component.world_scars
        if scar.scar_id in component.public_scar_ids
    ][-5:]
    pulses = [
        {
            "pulse_id": str(pulse.pulse_id),
            "text": pulse.text,
            **({"mood_hint": pulse.mood_hint} if pulse.mood_hint else {}),
            "expires_tick": str(pulse.expires_tick),
        }
        for pulse in component.active_pulses
        if pulse.pulse_id in component.public_pulse_ids
        and (current_tick is None or pulse.expires_tick > current_tick)
    ]
    rumors = [
        {
            "rumor_id": str(rumor.rumor_id),
            "text": rumor.text,
            "updated_tick": str(rumor.updated_tick),
            **({"carried_from_elsewhere": True} if rumor.source_refs else {}),
        }
        for rumor in component.local_rumors
        if rumor.rumor_id in component.public_rumor_ids
    ][-6:]
    org_stances = [
        {
            "stance_id": str(stance.stance_id),
            **({"organization_id": str(stance.organization_id)} if stance.organization_id else {}),
            "org_name": stance.org_name,
            "summary": stance.summary,
            "updated_tick": str(stance.updated_tick),
            **({"related_clock_id": str(stance.related_clock_id)} if stance.related_clock_id in component.public_clock_ids else {}),
        }
        for stance in component.org_stances
        if stance.stance_id in component.public_org_stance_ids and (current_tick is None or stance.updated_tick <= current_tick)
    ][-6:]
    if not public_indicators and not clocks and not scars and not pulses and not rumors and not org_stances:
        return None
    projected: dict[str, Any] = {
        **{
            indicator: getattr(component, indicator)
            for indicator in MACRO_INDICATORS
            if indicator in public_indicators
        },
        "clocks": clocks,
        "world_scars": scars,
    }
    if pulses:
        projected["active_pulses"] = pulses
    if rumors:
        projected["local_rumors"] = rumors
    if org_stances:
        projected["org_stances"] = org_stances
    return projected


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
