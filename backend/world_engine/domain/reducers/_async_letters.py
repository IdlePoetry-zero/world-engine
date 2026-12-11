"""Async letters."""

from __future__ import annotations

from ..async_letters import (
    AsyncLetterChangedEvent,
    AsyncLetterFollowupOpportunityScheduledEvent,
    create_async_letter,
    known_letter_recipient_ids,
    metadata_with_async_letters,
    plan_async_letter_followup_opportunity,
)
from ..errors import InvalidEvent
from ..models import DomainEvent, WorldState
from . import _validated_state

def reduce_async_letters(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, AsyncLetterChangedEvent):
        try:
            event = AsyncLetterChangedEvent.model_validate(event.model_dump(mode="python"))
            actor = state.entities.get(event.actor_id)
            letter = event.resulting_letter
            if (
                actor is None or actor.kind not in {"character", "person"}
                or actor.status != "active"
                or event.operation == "send" and letter.sent_tick != state.current_tick
            ):
                raise InvalidEvent("An async letter transition must use its active actor and current tick.")
            letters = list(state.async_letters)
            existing = next((row for row in letters if row.letter_id == letter.letter_id), None)
            if event.operation == "read":
                if (
                    existing is None or existing.revision != event.expected_revision
                    or existing.recipient_id != actor.id or existing.delivered_tick is None
                    or existing.read_tick is not None
                ):
                    raise InvalidEvent("A read receipt must target the recipient's current delivered letter.")
                expected = existing.model_copy(update={
                    "read_tick": state.current_tick,
                    "revision": existing.revision + 1,
                    "last_event_id": event.event_id,
                })
                if expected != letter or event.related_letter is not None:
                    raise InvalidEvent("A read receipt must make only its exact one-revision change.")
                letters = [expected if row.letter_id == expected.letter_id else row for row in letters]
            elif event.operation == "pickup":
                if (
                    existing is None or existing.revision != event.expected_revision
                    or existing.recipient_id != actor.id or existing.delivery_method != "local_pickup"
                    or existing.delivered_tick is not None or existing.delivery_place_id != actor.location_id
                    or existing.sent_tick > state.current_tick
                ):
                    raise InvalidEvent("A pickup receipt requires the recipient at their pending physical letter.")
                expected = existing.model_copy(update={
                    "delivered_tick": state.current_tick,
                    "revision": existing.revision + 1,
                    "last_event_id": event.event_id,
                })
                if expected != letter or event.related_letter is not None:
                    raise InvalidEvent("A pickup receipt must make only its exact one-revision delivery change.")
                letters = [expected if row.letter_id == expected.letter_id else row for row in letters]
            else:
                if existing is not None or letter.sender_id != actor.id:
                    raise InvalidEvent("A new async letter must have a unique ID and match its active sender.")
                recipient = state.entities.get(letter.recipient_id)
                origin = state.entities.get(letter.origin_place_id)
                if (
                    recipient is None or recipient.kind not in {"character", "person"}
                    or recipient.status != "active" or recipient.components.get("hidden") is True
                    or origin is None or origin.kind not in {"place", "location"}
                    or origin.status != "active" or actor.location_id != origin.id
                ):
                    raise InvalidEvent("An async letter requires an active recipient and a real writing place.")
                if letter.reply_to_letter_id is None:
                    if event.related_letter is not None or event.expected_revision != 0:
                        raise InvalidEvent("A new async letter cannot invent a reply receipt.")
                    if recipient.id not in known_letter_recipient_ids(state, actor.id):
                        raise InvalidEvent("A new async letter can only address a person the sender knows.")
                    expected = create_async_letter(
                        state,
                        letter_id=letter.letter_id,
                        event_id=event.event_id,
                        sender_id=actor.id,
                        recipient_id=recipient.id,
                        origin_place_id=origin.id,
                        text=letter.text,
                        sent_tick=state.current_tick,
                        source_event_id=letter.source_event_id,
                    )
                    if expected != letter:
                        raise InvalidEvent("Async letter delivery does not match the world's configured delivery setting.")
                    letters.append(letter)
                else:
                    parent = next((row for row in letters if row.letter_id == letter.reply_to_letter_id), None)
                    if (
                        parent is None or event.related_letter is None
                        or event.expected_revision != parent.revision
                        or parent.recipient_id != actor.id or parent.sender_id != recipient.id
                        or parent.delivered_tick is None or parent.reply_letter_id is not None
                    ):
                        raise InvalidEvent("A reply must address the sender of an already delivered, unanswered letter.")
                    expected_reply = create_async_letter(
                        state,
                        letter_id=letter.letter_id,
                        event_id=event.event_id,
                        sender_id=actor.id,
                        recipient_id=parent.sender_id,
                        origin_place_id=origin.id,
                        text=letter.text,
                        sent_tick=state.current_tick,
                        reply_to_letter_id=parent.letter_id,
                    )
                    expected_parent = parent.model_copy(update={
                        "read_tick": parent.read_tick if parent.read_tick is not None else state.current_tick,
                        "reply_letter_id": letter.letter_id,
                        "revision": parent.revision + 1,
                        "last_event_id": event.event_id,
                    })
                    if expected_reply != letter or expected_parent != event.related_letter:
                        raise InvalidEvent("A letter reply does not match its parent or the world's delivery setting.")
                    letters = [expected_parent if row.letter_id == parent.letter_id else row for row in letters]
                    letters.append(expected_reply)
            return _validated_state(state, {"metadata": metadata_with_async_letters(state.metadata, letters)})
        except InvalidEvent:
            raise
        except (TypeError, ValueError, KeyError) as exc:
            raise InvalidEvent("Async letter transition could not be recomputed from current state.") from exc
    if isinstance(event, AsyncLetterFollowupOpportunityScheduledEvent):
        try:
            event = AsyncLetterFollowupOpportunityScheduledEvent.model_validate(event.model_dump(mode="python"))
            letter = next((item for item in state.async_letters if item.letter_id == event.letter_id), None)
            if letter is None or letter.last_event_id != event.delivery_event_id:
                raise InvalidEvent("A letter follow-up must name the exact event that delivered its unread letter.")
            expected = plan_async_letter_followup_opportunity(
                state,
                letter,
                world_id=event.world_id,
                branch_id=event.branch_id,
                command_id=event.command_id,
                ruleset_version=event.ruleset_version,
                delivery_event_id=event.delivery_event_id,
            )
            if expected != event or event.schedule.due_tick <= state.current_tick:
                raise InvalidEvent("A letter follow-up must match the eligible recipient and normal beat cadence.")
            if any(row.id == event.schedule.id for row in state.scheduled_events):
                raise InvalidEvent("A letter follow-up schedule ID is already registered.")
            return _validated_state(state, {"scheduled_events": [*state.scheduled_events, event.schedule]})
        except InvalidEvent:
            raise
        except (TypeError, ValueError, KeyError) as exc:
            raise InvalidEvent("A letter follow-up opportunity could not be recomputed from current state.") from exc
    raise InvalidEvent(f"Unexpected event {event.type!r} in async_letters reducer.")
