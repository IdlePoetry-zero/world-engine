"""Persist projections of one validated batch in the caller's transaction."""
from uuid import uuid4

from .models import EventRow, LedgerPostingRow, OutboxRow

OUTBOX_STORAGE_KEY = "payload_storage"
OUTBOX_STORAGE_KIND = "world_event_record"


def append_commit_rows(session, *, world_id, branch_id, now, typed_events, event_records,
                       event_postings_by_event, append_event_row):
    """Keep the ledger, outbox and event on the same session. Never commit here."""
    for event, record, event_postings in zip(
        typed_events, event_records, event_postings_by_event, strict=True,
    ):
        append_event_row(session,
            EventRow(
                branch_id=branch_id,
                sequence=record.sequence,
                event_id=record.event_id,
                world_id=world_id,
                tick=record.tick,
                event_type=record.type,
                command_id=record.command_id,
                actor_id=record.actor_id,
                causation_json=[str(item) for item in record.causation_ids],
                correlation_id=record.correlation_id,
                ruleset_version=record.ruleset_version,
                payload_json=record.payload,
                visibility_json=record.visibility,
                state_version_after=record.state_version_after,
                commit_boundary=record.commit_boundary,
                committed_at=now,
            )
        )
        for posting_index, posting in enumerate(event_postings):
            session.add(
                LedgerPostingRow(
                    posting_id=uuid4(),
                    event_id=event.event_id,
                    posting_index=posting_index,
                    account_id=posting.account_id,
                    resource_id=posting.resource_id,
                    delta=format(posting.delta, "f"),
                    created_at=now,
                )
            )
        session.add(
            OutboxRow(
                outbox_id=uuid4(),
                event_id=record.event_id,
                world_id=world_id,
                branch_id=branch_id,
                topic=record.type,
                payload_json={OUTBOX_STORAGE_KEY: {
                    "kind": OUTBOX_STORAGE_KIND,
                    "version": 1,
                    "event_id": str(record.event_id),
                }},
                attempts=0,
                created_at=now,
                published_at=None,
            )
        )
