"""Project consequences of the *selected* branch, never the proposal or other branches."""
from __future__ import annotations

from uuid import uuid5


def can_recall(record, actor_id, tick):
    if (record.holder_id or record.owner_id) != actor_id:
        return False
    if record.received_tick > tick or (record.valid_from_tick is not None and record.valid_from_tick > tick):
        return False
    policy = record.visibility.policy
    return policy != "author_only" and (policy != "subject_ids" or actor_id in record.visibility.subject_ids)


def verified_motives(state, actor_id, references):
    """A cited memory explains a choice. A belief or a report does not become true."""
    if not references:
        return ()
    wanted = set(references)
    known = {r.id for r in state.knowledge if r.id in wanted and can_recall(r, actor_id, state.current_tick)}
    return tuple(key for key in dict.fromkeys(references) if key in known)


def physical_outcomes(state, event):
    rows, statements = [], []

    def record(verb, name, item_id, holder_id):
        rows.append({"operation": verb, "item_id": str(item_id), "holder_id": str(holder_id)})
        holder = state.entities[holder_id]
        where = (f"留在{holder.name or '此处'}" if holder_id == event.location_id
                 else f"由{holder.name or '在场的人'}保管")
        action = "制成" if verb == "create" else "移交"
        statements.append(f"当时{action}了「{name}」，{where}。")

    if event.create_artifact:
        created = event.create_artifact
        record("create", created.name, uuid5(event.event_id, "open_action.artifact"),
               created.holder_id or event.actor_id)
    if event.transfer_artifact:
        moved = event.transfer_artifact
        record("transfer", state.entities[moved.artifact_id].name or "物件", moved.artifact_id,
               moved.new_holder_id)
    return rows, "".join(statements)
