"""Time-aware conversational history for the deciding participant."""

from collections import defaultdict
from collections.abc import Iterable
from uuid import UUID

from world_engine.domain.components import KnowledgeRecord


def conversation_history(records: Iterable[KnowledgeRecord], actor_id: UUID, tick: int, day_seconds: int) -> list[dict]:
    pairs = defaultdict(list)
    for row in records:
        if (row.kind != "memory" or row.received_tick > tick or row.owner_id is None
                or row.holder_id is None or row.owner_id == row.holder_id
                or row.subject_id != row.owner_id or row.visibility.policy != "subject_ids"):
            continue
        audience = {row.owner_id, row.holder_id}
        if actor_id not in audience or set(row.visibility.subject_ids) != audience:
            continue
        # Speech memories are derived from the originating command. A
        # different kind of memory involving the same pair is not an utterance.
        if " privately said to " not in row.claim:
            continue
        counterpart = row.holder_id if row.owner_id == actor_id else row.owner_id
        pairs[counterpart].append(row)
    summaries = []
    for counterpart, rows in pairs.items():
        rows.sort(key=lambda row: (row.received_tick, str(row.id)))
        latest = rows[-1]
        # The reviewer must be able to distinguish a new conversation with a
        # friend from repeatedly reporting one observation in different words.
        # Include the latest incoming message even after several unanswered sends.
        sent = [row for row in rows if row.owner_id == actor_id]
        incoming = [row for row in rows if row.owner_id != actor_id]
        recent = sorted(sent[-2:] + incoming[-1:], key=lambda row: (row.received_tick, str(row.id)))
        summaries.append({
            "counterpart_id": str(counterpart),
            "first_tick": rows[0].received_tick,
            "last_tick": latest.received_tick,
            "days_since_last_exchange": (tick - latest.received_tick) // day_seconds,
            "utterances": len(rows),
            "recent_exchange": [
                {"speaker": "self" if row.owner_id == actor_id else "counterpart",
                 "memory_id": str(row.id), "at_tick": row.received_tick,
                 "excerpt": row.claim.partition(": 「")[2].removesuffix("」")[:240]}
                for row in recent
            ],
            "outgoing_since_last_reply": sum(
                not incoming or row.received_tick > incoming[-1].received_tick for row in sent
            ),
            "prior_identical_wordings": sum(row.claim == latest.claim for row in rows[:-1]),
            "last_received_or_spoken_memory_id": str(latest.id),
        })
    summaries.sort(key=lambda row: (-row["last_tick"], row["counterpart_id"]))
    return summaries[:8]
