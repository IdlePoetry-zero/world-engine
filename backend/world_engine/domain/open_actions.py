"""Thin deterministic physics & bounded-effect algebra for LLM-adjudicated open actions.

Design boundary ("Thin Physics x Free LLM Brain"):
- The LLM freely decides *what* a player or key NPC wants to do (repair an appliance,
  cook a meal, host a book club or party, persuade a guard, improvise a craft) using
  authorized background, persona, attributes, local entities, and real inventory.
- This module enforces hard conservation laws, strict co-location/visibility, bounded
  numerical deltas, deterministic command-scoped dice rolls, and replayable domain events.
"""

from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from .components import (
    AsyncNoteRecord,
    AttributesComponent,
    ExactDecimal,
    NpcInnerStateComponent,
    OpenStateTagsComponent,
    PendingEchoRecord,
    ResourceName,
    ScheduledEventRecord,
    SkillsComponent,
)
from .json_types import JsonObject
from .relationship_policy import RelationshipOutcome

if TYPE_CHECKING:
    from .models import WorldEntity, WorldState


OPEN_ACTION_POLICY = "open.action.v3"
OPEN_ACTION_POLICIES = frozenset({"open.action.v1", "open.action.v2", OPEN_ACTION_POLICY})
OPEN_ACTION_EVENT_TYPE = "core.open_action_resolved.v1"
OPEN_ACTION_ROLL_LABEL = "open.action"
LIVING_NPC_BEAT_HANDLER = "world.living_npc_beat"
LIVING_NPC_BEAT_VERSION = "1.0.0"

MIN_OPEN_ACTION_DURATION = 60
MAX_OPEN_ACTION_DURATION = 28_800  # 8 world hours
MIN_OPEN_ACTION_NEED_DELTA = -30
MAX_OPEN_ACTION_NEED_DELTA = 40
MIN_OPEN_ACTION_RELATION_DELTA = -15
MAX_OPEN_ACTION_RELATION_DELTA = 15
MAX_OPEN_ACTION_SKILL_XP = 30
MAX_OPEN_ACTION_TAGS_PER_ENTITY = 32

OpenActionCategory = Literal[
    "daily_life",
    "craft_repair",
    "social_gathering",
    "persuasion",
    "exploration",
    "improvisation",
]
OpenActionDifficulty = Literal["trivial", "standard", "hard", "extreme"]
OpenActionOutcome = Literal["succeeded", "partial", "failed"]
OpenActionNeedKey = Literal["food", "water", "rest", "shelter", "safety", "social", "belonging"]
OpenActionRelationDimension = Literal[
    "familiarity", "affinity", "trust", "respect", "fear", "resentment", "gratitude",
]
_RELATION_DIMENSION_ALIASES: dict[str, OpenActionRelationDimension] = {
    "affection": "affinity",
    "hostility": "resentment",
}
RelationLabelToken = Literal[
    "stranger",
    "acquaintance",
    "colleague",
    "neighbor",
    "friend",
    "close_friend",
    "romantic_interest",
    "partner",
    "family",
    "rival",
    "disliked",
    "enemy",
]
RELATION_LABEL_DISPLAY: dict[RelationLabelToken, str] = {
    "stranger": "陌生人",
    "acquaintance": "熟人",
    "colleague": "同事",
    "neighbor": "邻里",
    "friend": "好友",
    "close_friend": "挚友",
    "romantic_interest": "暧昧对象",
    "partner": "爱人",
    "family": "视为家人",
    "rival": "竞争对手",
    "disliked": "看不顺眼",
    "enemy": "仇敌",
}
StateTagToken = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_.:-]+$")]

DIFFICULTY_BASE_CHANCE: dict[OpenActionDifficulty, int] = {
    "trivial": 90,
    "standard": 70,
    "hard": 45,
    "extreme": 20,
}


class _OpenActionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ResourceCostPrimitive(_OpenActionModel):
    """Strictly conserved resource deduction from the actor's real inventory."""

    resource_id: ResourceName
    quantity: ExactDecimal = Field(gt=Decimal("0"), le=Decimal("1000"))


class StateTagChangePrimitive(_OpenActionModel):
    """Bounded mutation of open narrative state tags on a co-located visible entity."""

    target_id: UUID
    add_tags: tuple[StateTagToken, ...] = Field(default=(), max_length=6)
    remove_tags: tuple[StateTagToken, ...] = Field(default=(), max_length=6)

    @model_validator(mode="after")
    def non_empty_and_disjoint(self) -> StateTagChangePrimitive:
        if not self.add_tags and not self.remove_tags:
            raise ValueError("a state tag change must add or remove at least one tag")
        if set(self.add_tags) & set(self.remove_tags):
            raise ValueError("add_tags and remove_tags must be disjoint")
        return self


class NeedShiftPrimitive(_OpenActionModel):
    """Bounded shift on one physiological or psychological need of the actor."""

    need_key: OpenActionNeedKey
    delta: StrictInt = Field(ge=MIN_OPEN_ACTION_NEED_DELTA, le=MAX_OPEN_ACTION_NEED_DELTA)

    @field_validator("delta")
    @classmethod
    def non_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("need shift delta must be non-zero")
        return value


class RelationShiftPrimitive(_OpenActionModel):
    """Bounded shift on one directed relation dimension involving a co-located participant."""

    target_id: UUID
    dimension: OpenActionRelationDimension
    delta: StrictInt = Field(ge=MIN_OPEN_ACTION_RELATION_DELTA, le=MAX_OPEN_ACTION_RELATION_DELTA)

    @field_validator("dimension", mode="before")
    @classmethod
    def normalize_dimension_alias(cls, value: object) -> object:
        if isinstance(value, str):
            return _RELATION_DIMENSION_ALIASES.get(value.strip(), value)
        return value

    @field_validator("delta")
    @classmethod
    def non_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("relation shift delta must be non-zero")
        return value


class RelationLabelShiftPrimitive(_OpenActionModel):
    """Transition a co-located character's social relationship label (e.g., friend, disliked, enemy, partner)."""

    target_id: UUID
    new_label: RelationLabelToken
    reason: str = Field(min_length=1, max_length=160)


class SkillXpPrimitive(_OpenActionModel):
    """Bounded skill experience gain for practicing a registered skill."""

    skill_id: ResourceName
    xp: StrictInt = Field(ge=1, le=MAX_OPEN_ACTION_SKILL_XP)


class PendingEchoSeed(_OpenActionModel):
    """Lightweight async narrative hook planted by an action to resurface days or years later."""

    target_id: UUID | None = None
    delay_days: StrictInt = Field(default=3, ge=1, le=36_500)
    window_days: StrictInt = Field(default=14, ge=1, le=36_500)
    seed_note: str = Field(min_length=1, max_length=240)


class NarrativeArtifactCreationPrimitive(_OpenActionModel):
    """Create one unique physical narrative artifact (e.g., film negative, letter, hand-drawn map)."""

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=320)
    holder_id: UUID | None = None


class ArtifactTransferPrimitive(_OpenActionModel):
    """Conservatively transfer one unique co-located item entity to a new holder or place."""

    artifact_id: UUID
    new_holder_id: UUID


class AsyncNotePrimitive(_OpenActionModel):
    """Write a private asynchronous letter addressed to a known active character."""

    recipient_id: UUID
    text: str = Field(min_length=1, max_length=320)


class AsyncLetterActionPrimitive(_OpenActionModel):
    """Read a delivered letter or reply to one through the world's delivery rules."""

    operation: Literal["read", "reply"]
    letter_id: UUID
    reply_text: str | None = Field(default=None, min_length=1, max_length=320)

    @model_validator(mode="after")
    def reply_text_matches_operation(self) -> AsyncLetterActionPrimitive:
        if (self.operation == "reply") != (self.reply_text is not None):
            raise ValueError("a letter reply requires a private reply text, while a read does not")
        return self


class OpenOutcomePrimitives(_OpenActionModel):
    """Bounded world effects applied when an open action resolves to one outcome branch."""

    tag_changes: tuple[StateTagChangePrimitive, ...] = Field(default=(), max_length=8)
    need_shifts: tuple[NeedShiftPrimitive, ...] = Field(default=(), max_length=4)
    relation_shifts: tuple[RelationShiftPrimitive, ...] = Field(default=(), max_length=6)
    relation_labels: tuple[RelationLabelShiftPrimitive, ...] = Field(default=(), max_length=4)
    skill_xp: tuple[SkillXpPrimitive, ...] = Field(default=(), max_length=3)
    witness_memory: str | None = Field(default=None, min_length=1, max_length=320)
    resulting_mood: str | None = Field(default=None, min_length=1, max_length=64)
    resulting_whim: str | None = Field(default=None, max_length=240)
    inscribe_chapter_memory: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    inscribe_core_memory: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    evolved_life_pursuit: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    reputation_tag: str | None = Field(
        default=None, min_length=1, max_length=80, exclude_if=lambda value: value is None,
    )
    rumor_seed: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    echo_seed: PendingEchoSeed | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    settled_echo_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    echo_settlement: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    create_artifact: NarrativeArtifactCreationPrimitive | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    transfer_artifact: ArtifactTransferPrimitive | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    leave_note: AsyncNotePrimitive | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    letter_action: AsyncLetterActionPrimitive | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def echo_settlement_is_coherent(self) -> OpenOutcomePrimitives:
        if (self.settled_echo_id is None) != (self.echo_settlement is None):
            raise ValueError("an echo settlement requires both its echo ID and a short resolution")
        if self.leave_note is not None and self.letter_action is not None:
            raise ValueError("one open-action outcome can perform only one async letter operation")
        return self


class OpenRelationshipSettlement(_OpenActionModel):
    target_id: UUID
    dimension: OpenActionRelationDimension
    proposed_delta: StrictInt = Field(ge=MIN_OPEN_ACTION_RELATION_DELTA, le=MAX_OPEN_ACTION_RELATION_DELTA)
    routine_occurrence: StrictInt | None = Field(default=None, ge=1, le=30)
    before: ExactDecimal
    after: ExactDecimal
    reason: RelationshipOutcome


class OpenActionResolvedEvent(_OpenActionModel):
    """Auditable, replayable resolution of one LLM-adjudicated open action."""

    type: Literal["core.open_action_resolved.v1"] = OPEN_ACTION_EVENT_TYPE
    event_id: UUID = Field(default_factory=uuid4)
    world_id: UUID
    branch_id: UUID
    command_id: UUID
    ruleset_version: str = Field(min_length=1, max_length=100)
    policy_version: Literal["open.action.v1", "open.action.v2", "open.action.v3"] = OPEN_ACTION_POLICY
    actor_id: UUID
    location_id: UUID
    participant_ids: tuple[UUID, ...] = Field(default=(), max_length=8)
    category: OpenActionCategory
    action_summary: str = Field(min_length=1, max_length=240)
    difficulty: OpenActionDifficulty
    skill_id: ResourceName | None = None
    attribute_id: ResourceName | None = None
    started_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)
    resolved_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)
    logical_duration_seconds: StrictInt | None = Field(
        default=None,
        ge=MIN_OPEN_ACTION_DURATION,
        le=MAX_OPEN_ACTION_DURATION,
        exclude_if=lambda value: value is None,
    )
    chance_percent: StrictInt = Field(ge=5, le=95)
    roll: StrictInt = Field(ge=1, le=100)
    roll_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    outcome: OpenActionOutcome
    applied_tag_changes: tuple[StateTagChangePrimitive, ...] = Field(default=(), max_length=8)
    track_tag_witnesses: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)
    applied_need_shifts: tuple[NeedShiftPrimitive, ...] = Field(default=(), max_length=4)
    relationship_settlements: tuple["OpenRelationshipSettlement", ...] = Field(default=(), max_length=6, exclude_if=lambda value: not value)
    applied_relation_shifts: tuple[RelationShiftPrimitive, ...] = Field(default=(), max_length=6)
    applied_relation_labels: tuple[RelationLabelShiftPrimitive, ...] = Field(default=(), max_length=4)
    applied_skill_xp: tuple[SkillXpPrimitive, ...] = Field(default=(), max_length=3)
    resulting_mood: str | None = Field(default=None, min_length=1, max_length=64)
    resulting_whim: str | None = Field(default=None, max_length=240)
    inscribe_chapter_memory: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    inscribe_core_memory: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    evolved_life_pursuit: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    reputation_tag: str | None = Field(
        default=None, min_length=1, max_length=80, exclude_if=lambda value: value is None,
    )
    rumor_seed: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    echo_seed: PendingEchoSeed | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    settled_echo_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    echo_settlement: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    create_artifact: NarrativeArtifactCreationPrimitive | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    transfer_artifact: ArtifactTransferPrimitive | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    artifact_tracking_version: Literal["held_item_location.v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    leave_note: AsyncNotePrimitive | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    visibility: JsonObject = Field(default_factory=lambda: {"policy": "author_only"})

    @model_validator(mode="after")
    def open_action_is_coherent(self) -> OpenActionResolvedEvent:
        if self.policy_version == "open.action.v3" and self.leave_note is not None:
            raise ValueError("new private letters must use a pair-private async-letter event")
        if self.logical_duration_seconds is not None:
            if self.resolved_tick != self.started_tick:
                raise ValueError("logical-duration open actions must use one world-time boundary")
            duration = self.logical_duration_seconds
        else:
            duration = self.resolved_tick - self.started_tick
        if duration < MIN_OPEN_ACTION_DURATION or duration > MAX_OPEN_ACTION_DURATION:
            raise ValueError("open action duration must fall within bounded limits")
        if self.actor_id in self.participant_ids or len(self.participant_ids) != len(set(self.participant_ids)):
            raise ValueError("participant_ids must be distinct from the actor and from each other")
        expected_digest = open_action_roll_digest(
            world_id=self.world_id,
            branch_id=self.branch_id,
            command_id=self.command_id,
            ruleset_version=self.ruleset_version,
        )
        if self.roll_digest != expected_digest:
            raise ValueError("open action roll_digest does not match its command seed")
        expected_roll = int(expected_digest, 16) % 100 + 1
        if self.roll != expected_roll:
            raise ValueError("open action roll does not match its command digest")
        if self.outcome != open_action_outcome(self.roll, self.chance_percent):
            raise ValueError("open action outcome does not match roll and chance_percent")
        if (self.settled_echo_id is None) != (self.echo_settlement is None):
            raise ValueError("an echo settlement requires both its echo ID and a short resolution")
        if self.artifact_tracking_version is not None and not (
            self.create_artifact is not None or self.transfer_artifact is not None
        ):
            raise ValueError("artifact tracking requires an artifact creation or transfer")
        if self.policy_version in {"open.action.v2", "open.action.v3"} and self.rumor_seed is not None and (
            not self.participant_ids or self.rumor_seed != self.action_summary
        ):
            raise ValueError("a new public rumor must quote a witnessed action summary")
        return self


def open_action_roll_digest(
    *, world_id: UUID, branch_id: UUID, command_id: UUID, ruleset_version: str,
) -> str:
    """Stable command-scoped roll digest matching RuleEngine._roll."""
    material = ":".join(
        (str(world_id), str(branch_id), str(command_id), ruleset_version, OPEN_ACTION_ROLL_LABEL)
    ).encode("utf-8")
    return sha256(material).hexdigest()


def open_action_chance(
    actor: WorldEntity,
    *,
    difficulty: OpenActionDifficulty,
    skill_id: str | None = None,
    attribute_id: str | None = None,
) -> int:
    """Deterministic success percentage from difficulty tier + optional actor skill/attribute."""
    chance = DIFFICULTY_BASE_CHANCE[difficulty]
    if skill_id is not None:
        raw_skills = actor.components.get("skills")
        if raw_skills is not None:
            try:
                skills = SkillsComponent.model_validate(raw_skills)
                entry = skills.skills.get(skill_id)
                if entry is not None:
                    chance += int(max(Decimal("0"), min(Decimal("100"), entry.level)) // Decimal("4"))
            except Exception:
                pass
    if attribute_id is not None:
        raw_attrs = actor.components.get("attributes")
        if raw_attrs is not None:
            try:
                attrs = AttributesComponent.model_validate(raw_attrs)
                val = attrs.values.get(attribute_id, 0)
                if not isinstance(val, bool):
                    num = Decimal(str(val))
                    if num.is_finite():
                        chance += max(-15, min(15, int(num) // 2))
            except Exception:
                pass
    return max(5, min(95, chance))


def open_action_outcome(roll_value: int, chance_percent: int) -> OpenActionOutcome:
    """Map a 1..100 roll against chance_percent into succeeded / partial / failed."""
    if roll_value <= chance_percent:
        return "succeeded"
    if roll_value <= min(95, chance_percent + 15):
        return "partial"
    return "failed"


def apply_tag_change_to_component(
    raw_component: object | None, change: StateTagChangePrimitive, event_id: UUID,
    *, witnesses: tuple[UUID, ...] = (),
) -> dict[str, object]:
    """Deterministically apply add/remove open_state_tags with revision bump."""
    if raw_component is not None:
        existing = OpenStateTagsComponent.model_validate(raw_component)
        current_tags = list(existing.tags)
        next_revision = existing.revision + 1
    else:
        current_tags = []
        next_revision = 1
    remove_set = set(change.remove_tags)
    updated_tags = [tag for tag in current_tags if tag not in remove_set]
    for tag in change.add_tags:
        if tag not in updated_tags:
            updated_tags.append(tag)
    if len(updated_tags) > MAX_OPEN_ACTION_TAGS_PER_ENTITY:
        updated_tags = updated_tags[-MAX_OPEN_ACTION_TAGS_PER_ENTITY:]
    prior = existing.witnesses if raw_component is not None else {}
    public = []
    if raw_component is not None and (witnesses or existing.public_tags):
        base = existing.tags if existing.last_event_id is None and not existing.witnesses and not existing.public_tags else existing.public_tags
        public = [tag for tag in base if tag in updated_tags and tag not in remove_set]
    observers = {tag: ids for tag, ids in prior.items() if tag in updated_tags and tag not in remove_set}
    for tag in change.add_tags:
        if witnesses and tag in updated_tags:
            observers[tag] = list(dict.fromkeys([*observers.get(tag, ()), *witnesses]))
    return OpenStateTagsComponent(
        witnesses=observers,
        public_tags=public,
        tags=updated_tags,
        revision=next_revision,
        last_event_id=event_id,
    ).model_dump(mode="json")


def apply_inner_state_update(
    raw_component: object | None,
    *,
    action_tag: str,
    resulting_mood: str | None,
    resulting_whim: str | None,
    event_id: UUID,
    inscribe_chapter_memory: str | None = None,
    inscribe_core_memory: str | None = None,
    evolved_life_pursuit: str | None = None,
    reputation_tag: str | None = None,
    add_echo: PendingEchoRecord | None = None,
    remove_echo_id: UUID | None = None,
    current_tick: int | None = None,
) -> dict[str, object]:
    """Update a character's lightweight inner state (mood, whim, chapter/core memories, echoes)."""
    if raw_component is not None:
        existing = NpcInnerStateComponent.model_validate(raw_component)
        recent = list(existing.recent_action_tags)
        chapter_memories = list(existing.chapter_memories)
        core_memories = list(existing.core_memories)
        reputation = list(existing.public_reputation)
        echoes = list(existing.pending_echoes)
        inbox_notes = list(existing.inbox_notes)
        simulation_tier = existing.simulation_tier
        home_location_id = existing.home_location_id
        next_revision = existing.revision + 1
        mood = resulting_mood or existing.mood
        whim = resulting_whim if resulting_whim is not None else existing.active_whim
        pursuit = evolved_life_pursuit if evolved_life_pursuit is not None else existing.life_pursuit
    else:
        recent = []
        chapter_memories = []
        core_memories = []
        reputation = []
        echoes = []
        inbox_notes = []
        simulation_tier = "background"
        home_location_id = None
        next_revision = 1
        mood = resulting_mood or "平静"
        whim = resulting_whim or ""
        pursuit = evolved_life_pursuit or ""
    recent.append(action_tag[:80])
    if len(recent) > 6:
        recent = recent[-6:]
    if inscribe_chapter_memory:
        if inscribe_chapter_memory in chapter_memories:
            chapter_memories.remove(inscribe_chapter_memory)
        chapter_memories.append(inscribe_chapter_memory)
        if len(chapter_memories) > 8:
            chapter_memories = chapter_memories[-8:]
    if inscribe_core_memory:
        if inscribe_core_memory in core_memories:
            core_memories.remove(inscribe_core_memory)
        core_memories.append(inscribe_core_memory)
        if len(core_memories) > 6:
            core_memories = core_memories[-6:]
    if reputation_tag:
        if reputation_tag in reputation:
            reputation.remove(reputation_tag)
        reputation.append(reputation_tag)
        if len(reputation) > 3:
            reputation = reputation[-3:]
    if remove_echo_id is not None:
        echoes = [item for item in echoes if item.echo_id != remove_echo_id]
    elif current_tick is not None:
        echoes = [item for item in echoes if item.expires_tick > current_tick]
    if add_echo is not None:
        echoes = [item for item in echoes if item.echo_id != add_echo.echo_id]
        echoes.append(add_echo)
        if len(echoes) > 6:
            echoes = echoes[-6:]
    return NpcInnerStateComponent(
        mood=mood,
        active_whim=whim,
        life_pursuit=pursuit,
        recent_action_tags=recent,
        chapter_memories=chapter_memories,
        core_memories=core_memories,
        public_reputation=reputation,
        pending_echoes=echoes,
        inbox_notes=inbox_notes,
        simulation_tier=simulation_tier,
        home_location_id=home_location_id,
        revision=next_revision,
        last_event_id=event_id,
    ).model_dump(mode="json")


def append_inbox_note_to_inner_state(
    raw_component: object | None,
    note: AsyncNoteRecord,
    *,
    event_id: UUID,
) -> dict[str, object]:
    """Deliver an asynchronous left-behind note into a recipient's bounded inbox."""
    if raw_component is not None:
        existing = NpcInnerStateComponent.model_validate(raw_component)
        notes = [item for item in existing.inbox_notes if item.note_id != note.note_id]
        notes.append(note)
        if len(notes) > 8:
            notes = notes[-8:]
        return existing.model_copy(
            update={
                "inbox_notes": notes,
                "revision": existing.revision + 1,
                "last_event_id": event_id,
            }
        ).model_dump(mode="json")
    return NpcInnerStateComponent(
        inbox_notes=[note],
        revision=1,
        last_event_id=event_id,
    ).model_dump(mode="json")


def append_pending_echo_to_inner_state(
    raw_component: object | None,
    echo: PendingEchoRecord,
    *,
    current_tick: int,
    event_id: UUID,
) -> dict[str, object]:
    """Attach a lightweight async narrative echo onto a character's inner_state."""
    if raw_component is not None:
        existing = NpcInnerStateComponent.model_validate(raw_component)
        echoes = [item for item in existing.pending_echoes if item.expires_tick > current_tick and item.echo_id != echo.echo_id]
        echoes.append(echo)
        if len(echoes) > 6:
            echoes = echoes[-6:]
        return existing.model_copy(
            update={
                "pending_echoes": echoes,
                "revision": existing.revision + 1,
                "last_event_id": event_id,
            }
        ).model_dump(mode="json")
    return NpcInnerStateComponent(
        pending_echoes=[echo],
        revision=1,
        last_event_id=event_id,
    ).model_dump(mode="json")


def build_living_npc_beat_schedule(
    state: WorldState,
    actor_id: UUID,
    *,
    first_tick: int,
    check_every_days: int = 3,
    allow_group_scene: bool = True,
    max_runs: int = 100_000,
) -> ScheduledEventRecord:
    """Create a low-frequency spotlight beat schedule for one key NPC."""
    actor = state.entities.get(actor_id)
    if actor is None or actor.kind not in {"character", "person"}:
        raise ValueError("Living NPC beat requires a registered character entity")
    interval = state.calendar.day_seconds * max(1, check_every_days)
    return ScheduledEventRecord(
        id=uuid5(actor_id, f"{LIVING_NPC_BEAT_HANDLER}:{LIVING_NPC_BEAT_VERSION}"),
        due_tick=first_tick,
        phase="decision",
        priority=-5,
        handler_id=LIVING_NPC_BEAT_HANDLER,
        handler_version=LIVING_NPC_BEAT_VERSION,
        repeat_ticks=interval,
        max_runs=max_runs,
        payload={
            "actor_id": str(actor_id),
            "allow_group_scene": allow_group_scene,
            "check_every_days": max(1, check_every_days),
        },
    )
