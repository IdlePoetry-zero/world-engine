"""A world's explicit, two-party address book for near-instant private messages."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from .models import WorldState


def with_family_contact_directory(state: WorldState, *, channel: str) -> WorldState:
    """World-builder declaration that these family pairs exchanged contact details."""
    pairs = sorted({
        tuple(sorted((str(link.parent_id), str(link.child_id))))
        for link in state.kinship_links
        if link.created_tick <= state.current_tick and link.ended_tick is None
    })
    metadata = {**state.metadata, "remote_contact_channel": channel,
                "remote_contact_pairs": [list(pair) for pair in pairs]}
    return state.model_copy(update={"metadata": metadata})


def registered_addresses(metadata: Mapping, actor_id: UUID | str) -> set[UUID]:
    channel = metadata.get("remote_contact_channel")
    pairs = metadata.get("remote_contact_pairs")
    if not isinstance(channel, str) or not channel.strip() or len(channel) > 80 or not isinstance(pairs, list):
        return set()
    me = str(actor_id)
    result = set()
    for pair in pairs:
        if not isinstance(pair, list) or len(pair) != 2 or me not in pair:
            continue
        other = pair[1] if pair[0] == me else pair[0]
        if not isinstance(other, str) or other == me:
            continue
        try:
            other_id = UUID(other)
        except ValueError:
            continue
        result.add(other_id)
    return result


def remote_contacts(state: WorldState, actor_id: UUID) -> set[UUID]:
    return {contact for contact in registered_addresses(state.metadata, actor_id)
            if (person := state.entities.get(contact)) and person.kind in {"person", "character"}}
