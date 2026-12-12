"""Small investigation leads derived only from the current player's scoped view."""

from collections.abc import Mapping


def _present(entities, person_id, place):
    row = entities.get(person_id)
    return (isinstance(row, Mapping) and row.get("kind") in {"person", "character"}
            and row.get("status") == "active" and row.get("location_id") == place and row.get("name"))


def _tick(value):
    return int(value) if str(value).isdecimal() else 0


def _pair_receipts(view, actor_id):
    # These are the player's own receipts. Do not expose private terms, text,
    # unaccepted transfers or an inference about attendance from acceptance.
    for row in view.get("own_promises", ()):
        status = {"active": "仍有待处理的约定", "fulfilled": "约定已经履行", "released": "约定已经解除",
                  "breached": "约定未能履行"}.get(row.get("status"))
        if row.get("late_returned") and row.get("status") == "breached":
            status = "约定逾期后已有归还记录"
        if status:
            yield (row.get("promise_id"), row.get("counterparty_id"), status,
                   row.get("resolved_tick") if row.get("resolved_tick") is not None else row.get("created_tick"))
    for key, ident, first, second, times, statuses in (
        ("own_relationship_invitations", "invitation_id", "proposer_id", "invitee_id",
         ("updated_tick", "proposed_tick"), {
             "accepted": "邀约已获同意，是否赴约还要另查", "pending": "邀约还没答复",
             "declined": "邀约已被谢绝", "withdrawn": "邀约已撤回", "ended": "这次邀约已结束",
         }),
        ("own_private_gifts", "gift_id", "giver_id", "recipient_id", ("resolved_tick", "offered_tick"), {
            "accepted": "赠与已有接收记录", "pending": "赠与还在等待处理",
            "declined": "赠与已被谢绝", "withdrawn": "赠与已撤回",
        }),
    ):
        for row in view.get(key, ()):
            pair = {row.get(first), row.get(second)}
            status = statuses.get(row.get("status"))
            if not status or actor_id not in pair or len(pair) != 2:
                continue
            if row.get("expired") and row.get("status") == "pending":
                status = "赠与已过期，未见接收记录"
            if key == "own_relationship_invitations" and row.get("status") == "accepted":
                arrived = {r["actor_id"] for r in row.get("meeting_attendance", ()) if r.get("actor_id") in pair}
                if arrived:
                    status = "双方都有签到记录" if len(arrived) == 2 else "目前只查到一方签到"
            when = next((row.get(k) for k in times if row.get(k) is not None), None)
            yield row.get(ident), (pair - {actor_id}).pop(), status, when


def participant_leads(view, actor_id, place, tick):
    entities = view.get("entities", {})
    rows = []
    for ident, who, status, when in _pair_receipts(view, actor_id):
        name = _present(entities, who, place)
        if not ident or not name or who == actor_id or not str(when).isdecimal() or _tick(when) > tick:
            continue
        rows.append({
            "id": ident, "kind": "discovered_topic", "title": f"你与{name}的往来",
            "summary": status, "updated_tick": str(when), "evidence_ids": [ident],
            "people": [{"id": who, "name": name, "role": "contact"}],
            "followup": {"mode": "roleplay", "text": f"{name}，我们之间的事，{status}。之后你怎么考虑的？还影响到谁了吗？"},
        })
    return sorted(rows, key=lambda r: (-_tick(r["updated_tick"]), r["id"]))[:4]


def observation_leads(view, actor_id, place, tick):
    """Link a finding to both records by ID. Never join by title, location or time."""
    entities = view.get("entities", {})
    known = {item["id"]: item for item in view.get("knowledge", ())
             if isinstance(item, Mapping) and item.get("id") and _tick(item.get("received_tick")) <= tick}
    leads = []
    for item in known.values():
        inv = item.get("investigation")
        if not isinstance(inv, Mapping) or not inv.get("finding"):
            continue
        claim, observation = known.get(inv.get("claim_id")), known.get(inv.get("observation_id"))
        if not claim or not observation or observation.get("kind") != "observation":
            continue
        if _tick(inv.get("effective_tick")) > tick:
            continue
        target_id = (observation.get("investigation") or {}).get("subject_id")
        person = _present(entities, target_id, place)
        if target_id != place and (not person or target_id == actor_id):
            continue
        # Use the observation's actual text. Never promote a rumour, a proposal
        # or the current presence of the subject into proof of causality.
        statement = str(observation.get("claim") or "").strip()[:150]
        if not statement:
            continue
        title = str(person or entities.get(place, {}).get("name") or "这里")
        question = (f"{title}，关于「{statement}」，你亲历了哪些？后来有什么影响？" if person
                    else f"关于「{statement}」，和之前听到的说法相比，眼下能核实什么？")
        leads.append({
            "id": item["id"], "kind": "discovered_topic", "title": f"{title} · 有新见闻可核对",
            "summary": statement, "updated_tick": str(_tick(item.get("received_tick"))),
            "evidence_ids": [claim["id"], observation["id"], item["id"]],
            "people": [{"id": target_id, "name": person, "role": "contact"}] if person else [],
            "followup": {"mode": "roleplay" if person else "ask_gm", "text": question},
        })
    return sorted(leads, key=lambda r: (-_tick(r["updated_tick"]), r["id"]))[:4]
