"""Player-authored context and interrupt rules for durable long actions."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Literal
from uuid import UUID

from pydantic import Field, StrictInt, model_validator

from world_engine.domain.models import ContractModel, WorldState
from world_engine.simulation.contracts import LongActionArrangement, StopCondition


_ARRIVAL_WORDS = ("来找我", "来见我", "来访", "拜访", "上门", "到访", "回来找我", "come see me", "visit me")
_MESSAGE_WORDS = (
    "来信", "来消息", "新信", "新消息", "收到信", "收到新信", "写信", "发信", "消息",
    "联系我", "联络我", "发消息", "寄给我", "写给我", "发给我", "message me", "write to me", "letter",
)
_INBOUND_MESSAGE_RE = re.compile(
    r"(?:收到|收到了|收取|来信|来消息|寄来|发来|写给我|寄给我|发给我|给我发(?:来)?|联系我|联络我)"
    r"[^。！？!?;；]{0,100}(?:信|消息|邮件)|"
    r"\b(?:receive|received|get|got)\b[^.!?;]{0,100}\b(?:letter|message|email)\b|"
    r"\b(?:letter|message|email)\b[^.!?;]{0,100}\b(?:from|to me)\b",
    re.IGNORECASE,
)
_COMBAT_WORDS = ("遇袭", "被袭击", "被攻击", "遭到攻击", "战斗", "开战", "袭击我", "attack", "combat")
_CONDITION_WORDS = ("如果", "要是", "一旦", "当", "等到", "直到", "期间", "when", "if", "until")
_PRONOUN_WORDS = ("她", "他", "对方", "那个人", "那位", "那名", "them", "her", "him")
_PERSON_KINDS = frozenset({"character", "person"})


class PlayerInterruptIntent(ContractModel):
    """A requested pause point, resolved to a currently visible contact."""

    kind: Literal["contact_arrives", "message_received", "combat_started"]
    contact_id: UUID | None = None

    @model_validator(mode="after")
    def shape_matches_kind(self) -> PlayerInterruptIntent:
        if (self.kind == "combat_started") != (self.contact_id is None):
            raise ValueError("combat interrupts have no contact; contact and message interrupts require one")
        return self


class ArrangementInterruptReceipt(ContractModel):
    """Small durable proof that one selected interrupt actually fired."""

    kind: Literal["contact_arrives", "message_received", "combat_started"]
    tick: StrictInt = Field(ge=0, le=2**63 - 1)
    contact_id: UUID | None = None
    contact_name: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def shape_matches_kind(self) -> ArrangementInterruptReceipt:
        if self.kind == "combat_started":
            if self.contact_id is not None or self.contact_name is not None:
                raise ValueError("combat receipts do not include a contact")
        elif self.contact_id is None or self.contact_name is None:
            raise ValueError("contact and message receipts require a bound contact")
        return self


class PlayerArrangementIntent(ContractModel):
    """Optional natural-language intent attached to an existing long action."""

    goal_text: str | None = Field(default=None, min_length=1, max_length=1000)
    routine_text: str | None = Field(default=None, min_length=1, max_length=1000)
    report_topics: tuple[str, ...] = Field(default=(), max_length=12)
    interrupt_when: tuple[PlayerInterruptIntent, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def unique_interrupts(self) -> PlayerArrangementIntent:
        if len(set(self.interrupt_when)) != len(self.interrupt_when):
            raise ValueError("interrupt conditions must be unique")
        if any(not item.strip() or len(item) > 160 for item in self.report_topics):
            raise ValueError("report topics must be nonempty and at most 160 characters")
        return self


class PlayerArrangementUpdateRequest(ContractModel):
    """Versioned changes limited to the player's intent and pause policy."""

    expected_revision: StrictInt = Field(ge=1, le=2**31 - 1)
    expected_state_version: StrictInt = Field(ge=0, le=2**63 - 1)
    goal_text: str | None = Field(default=None, min_length=1, max_length=1000)
    routine_text: str | None = Field(default=None, min_length=1, max_length=1000)
    report_topics: tuple[str, ...] | None = Field(default=None, max_length=12)
    interrupt_when: tuple[PlayerInterruptIntent, ...] | None = None

    @model_validator(mode="after")
    def requires_an_edit(self) -> PlayerArrangementUpdateRequest:
        if not (set(self.model_fields_set) - {"expected_revision", "expected_state_version"}):
            raise ValueError("an arrangement edit must change intent, routine, report topics, or interrupts")
        if self.report_topics is not None and any(not item.strip() or len(item) > 160 for item in self.report_topics):
            raise ValueError("report topics must be nonempty and at most 160 characters")
        if self.interrupt_when is not None and len(set(self.interrupt_when)) != len(self.interrupt_when):
            raise ValueError("interrupt conditions must be unique")
        return self


class ArrangementResolutionError(ValueError):
    """A named interrupt cannot be bound safely to the current player view."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def build_player_arrangement(
    state: WorldState,
    actor_id: UUID,
    intent: PlayerArrangementIntent | Mapping[str, object] | None,
    *,
    request_text: str | None = None,
    visible_entities: Mapping[str, Mapping[str, object]] | None = None,
    present_contact_ids: Sequence[str] = (),
    revision: int = 1,
) -> tuple[LongActionArrangement | None, tuple[StopCondition, ...]]:
    """Bind plain intent text and named interrupts to the exact authorized view.

    Goal/routine/report fields are descriptive and never create world facts or
    authorize transactions. Only typed interrupts affect the simulation.
    """

    if not isinstance(state, WorldState) or actor_id not in state.entities:
        raise ArrangementResolutionError("invalid_actor")
    if intent is None:
        return None, ()
    try:
        checked = PlayerArrangementIntent.model_validate(intent)
    except (TypeError, ValueError) as error:
        raise ArrangementResolutionError("invalid_arrangement") from error
    request_text_full = request_text.strip() if isinstance(request_text, str) else None
    if request_text_full is not None:
        _require_explicit_interrupt_language(request_text_full, checked.interrupt_when)
    text = request_text_full[:4000] if request_text_full is not None else None

    visible = visible_entities or {}
    stops: list[StopCondition] = []
    for item in checked.interrupt_when:
        if item.kind == "combat_started":
            stops.append(StopCondition(
                kind="combat_started", subject_id=actor_id, after_tick=state.current_tick,
            ))
            continue
        contact_id = item.contact_id
        if contact_id is None or contact_id == actor_id:
            raise ArrangementResolutionError("invalid_contact")
        visible_row = visible.get(str(contact_id))
        contact = state.entities.get(contact_id)
        if (not isinstance(visible_row, Mapping) or visible_row.get("kind") not in _PERSON_KINDS
                or contact is None or contact.kind not in _PERSON_KINDS or contact.status != "active"):
            raise ArrangementResolutionError("contact_not_visible")
        name = visible_row.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ArrangementResolutionError("contact_name_unavailable")
        if text is not None and sum(
            1 for other_id, row in visible.items()
            if str(other_id) != str(contact_id) and isinstance(row, Mapping)
            and row.get("kind") in _PERSON_KINDS and isinstance(row.get("name"), str)
            and _normalize(row["name"]) == _normalize(name)
        ):
            raise ArrangementResolutionError("ambiguous_contact")
        _require_contact_text(text, name, item.kind, contact_id, present_contact_ids)
        if item.kind == "contact_arrives":
            stops.append(StopCondition(
                kind="contact_arrives", subject_id=actor_id, contact_id=contact_id,
                contact_name=name, after_tick=state.current_tick,
            ))
        else:
            known_messages = tuple(
                row.letter_id for row in state.async_letters
                if row.recipient_id == actor_id and row.sender_id == contact_id
                and row.delivered_tick is not None and row.delivered_tick == state.current_tick
            )
            if len(known_messages) > 512:
                raise ArrangementResolutionError("message_baseline_too_large")
            stops.append(StopCondition(
                kind="message_received", subject_id=actor_id, contact_id=contact_id,
                contact_name=name, after_tick=state.current_tick,
                known_message_ids=known_messages,
            ))

    if (checked.goal_text is None and checked.routine_text is None and not checked.report_topics
            and not stops and text is None):
        return None, ()
    arrangement = LongActionArrangement(
        intent_text=text,
        goal_text=checked.goal_text,
        routine_text=checked.routine_text,
        report_topics=checked.report_topics,
        revision=revision,
    )
    return arrangement, tuple(stops)


def apply_player_arrangement(
    plan,
    state: WorldState,
    intent: PlayerArrangementIntent | Mapping[str, object] | None,
    *,
    request_text: str | None = None,
    visible_entities: Mapping[str, Mapping[str, object]] | None = None,
    present_contact_ids: Sequence[str] = (),
) -> LongActionPlan:
    """Return the same bounded long action with its player-owned notes and stops."""

    arrangement, stops = build_player_arrangement(
        state, plan.actor_id, intent, request_text=request_text,
        visible_entities=visible_entities, present_contact_ids=present_contact_ids,
    )
    if arrangement is None and not stops:
        return plan
    safety_or_other_stops = tuple(
        condition for condition in plan.stop_conditions
        if condition.kind not in {"contact_arrives", "message_received", "combat_started"}
    )
    return plan.model_copy(update={
        "arrangement": arrangement,
        "stop_conditions": (*safety_or_other_stops, *stops),
    })


def update_player_arrangement(
    plan,
    state: WorldState,
    request: PlayerArrangementUpdateRequest,
    *,
    visible_entities: Mapping[str, Mapping[str, object]] | None = None,
    present_contact_ids: Sequence[str] = (),
) -> LongActionPlan:
    """Build revised descriptive text and fresh trigger baselines at a checkpoint."""

    old = plan.arrangement or LongActionArrangement()
    if old.revision != request.expected_revision:
        raise ArrangementResolutionError("stale_arrangement_revision")
    intent = PlayerArrangementIntent(
        goal_text=(request.goal_text if "goal_text" in request.model_fields_set else old.goal_text),
        routine_text=(request.routine_text if "routine_text" in request.model_fields_set else old.routine_text),
        report_topics=(request.report_topics if request.report_topics is not None else old.report_topics),
        interrupt_when=(
            request.interrupt_when if "interrupt_when" in request.model_fields_set
            else tuple(PlayerInterruptIntent(kind=condition.kind, contact_id=condition.contact_id)
                       for condition in plan.stop_conditions
                       if condition.kind in {"contact_arrives", "message_received", "combat_started"})
        ),
    )
    arrangement, new_interrupts = build_player_arrangement(
        state, plan.actor_id, intent, visible_entities=visible_entities,
        present_contact_ids=present_contact_ids, revision=old.revision + 1,
    )
    if arrangement is None:
        arrangement = LongActionArrangement(revision=old.revision + 1)
    elif arrangement.intent_text is None and old.intent_text is not None:
        arrangement = arrangement.model_copy(update={"intent_text": old.intent_text})
    retained = tuple(
        condition for condition in plan.stop_conditions
        if condition.kind not in {"contact_arrives", "message_received", "combat_started"}
    )
    return plan.model_copy(update={
        "arrangement": arrangement,
        "stop_conditions": (*retained, *new_interrupts),
    })


def arrangement_acknowledgment(plan) -> str:
    """Make the queued authorization visible without suggesting hidden execution."""

    arrangement = plan.arrangement
    if arrangement is None:
        return ""
    parts: list[str] = []
    if arrangement.goal_text:
        parts.append(f"目标：{arrangement.goal_text}。")
    if arrangement.routine_text:
        parts.append(f"安排：{arrangement.routine_text}。")
    if arrangement.report_topics:
        parts.append("汇报关注：" + "、".join(arrangement.report_topics) + "。")
    labels = []
    for condition in plan.stop_conditions:
        if condition.kind == "contact_arrives":
            labels.append(f"{condition.contact_name}来访")
        elif condition.kind == "message_received":
            labels.append(f"收到{condition.contact_name}的新消息或信件")
        elif condition.kind == "combat_started":
            labels.append("进入战斗")
    if labels:
        parts.append("遇到" + "或".join(labels) + "时暂停，留给你决定后续行动。")
    if not parts and arrangement.intent_text:
        parts.append(f"已保存你的安排说明：{arrangement.intent_text[:500]}。")
    return "".join(parts)


def append_arrangement_acknowledgment(reply: dict, plan) -> dict:
    """Append the actual saved policy to an immutable queue acknowledgment."""

    message = arrangement_acknowledgment(plan)
    if not message:
        return reply
    updated = dict(reply)
    content = updated.get("content")
    if isinstance(content, str):
        updated["content"] = content + message
    return updated


def public_arrangement(plan) -> dict[str, object] | None:
    """Return only player-readable arrangement fields, without internal IDs."""

    arrangement = plan.arrangement
    if arrangement is None:
        return None
    return {
        "revision": arrangement.revision,
        "intent_text": arrangement.intent_text,
        "goal_text": arrangement.goal_text,
        "routine_text": arrangement.routine_text,
        "report_topics": list(arrangement.report_topics),
        "interrupt_conditions": [
            {
                "kind": row.kind,
                "contact_name": row.contact_name,
                **({"contact_id": str(row.contact_id)} if row.contact_id is not None else {}),
                **({"need": row.need, "threshold": row.threshold} if row.need is not None else {}),
                **({"status": row.status} if row.status is not None else {}),
            }
            for row in plan.stop_conditions
            if row.kind in {"contact_arrives", "message_received", "combat_started"}
        ],
    }


def arrangement_report_receipt(plan, job) -> dict[str, object] | None:
    """Record which requested topics had a supported observed result at a checkpoint."""

    arrangement = getattr(plan, "arrangement", None)
    committed_tick = getattr(job, "committed_through_tick", None)
    status = getattr(getattr(job, "status", None), "value", None)
    if (arrangement is None or not arrangement.report_topics or type(committed_tick) is not int
            or status not in {"paused", "succeeded", "failed", "cancelled"}):
        return None
    started_tick = plan.started_tick
    payload = getattr(job, "payload", None)
    raw_receipts = payload.get("arrangement_interrupt_receipts", []) if isinstance(payload, Mapping) else []
    receipts = []
    if isinstance(raw_receipts, list):
        for raw in raw_receipts:
            try:
                receipts.append(ArrangementInterruptReceipt.model_validate(raw))
            except (TypeError, ValueError):
                continue
    truncated = isinstance(payload, Mapping) and payload.get("arrangement_interrupt_receipts_truncated") is True
    known_contact_names = tuple(
        condition.contact_name for condition in plan.stop_conditions
        if condition.contact_name is not None
    )
    entries = []
    for topic in arrangement.report_topics:
        normalized = _normalize(topic)
        mentioned_contacts = tuple(name for name in known_contact_names if _normalize(name) in normalized)
        matches = []
        for receipt in receipts:
            receipt_contact_name = receipt.contact_name
            if mentioned_contacts and not all(
                receipt_contact_name is not None and _normalize(name) == _normalize(receipt_contact_name)
                for name in mentioned_contacts
            ):
                continue
            if receipt.kind == "message_received" and any(
                word in normalized for word in ("信", "消息", "邮件", "letter", "message", "email")
            ):
                summary = "有新消息或信件到达；作业在收信时暂停。"
            elif receipt.kind == "contact_arrives" and any(
                word in normalized for word in ("来访", "来找", "拜访", "到访", "见面", "visit", "contact")
            ):
                summary = "有联系人到场；作业在其到场时暂停。"
            elif receipt.kind == "combat_started" and any(
                word in normalized for word in ("战斗", "袭击", "攻击", "combat", "attack")
            ):
                summary = "进入战斗；作业在战斗开始时暂停。"
            else:
                continue
            matches.append({
                "kind": receipt.kind,
                "tick": str(receipt.tick),
                **({"contact_name": receipt.contact_name} if receipt.contact_name is not None else {}),
                **({"reference_id": str(receipt.contact_id)} if receipt.contact_id is not None else {}),
                "summary": summary,
            })
        if matches:
            entries.append({
                "topic": topic,
                "outcome": "matched",
                "matches": matches,
            })
        else:
            entries.append({
                "topic": topic,
                "outcome": "receipt_history_incomplete" if truncated else "no_verified_receipt",
                "summary": (
                    "此作业的可核实回执记录不完整，无法判断该主题。"
                    if truncated else "此作业没有相应可核实回执。"
                ),
            })
    return {
        "status": status,
        "from_tick": str(started_tick) if type(started_tick) is int else None,
        "through_tick": str(committed_tick),
        "committed_ticks": str(max(0, committed_tick - started_tick)) if type(started_tick) is int else None,
        "entries": entries,
    }


def _require_explicit_interrupt_language(text: str, interrupts: Sequence[PlayerInterruptIntent]) -> None:
    normalized = text.casefold()
    for item in interrupts:
        if item.kind == "message_received":
            if not _INBOUND_MESSAGE_RE.search(normalized):
                raise ArrangementResolutionError("interrupt_not_explicit")
            if not any(word.casefold() in normalized for word in _CONDITION_WORDS):
                raise ArrangementResolutionError("interrupt_not_explicit")
            continue
        words = _ARRIVAL_WORDS if item.kind == "contact_arrives" else (
            _COMBAT_WORDS
        )
        if not any(word.casefold() in normalized for word in words):
            raise ArrangementResolutionError("interrupt_not_explicit")
        if not any(word.casefold() in normalized for word in _CONDITION_WORDS):
            raise ArrangementResolutionError("interrupt_not_explicit")


def _require_contact_text(
    text: str | None,
    contact_name: str,
    kind: str,
    contact_id: UUID,
    present_contact_ids: Sequence[str],
) -> None:
    if text is None:
        return
    present = {str(value) for value in present_contact_ids}
    clauses = re.split(r"[，,。！？!?;；\n]|然后|另外|同时|而且|but\b|and then\b", text, flags=re.IGNORECASE)
    for clause in clauses:
        if kind == "message_received":
            is_event_clause = bool(_INBOUND_MESSAGE_RE.search(clause))
        else:
            is_event_clause = any(word.casefold() in clause.casefold() for word in _ARRIVAL_WORDS)
        if not is_event_clause:
            continue
        if _normalize(contact_name) in _normalize(clause):
            if kind != "message_received" or not _is_outgoing_message_reference(clause, contact_name):
                return
            continue
        if any(word.casefold() in clause.casefold() for word in _PRONOUN_WORDS):
            if present and present != {str(contact_id)}:
                raise ArrangementResolutionError("ambiguous_contact")
            return
    raise ArrangementResolutionError("contact_not_named")


def _is_outgoing_message_reference(text: str, contact_name: str) -> bool:
    normalized = _normalize(text)
    target = re.escape(_normalize(contact_name))
    patterns = (
        rf"(?:给|向){target}(?:写|寄|发|发送|回).{{0,24}}(?:信|消息|邮件)",
        rf"(?:写|寄|发|发送)给{target}(?:.{0,8}(?:信|消息|邮件))?",
        rf"\b(?:write\s+to|send\s+to|message)\s+{re.escape(contact_name)}\b",
    )
    return any(re.search(pattern, normalized, flags=re.IGNORECASE) for pattern in patterns)


def _normalize(value: str) -> str:
    return re.sub(r"\s+", "", value.casefold())
