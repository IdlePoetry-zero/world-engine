"""Replayable private letters with physical and registered-contact delivery."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .components import KnowledgeRecord, ProvenanceReference, ScheduledEventRecord
from .investigation import entity_visible_to_actor
from .remote_contact import remote_contacts
from .world_constraints import recommended_beat_interval_days

if TYPE_CHECKING:
    from .gameplay_events import KnowledgeAcquiredEvent
    from .models import WorldState


ASYNC_LETTER_CHANGED_EVENT_TYPE = "core.async_letter_changed.v1"
ASYNC_LETTER_STORE_METADATA_KEY = "private_letter_store"
ASYNC_LETTER_STORE_VERSION = "async_letters.v1"
ASYNC_LETTER_FOLLOWUP_EVENT_TYPE = "core.async_letter_followup_opportunity_scheduled.v1"
ASYNC_LETTER_FOLLOWUP_POLICY = "async_letter_followup.v1"
ASYNC_LETTER_FOLLOWUP_HANDLER = "world.living_npc_beat"
ASYNC_LETTER_FOLLOWUP_HANDLER_VERSION = "1.0.0"
ASYNC_LETTER_DELIVERY_NOTICE_SUMMARY = "async_letter_delivery_notice.v1"
LIVING_WORLD_TIER_PROMOTION_POLICY = "living_world_tiers.v1"
AsyncLetterOperation = Literal["send", "read", "pickup"]


class AsyncLetterRecord(BaseModel):
    """A private letter and its committed delivery/read receipts."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    letter_id: UUID
    sender_id: UUID
    sender_name: str = Field(min_length=1, max_length=120)
    recipient_id: UUID
    origin_place_id: UUID
    delivery_method: Literal["local_pickup", "registered_contact"]
    delivery_place_id: UUID | None = None
    delivery_channel: str | None = Field(default=None, min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=320)
    sent_tick: StrictInt
    delivered_tick: StrictInt | None = None
    read_tick: StrictInt | None = None
    reply_to_letter_id: UUID | None = None
    reply_letter_id: UUID | None = None
    source_event_id: UUID | None = None
    revision: StrictInt = Field(default=1, ge=1)
    last_event_id: UUID

    @model_validator(mode="after")
    def delivery_and_receipts_are_coherent(self) -> AsyncLetterRecord:
        if self.sender_id == self.recipient_id:
            raise ValueError("a letter requires distinct sender and recipient")
        if self.delivery_method == "local_pickup":
            if self.delivery_place_id is None or self.delivery_channel is not None:
                raise ValueError("a physical letter requires a pickup place and no remote channel")
        elif (
            self.delivery_place_id is not None
            or not self.delivery_channel
            or self.delivered_tick != self.sent_tick
        ):
            raise ValueError("a registered-contact letter must be delivered immediately through its channel")
        if self.delivered_tick is not None and self.delivered_tick < self.sent_tick:
            raise ValueError("a letter cannot be delivered before it was sent")
        if self.read_tick is not None and (
            self.delivered_tick is None or self.read_tick < self.delivered_tick
        ):
            raise ValueError("a letter can only be read after delivery")
        if self.reply_letter_id == self.letter_id or self.reply_to_letter_id == self.letter_id:
            raise ValueError("a letter cannot reply to itself")
        return self


class AsyncLetterStore(BaseModel):
    """Versioned private-letter storage inside the existing world metadata map."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    version: Literal["async_letters.v1"] = ASYNC_LETTER_STORE_VERSION
    records: list[AsyncLetterRecord] = Field(default_factory=list, max_length=100_000)


def async_letter_followup_event_id(
    command_id: UUID, ruleset_version: str, letter_id: UUID, delivery_event_id: UUID,
) -> UUID:
    return uuid5(
        command_id,
        f"{ruleset_version}:async_letter.followup:{letter_id}:{delivery_event_id}",
    )


def async_letter_followup_schedule_id(letter_id: UUID) -> UUID:
    return uuid5(letter_id, ASYNC_LETTER_FOLLOWUP_POLICY)


class AsyncLetterFollowupOpportunityScheduledEvent(BaseModel):
    """Record a one-time autonomous beat for a delivered letter with no existing beat."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    type: Literal["core.async_letter_followup_opportunity_scheduled.v1"] = ASYNC_LETTER_FOLLOWUP_EVENT_TYPE
    event_id: UUID
    world_id: UUID
    branch_id: UUID
    command_id: UUID
    ruleset_version: str = Field(min_length=1, max_length=100)
    actor_id: UUID
    sender_id: UUID
    letter_id: UUID
    delivery_event_id: UUID
    schedule: ScheduledEventRecord
    visibility: dict[str, object]

    @model_validator(mode="after")
    def opportunity_is_bound_and_private(self) -> AsyncLetterFollowupOpportunityScheduledEvent:
        if self.event_id != async_letter_followup_event_id(
            self.command_id, self.ruleset_version, self.letter_id, self.delivery_event_id,
        ):
            raise ValueError("letter follow-up event ID must be bound to its delivery event")
        if (
            self.schedule.id != async_letter_followup_schedule_id(self.letter_id)
            or self.schedule.handler_id != ASYNC_LETTER_FOLLOWUP_HANDLER
            or self.schedule.handler_version != ASYNC_LETTER_FOLLOWUP_HANDLER_VERSION
            or self.schedule.phase != "decision"
            or self.schedule.status != "queued"
            or self.schedule.repeat_ticks is not None
            or self.schedule.max_runs != 1
            or self.schedule.completed_runs != 0
            or self.schedule.payload.get("actor_id") != str(self.actor_id)
            or self.schedule.payload.get("allow_group_scene") is not False
        ):
            raise ValueError("letter follow-up must use its one-time registered living-NPC schedule")
        if self.sender_id == self.actor_id or self.visibility != async_letter_visibility(self.sender_id, self.actor_id):
            raise ValueError("letter follow-up schedule details must remain pair-private")
        return self


def async_letters_from_metadata(metadata: Mapping[str, object]) -> list[AsyncLetterRecord]:
    raw = metadata.get(ASYNC_LETTER_STORE_METADATA_KEY)
    if raw is None:
        return []
    store = AsyncLetterStore.model_validate(raw)
    return list(store.records)


def metadata_with_async_letters(
    metadata: Mapping[str, object], letters: list[AsyncLetterRecord],
) -> dict[str, object]:
    result = dict(metadata)
    if letters:
        result[ASYNC_LETTER_STORE_METADATA_KEY] = AsyncLetterStore(records=letters).model_dump(mode="json")
    else:
        result.pop(ASYNC_LETTER_STORE_METADATA_KEY, None)
    return result


def async_letter_visibility(sender_id: UUID, recipient_id: UUID) -> dict[str, object]:
    return {"policy": "subject_ids", "subject_ids": sorted((str(sender_id), str(recipient_id)))}


def async_letter_event_id(
    command_id: UUID, ruleset_version: str, operation: AsyncLetterOperation,
    letter_id: UUID, expected_revision: int,
) -> UUID:
    if not isinstance(command_id, UUID) or not isinstance(letter_id, UUID):
        raise ValueError("async letter event IDs require UUID command and letter IDs")
    if not isinstance(ruleset_version, str) or not ruleset_version.strip():
        raise ValueError("async letter event IDs require a ruleset version")
    if operation not in {"send", "read", "pickup"}:
        raise ValueError("async letter operation is unsupported")
    if expected_revision < 0:
        raise ValueError("async letter expected revision must be nonnegative")
    return uuid5(command_id, f"{ruleset_version}:async_letter.{operation}:{letter_id}:{expected_revision}")


class AsyncLetterChangedEvent(BaseModel):
    """One pair-private send, pickup or read transition, optionally linked to a reply."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    type: Literal["core.async_letter_changed.v1"] = ASYNC_LETTER_CHANGED_EVENT_TYPE
    event_id: UUID
    world_id: UUID
    branch_id: UUID
    command_id: UUID
    ruleset_version: str = Field(min_length=1, max_length=100)
    actor_id: UUID
    operation: AsyncLetterOperation
    expected_revision: StrictInt = Field(ge=0, le=2**63 - 1)
    resulting_letter: AsyncLetterRecord
    related_letter: AsyncLetterRecord | None = None
    visibility: dict[str, object]

    @model_validator(mode="after")
    def transition_is_private_and_bound(self) -> AsyncLetterChangedEvent:
        letter = self.resulting_letter
        if self.event_id != async_letter_event_id(
            self.command_id, self.ruleset_version, self.operation, letter.letter_id, self.expected_revision,
        ):
            raise ValueError("async letter event ID must be bound to its command and revision")
        expected_participants = {letter.sender_id, letter.recipient_id}
        if self.related_letter is not None:
            expected_participants.update((self.related_letter.sender_id, self.related_letter.recipient_id))
        expected_visibility = {
            "policy": "subject_ids",
            "subject_ids": sorted(str(value) for value in expected_participants),
        }
        if self.visibility != expected_visibility:
            raise ValueError("async letter details must be visible only to the two participants")
        if self.operation in {"read", "pickup"}:
            if (
                self.expected_revision < 1 or self.actor_id != letter.recipient_id
                or letter.revision != self.expected_revision + 1
                or self.related_letter is not None
            ):
                raise ValueError("a letter receipt must advance its recipient's letter")
            if self.operation == "read" and (letter.read_tick is None or letter.delivered_tick is None):
                raise ValueError("a letter read must advance its recipient's delivered letter")
            if self.operation == "pickup" and (
                letter.delivery_method != "local_pickup" or letter.delivered_tick is None
                or letter.read_tick is not None
            ):
                raise ValueError("a letter pickup must deliver its recipient's unread physical letter")
        else:
            if self.actor_id != letter.sender_id or letter.revision != 1:
                raise ValueError("a sent letter must be a new revision-one record authored by its sender")
            if letter.reply_to_letter_id is None:
                if self.expected_revision != 0 or self.related_letter is not None:
                    raise ValueError("a new letter cannot carry a reply receipt")
            else:
                parent = self.related_letter
                if (
                    parent is None or self.expected_revision < 1
                    or parent.letter_id != letter.reply_to_letter_id
                    or parent.reply_letter_id != letter.letter_id
                    or parent.sender_id != letter.recipient_id
                    or parent.recipient_id != letter.sender_id
                    or parent.read_tick is None
                    or parent.revision != self.expected_revision + 1
                ):
                    raise ValueError("a reply must update the already-read parent letter and name its author")
        return self


def known_letter_recipient_ids(state: WorldState, actor_id: UUID) -> set[UUID]:
    """Return active, non-hidden people the actor can identify from direct knowledge."""
    actor = state.entities.get(actor_id)
    if actor is None:
        return set()
    candidates = {
        entity_id for entity_id, entity in state.entities.items()
        if entity_id != actor_id and entity.status == "active"
        and entity.kind in {"character", "person"}
        and entity_visible_to_actor(state, actor_id, entity_id)
    }
    candidates.update(remote_contacts(state, actor_id))
    for record in state.knowledge:
        if (
            record.subject_id is None
            or record.holder_id != actor_id
            or record.received_tick > state.current_tick
            or record.valid_from_tick is not None and record.valid_from_tick > state.current_tick
            or record.visibility.policy == "author_only"
            or record.visibility.policy == "subject_ids" and actor_id not in record.visibility.subject_ids
        ):
            continue
        subject = state.entities.get(record.subject_id)
        if (
            subject is not None and subject.status == "active"
            and subject.kind in {"character", "person"}
            and subject.components.get("hidden") is not True
        ):
            candidates.add(subject.id)
    candidates.discard(actor_id)
    return {
        target_id for target_id in candidates
        if (person := state.entities.get(target_id)) is not None
        and person.status == "active" and person.kind in {"character", "person"}
        and person.components.get("hidden") is not True
    }


def letter_delivery_settings(metadata: Mapping[str, object]) -> tuple[str, UUID | None]:
    """Read the optional authored delivery mode and pickup point, failing safely to local pickup."""
    raw = metadata.get("async_letter_delivery")
    if not isinstance(raw, Mapping):
        return "local_pickup", None
    mode = raw.get("mode")
    if mode not in {"local_pickup", "registered_contact"}:
        mode = "local_pickup"
    place_id: UUID | None = None
    raw_place = raw.get("pickup_place_id")
    if isinstance(raw_place, str):
        try:
            place_id = UUID(raw_place)
        except ValueError:
            place_id = None
    return str(mode), place_id


def create_async_letter(
    state: WorldState,
    *,
    letter_id: UUID,
    event_id: UUID,
    sender_id: UUID,
    recipient_id: UUID,
    origin_place_id: UUID,
    text: str,
    sent_tick: int,
    reply_to_letter_id: UUID | None = None,
    source_event_id: UUID | None = None,
) -> AsyncLetterRecord:
    """Resolve world settings into an actual remote or at-place delivery plan."""
    channel = state.metadata.get("remote_contact_channel")
    mode, authored_pickup_place = letter_delivery_settings(state.metadata)
    if mode == "registered_contact" and recipient_id in remote_contacts(state, sender_id) and isinstance(channel, str):
        return AsyncLetterRecord(
            letter_id=letter_id,
            sender_id=sender_id,
            sender_name=(state.entities[sender_id].name or str(sender_id))[:120],
            recipient_id=recipient_id,
            origin_place_id=origin_place_id,
            delivery_method="registered_contact",
            delivery_channel=channel,
            text=text,
            sent_tick=sent_tick,
            delivered_tick=sent_tick,
            reply_to_letter_id=reply_to_letter_id,
            source_event_id=source_event_id,
            last_event_id=event_id,
        )
    pickup_place = authored_pickup_place or origin_place_id
    place = state.entities.get(pickup_place)
    if place is None or place.kind not in {"place", "location"} or place.status != "active":
        pickup_place = origin_place_id
    recipient = state.entities[recipient_id]
    already_present = recipient.status == "active" and recipient.location_id == pickup_place
    return AsyncLetterRecord(
        letter_id=letter_id,
        sender_id=sender_id,
        sender_name=(state.entities[sender_id].name or str(sender_id))[:120],
        recipient_id=recipient_id,
        origin_place_id=origin_place_id,
        delivery_method="local_pickup",
        delivery_place_id=pickup_place,
        text=text,
        sent_tick=sent_tick,
        delivered_tick=sent_tick if already_present else None,
        reply_to_letter_id=reply_to_letter_id,
        source_event_id=source_event_id,
        last_event_id=event_id,
    )


def deliver_letters_for_actor(
    letters: list[AsyncLetterRecord], *, actor_id: UUID, place_id: UUID, tick: int, event_id: UUID,
) -> list[AsyncLetterRecord]:
    """Commit physical delivery only when the addressed character reaches the pickup place."""
    result = []
    for letter in letters:
        if (
            letter.recipient_id == actor_id
            and letter.delivery_method == "local_pickup"
            and letter.delivery_place_id == place_id
            and letter.delivered_tick is None
            and tick >= letter.sent_tick
        ):
            result.append(letter.model_copy(update={
                "delivered_tick": tick,
                "revision": letter.revision + 1,
                "last_event_id": event_id,
            }))
        else:
            result.append(letter)
    return result


def async_letter_followup_due_tick(state: WorldState, letter: AsyncLetterRecord) -> int | None:
    """Place the one-time follow-up on the recipient's normal tier cadence."""
    recipient = state.entities.get(letter.recipient_id)
    if recipient is None or letter.delivered_tick is None:
        return None
    try:
        interval = state.calendar.day_seconds * recommended_beat_interval_days(recipient)
    except (TypeError, ValueError):
        return None
    base_tick = max(state.current_tick, letter.delivered_tick)
    due_tick = base_tick + interval
    if interval <= 0 or due_tick > 2**63 - 1:
        return None
    return due_tick


def plan_async_letter_followup_opportunity(
    state: WorldState,
    letter: AsyncLetterRecord,
    *,
    world_id: UUID,
    branch_id: UUID,
    command_id: UUID,
    ruleset_version: str,
    delivery_event_id: UUID,
) -> AsyncLetterFollowupOpportunityScheduledEvent | None:
    """Wake an eligible NPC once, only when no living-NPC beat is already queued."""
    living_world = (
        state.metadata.get("living_world_tier_promotion_policy") == LIVING_WORLD_TIER_PROMOTION_POLICY
        or state.metadata.get("social_world_v1") is True
    )
    recipient = state.entities.get(letter.recipient_id)
    sender = state.entities.get(letter.sender_id)
    if (
        not living_world
        or letter.delivered_tick is None or letter.read_tick is not None or letter.reply_letter_id is not None
        or recipient is None or recipient.kind not in {"character", "person"}
        or recipient.status != "active" or recipient.components.get("hidden") is True
        or recipient.id == state.player_id
        or sender is None or sender.status != "active"
    ):
        return None
    if any(
        row.handler_id == ASYNC_LETTER_FOLLOWUP_HANDLER
        and row.status in {"queued", "running"}
        and row.payload.get("actor_id") == str(recipient.id)
        for row in state.scheduled_events
    ):
        return None
    schedule_id = async_letter_followup_schedule_id(letter.letter_id)
    if any(row.id == schedule_id for row in state.scheduled_events):
        return None
    due_tick = async_letter_followup_due_tick(state, letter)
    if due_tick is None or due_tick <= state.current_tick:
        return None
    schedule = ScheduledEventRecord(
        id=schedule_id,
        due_tick=due_tick,
        phase="decision",
        priority=-10,
        handler_id=ASYNC_LETTER_FOLLOWUP_HANDLER,
        handler_version=ASYNC_LETTER_FOLLOWUP_HANDLER_VERSION,
        payload={
            "actor_id": str(recipient.id),
            "allow_group_scene": False,
        },
    )
    return AsyncLetterFollowupOpportunityScheduledEvent(
        event_id=async_letter_followup_event_id(
            command_id, ruleset_version, letter.letter_id, delivery_event_id,
        ),
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version=ruleset_version,
        actor_id=recipient.id,
        sender_id=sender.id,
        letter_id=letter.letter_id,
        delivery_event_id=delivery_event_id,
        schedule=schedule,
        visibility=async_letter_visibility(sender.id, recipient.id),
    )


def plan_async_letter_arrival_opportunities(
    state: WorldState,
    *,
    actor_id: UUID,
    place_id: UUID,
    tick: int,
    delivery_event_id: UUID,
    world_id: UUID,
    branch_id: UUID,
    command_id: UUID,
    ruleset_version: str,
) -> list[KnowledgeAcquiredEvent | AsyncLetterFollowupOpportunityScheduledEvent]:
    """Record a recipient-private arrival notice and plan an optional normal beat."""
    from .gameplay_events import KnowledgeAcquiredEvent

    delivered = deliver_letters_for_actor(
        state.async_letters, actor_id=actor_id, place_id=place_id, tick=tick, event_id=delivery_event_id,
    )
    before = {row.letter_id: row for row in state.async_letters}
    planned: list[KnowledgeAcquiredEvent | AsyncLetterFollowupOpportunityScheduledEvent] = []
    actors_with_opportunity = {
        row.payload.get("actor_id") for row in state.scheduled_events
        if row.handler_id == ASYNC_LETTER_FOLLOWUP_HANDLER and row.status in {"queued", "running"}
    }
    for letter in delivered:
        previous = before.get(letter.letter_id)
        if previous is None or previous.delivered_tick is not None or letter.delivered_tick is None:
            continue
        # Arrival at the physical pickup point is the event that makes an
        # undelivered letter recipient-known. Keep a body-free private receipt
        # keyed to that exact arrival event for later, source-checked reminders.
        place = state.entities.get(place_id)
        place_name = place.name if place is not None and place.name else "这里"
        notice_id = uuid5(
            delivery_event_id,
            f"{ASYNC_LETTER_DELIVERY_NOTICE_SUMMARY}:record:{letter.letter_id}",
        )
        notice_event_id = uuid5(
            delivery_event_id,
            f"{ASYNC_LETTER_DELIVERY_NOTICE_SUMMARY}:event:{letter.letter_id}",
        )
        notice = KnowledgeRecord(
            id=notice_id,
            owner_id=actor_id,
            subject_id=place_id,
            claim=f"我在{place_name}收到一封封好的本地信，尚未阅读正文。",
            summary=ASYNC_LETTER_DELIVERY_NOTICE_SUMMARY,
            source_event_id=delivery_event_id,
            provenance=[ProvenanceReference(
                kind="event",
                reference_id=str(delivery_event_id),
                notes="A sealed local letter was physically delivered at the recipient's current place.",
            )],
            received_tick=tick,
            kind="memory",
            visibility={"policy": "private"},
        )
        planned.append(KnowledgeAcquiredEvent(
            event_id=notice_event_id,
            record=notice,
            visibility={"policy": "private"},
        ))
        if str(letter.recipient_id) in actors_with_opportunity:
            continue
        event = plan_async_letter_followup_opportunity(
            state, letter,
            world_id=world_id, branch_id=branch_id, command_id=command_id,
            ruleset_version=ruleset_version, delivery_event_id=delivery_event_id,
        )
        if event is not None:
            planned.append(event)
            actors_with_opportunity.add(str(letter.recipient_id))
    return planned


def dialogue_correspondence(state: WorldState, speaker_id: UUID, listener_id: UUID) -> list[dict[str, str]]:
    """Recall this pair's outgoing mail and the incoming letters the speaker actually read."""
    entries = []
    for letter in state.async_letters:
        if (letter.sender_id, letter.recipient_id) == (speaker_id, listener_id):
            direction = "sent"
        elif (letter.sender_id, letter.recipient_id) == (listener_id, speaker_id) and letter.read_tick is not None:
            direction = "received_and_read"
        else:
            continue
        entries.append((letter.sent_tick, str(letter.letter_id), {"direction": direction, "text": letter.text}))
    return [entry for _, _, entry in sorted(entries)[-8:]]


def project_async_letters_for_actor(
    state: WorldState | Mapping[str, object], actor_id: UUID | str,
) -> list[dict[str, object]]:
    """Build a participant-only letter view without exposing pending incoming text or read receipts."""
    try:
        actor_uuid = actor_id if isinstance(actor_id, UUID) else UUID(str(actor_id))
    except (TypeError, ValueError, AttributeError):
        # Older projection tests and lightweight public DTOs may use stable
        # symbolic entity keys instead of persisted UUIDs.
        return []
    if isinstance(state, Mapping):
        raw_rows = state.get("async_letters")
        if not isinstance(raw_rows, list):
            metadata = state.get("metadata", {})
            raw_rows = metadata.get(ASYNC_LETTER_STORE_METADATA_KEY) if isinstance(metadata, Mapping) else None
            if isinstance(raw_rows, Mapping):
                raw_rows = raw_rows.get("records", [])
        letters = [AsyncLetterRecord.model_validate(row) for row in raw_rows if isinstance(row, Mapping)] if isinstance(raw_rows, list) else []
        entities = state.get("entities", {})
        actor = entities.get(str(actor_uuid)) if isinstance(entities, Mapping) else None
        raw_location_id = actor.get("location_id") if isinstance(actor, Mapping) else None
        try:
            actor_location_id = UUID(str(raw_location_id)) if raw_location_id is not None else None
        except (TypeError, ValueError):
            actor_location_id = None
        try:
            current_tick = int(state.get("current_tick", 0))
        except (TypeError, ValueError):
            current_tick = 0
    else:
        letters = async_letters_from_metadata(state.metadata)
        entities = state.entities
        actor = entities.get(actor_uuid)
        actor_location_id = actor.location_id if actor is not None else None
        current_tick = state.current_tick
    replies_by_parent: dict[UUID, AsyncLetterRecord] = {}
    for candidate in letters:
        if candidate.reply_to_letter_id is not None:
            replies_by_parent.setdefault(candidate.reply_to_letter_id, candidate)
    result: list[dict[str, object]] = []
    for letter in sorted(letters, key=lambda item: (item.sent_tick, str(item.letter_id))):
        is_sender = letter.sender_id == actor_uuid
        is_delivered_recipient = letter.recipient_id == actor_uuid and letter.delivered_tick is not None
        is_available_for_pickup = bool(
            letter.recipient_id == actor_uuid
            and letter.delivery_method == "local_pickup"
            and letter.delivered_tick is None
            and letter.delivery_place_id == actor_location_id
            and letter.sent_tick <= current_tick
        )
        if not is_sender and not is_delivered_recipient and not is_available_for_pickup:
            continue
        sender = entities.get(str(letter.sender_id)) if isinstance(state, Mapping) else entities.get(letter.sender_id)
        recipient = entities.get(str(letter.recipient_id)) if isinstance(state, Mapping) else entities.get(letter.recipient_id)
        pickup_place = (
            entities.get(str(letter.delivery_place_id)) if isinstance(state, Mapping)
            else entities.get(letter.delivery_place_id)
        ) if letter.delivery_place_id is not None else None
        reply = replies_by_parent.get(letter.letter_id)
        reply_received = bool(
            is_sender and reply is not None and reply.delivered_tick is not None
        )
        view: dict[str, object] = {
            "letter_id": str(letter.letter_id),
            "sender_id": str(letter.sender_id),
            "sender_name": letter.sender_name,
            "recipient_id": str(letter.recipient_id),
            "recipient_name": (
                recipient.get("name") if isinstance(recipient, Mapping) and recipient.get("name")
                else recipient.name if recipient is not None and getattr(recipient, "name", None)
                else str(letter.recipient_id)
            ),
            "sent_tick": str(letter.sent_tick),
            "delivery_method": letter.delivery_method,
            "delivery_status": (
                "delivered" if letter.delivered_tick is not None
                else "available_for_pickup" if is_available_for_pickup
                else "pending_delivery"
            ),
            "delivered_tick": str(letter.delivered_tick) if letter.delivered_tick is not None else None,
            "reply_to_letter_id": str(letter.reply_to_letter_id) if letter.reply_to_letter_id is not None else None,
            "can_read": bool(is_delivered_recipient and letter.read_tick is None),
            "can_reply": bool(is_delivered_recipient and letter.reply_letter_id is None),
            "can_pickup": is_available_for_pickup,
        }
        # The sending participant always knows their own text. The addressed
        # participant can only see the text after physical/registered delivery;
        # NPC prompt construction redacts it until an explicit read receipt.
        if is_sender or is_delivered_recipient:
            view["text"] = letter.text
        if is_delivered_recipient:
            view["read_tick"] = str(letter.read_tick) if letter.read_tick is not None else None
            view["has_replied"] = letter.reply_letter_id is not None
        elif is_sender:
            # A sender gets no read receipt. They learn of a reply only after
            # that separate letter reaches them under the configured channel.
            view["reply_received"] = reply_received
            if letter.delivery_method == "local_pickup" and pickup_place is not None:
                view["pickup_place_id"] = str(letter.delivery_place_id)
                view["pickup_place_name"] = (
                    pickup_place.get("name") if isinstance(pickup_place, Mapping) and pickup_place.get("name")
                    else getattr(pickup_place, "name", None) or str(letter.delivery_place_id)
                )
            if reply_received and reply is not None:
                view["reply_text"] = reply.text
                view["reply_delivered_tick"] = str(reply.delivered_tick)
        elif is_available_for_pickup and pickup_place is not None:
            view["pickup_place_name"] = (
                pickup_place.get("name") if isinstance(pickup_place, Mapping)
                else getattr(pickup_place, "name", None)
            )
        result.append(view)
    return result
