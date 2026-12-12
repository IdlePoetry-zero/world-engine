"""Project player-known topics that can be continued with present people."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from world_engine.domain.artifacts import ARTIFACT_TRACKING_VERSION, artifact_holder_id


_FOLLOWUP_KINDS = frozenset({"observation", "claim", "belief", "rumor", "fact"})
_MAX_FOLLOWUPS = 18
_MAX_PER_PERSON = 4
_MAX_SUMMARY_LENGTH = 180


def project_scene_followups(
    state: Mapping[str, Any],
    actor_id: str,
    projected_entities: Mapping[str, Any],
    *,
    traveling: bool = False,
) -> list[dict[str, str]]:
    """Return bounded, traceable questions for people the actor can ask now.

    Topics come from either a pair's own prior exchange (both directions must
    be present under the same source event), a record explicitly visible to
    both people, or a tracked physical artifact that is visible in the scene
    and currently held by that person.  The projection contains no private
    plans, unobserved items, or records outside the actor's knowledge scope.
    """
    if traveling:
        return []
    entities = state.get("entities")
    if not isinstance(entities, Mapping):
        return []
    actor = entities.get(actor_id)
    if not isinstance(actor, Mapping) or actor.get("status", "active") != "active":
        return []
    location_id = actor.get("location_id")
    if location_id is None:
        return []
    tick = _as_int(state.get("current_tick", 0))
    people = {
        person_id: entity
        for person_id, entity in projected_entities.items()
        if person_id != actor_id
        and isinstance(entity, Mapping)
        and entity.get("kind") in {"character", "person"}
        and entity.get("status", "active") == "active"
        and entity.get("location_id") == location_id
        and isinstance(entity.get("name"), str)
        and entity.get("name", "").strip()
    }
    if not people:
        return []

    records = [row for row in state.get("knowledge", ()) if isinstance(row, Mapping)]
    known_by_actor = [row for row in records if _available_to(row, actor_id, tick)]
    paired_exchange_refs: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    for row in records:
        if row.get("kind") != "memory":
            continue
        holder_id, subject_id = row.get("holder_id"), row.get("subject_id")
        if holder_id is None or subject_id is None or not _available_to(row, str(holder_id), tick):
            continue
        paired_exchange_refs[(str(holder_id), str(subject_id))].update(_exchange_refs(row))

    # Private copies of the same observed event are independent evidence of
    # shared experience. Never surface a bystander's private account.
    witnessed = {
        (row.get("owner_id"), row.get("source_event_id"))
        for row in records
        if row.get("kind") == "observation" and row.get("action_outcome")
        and row.get("source_event_id") and row.get("owner_id") in people
        and _available_to(row, str(row["owner_id"]), tick)
    }
    candidates: defaultdict[str, list[tuple[Mapping[str, Any], str]]] = defaultdict(list)
    for row in known_by_actor:
        kind = row.get("kind")
        person_id = str(row.get("subject_id", ""))
        source_label: str | None = None
        if (
            kind == "memory"
            and str(row.get("holder_id", "")) == actor_id
            and person_id in people
            and _exchange_refs(row).intersection(paired_exchange_refs.get((person_id, actor_id), set()))
        ):
            source_label = "当面交谈"
        elif (kind == "observation" and row.get("action_outcome")
              and (person_id, row.get("source_event_id")) in witnessed):
            source_label = "共同见闻"
        elif kind in _FOLLOWUP_KINDS:
            source_person_id = _person_source_id(row, people)
            if source_person_id is not None and _visible_to_pair(row, actor_id, source_person_id):
                person_id = source_person_id
                source_label = _source_label(row)
        if source_label is not None:
            candidates[person_id].append((row, source_label))
    result: list[dict[str, str]] = []
    counts: defaultdict[str, int] = defaultdict(int)
    claimed_ids: set[str] = set()

    for person_id, person in people.items():
        for row in sorted(
            candidates.get(person_id, ()),
            key=lambda item: (
                _as_int(item[0].get("received_tick", 0)), str(item[0].get("id", "")),
            ),
            reverse=True,
        ):
            if counts[person_id] >= _MAX_PER_PERSON:
                break
            row, source_label = row
            record_id = row.get("id")
            claim = row.get("claim") if row.get("action_outcome") else row.get("summary") or row.get("claim")
            if record_id is None or not isinstance(claim, str) or not claim.strip():
                continue
            stable_id = str(record_id)
            if stable_id in claimed_ids:
                continue
            summary = _compact(claim, _MAX_SUMMARY_LENGTH)
            if source_label == "共同见闻" and row.get("action_outcome"):
                label = {"failed": "尝试未成", "partial": "部分落实", "succeeded": "已有结果"}.get(row["action_outcome"])
                if label:
                    summary = _compact(f"{label} · {summary}", _MAX_SUMMARY_LENGTH)
            result.append({
                "id": stable_id,
                "person_id": person_id,
                "person_name": str(person.get("name")),
                "summary": summary,
                "source_label": source_label,
                "tick": str(row.get("received_tick", 0)),
                "question": _question(summary, source_label, str(person.get("name"))),
            })
            claimed_ids.add(stable_id)
            counts[person_id] += 1
            if len(result) >= _MAX_FOLLOWUPS:
                return result

    # A tracked item is a visible, current source in its own right. It is only
    # suggested when its scene projection exposes the object and the current
    # holder is one of the people standing here.
    for item_id, item in entities.items():
        if len(result) >= _MAX_FOLLOWUPS:
            break
        if item.get("kind") != "item" or item.get("status", "active") != "active":
            continue
        if item_id not in projected_entities:
            continue
        holder_id = str(artifact_holder_id(item) or "")
        person = people.get(holder_id)
        if person is None or counts[holder_id] >= _MAX_PER_PERSON + 1:
            continue
        components = item.get("components")
        artifact = components.get("narrative_artifact") if isinstance(components, Mapping) else None
        if not isinstance(artifact, Mapping) or artifact.get("tracking_version") != ARTIFACT_TRACKING_VERSION:
            continue
        if not artifact.get("origin_event_id") and not artifact.get("last_transfer_event_id"):
            continue
        item_name = projected_entities[item_id].get("name")
        if not isinstance(item_name, str) or not item_name.strip():
            continue
        updated_tick = artifact.get("updated_tick", artifact.get("created_tick"))
        if updated_tick is None or _as_int(updated_tick) > tick:
            continue
        stable_id = f"artifact:{item_id}"
        if stable_id in claimed_ids:
            continue
        summary = f"「{item_name.strip()}」目前由{person['name']}保管。"
        result.append({
            "id": stable_id,
            "person_id": holder_id,
            "person_name": str(person["name"]),
            "summary": summary,
            "source_label": "实物保管",
            "tick": str(updated_tick),
            "question": f"我问{person['name']}：你手边这件「{item_name.strip()}」，能跟我说说它的情况吗？",
        })
        claimed_ids.add(stable_id)
        counts[holder_id] += 1
    return result


def current_evidence_for_scene_followups(
    rows: list[Mapping[str, Any]],
) -> tuple[list[dict[str, str]], set[str]]:
    """Allow temporal review to cite only verified current artifact custody."""
    sources: list[dict[str, str]] = []
    admissible_ids: set[str] = set()
    for row in rows:
        evidence_ref = row.get("id")
        if (
            not isinstance(evidence_ref, str)
            or not evidence_ref.startswith("artifact:")
            or row.get("source_label") != "实物保管"
            or not isinstance(row.get("person_id"), str)
            or not isinstance(row.get("summary"), str)
            or not isinstance(row.get("tick"), str)
        ):
            continue
        sources.append({
            "evidence_ref": evidence_ref,
            "source_type": "tracked_artifact_custody",
            "artifact_id": evidence_ref.removeprefix("artifact:"),
            "summary": row["summary"],
            "holder_id": row["person_id"],
            "tick": row["tick"],
        })
        admissible_ids.add(evidence_ref)
    return sources, admissible_ids


def _available_to(record: Mapping[str, Any], actor_id: str, tick: int) -> bool:
    visibility = record.get("visibility")
    if isinstance(visibility, Mapping):
        policy = visibility.get("policy")
        if policy == "author_only":
            return False
        subjects = {str(value) for value in visibility.get("subject_ids", ())}
        if policy == "public":
            pass
        elif policy == "subject_ids":
            if actor_id not in subjects:
                return False
        elif actor_id not in {str(record.get("owner_id", "")), str(record.get("holder_id", ""))}:
            return False
    elif actor_id not in {str(record.get("owner_id", "")), str(record.get("holder_id", ""))}:
        return False
    received_tick = _as_int(record.get("received_tick", 0))
    valid_from = record.get("valid_from_tick")
    return received_tick <= tick and (valid_from is None or _as_int(valid_from) <= tick)


def _visible_to_pair(record: Mapping[str, Any], actor_id: str, person_id: str) -> bool:
    visibility = record.get("visibility")
    if not isinstance(visibility, Mapping):
        return False
    policy = visibility.get("policy")
    if policy == "public":
        return True
    if policy == "subject_ids":
        subjects = {str(value) for value in visibility.get("subject_ids", ())}
        return actor_id in subjects and person_id in subjects
    return False


def _person_source_id(record: Mapping[str, Any], people: Mapping[str, Any]) -> str | None:
    subject_id = record.get("subject_id")
    if subject_id is not None and str(subject_id) in people:
        return str(subject_id)
    disclosure = record.get("disclosure")
    if isinstance(disclosure, Mapping):
        speaker_id = disclosure.get("speaker_id")
        if speaker_id is not None and str(speaker_id) in people:
            return str(speaker_id)
    return None


def _exchange_refs(record: Mapping[str, Any]) -> set[str]:
    provenance = record.get("provenance")
    if not isinstance(provenance, (list, tuple)):
        return set()
    return {
        str(source.get("reference_id"))
        for source in provenance
        if isinstance(source, Mapping)
        and source.get("kind") == "observation"
        and source.get("reference_id") is not None
    }


def _source_label(record: Mapping[str, Any]) -> str:
    if isinstance(record.get("disclosure"), Mapping):
        return "对方的说明"
    return {
        "observation": "共同见闻",
        "claim": "共同说法",
        "belief": "共同判断",
        "rumor": "共同听闻",
        "fact": "共同记录",
    }.get(str(record.get("kind")), "共同记录")


def _question(summary: str, source_label: str, person_name: str) -> str:
    if source_label == "共同见闻" and summary.startswith(("尝试未成 · ", "部分落实 · ", "已有结果 · ")):
        return f"{person_name}，关于「{summary}」，后来有变化吗？你知道还影响到谁了吗？"
    if source_label == "当面交谈":
        return f"我问{person_name}：你之前提到「{summary}」；后来有新情况吗？"
    return f"我问{person_name}：我之前了解到「{summary}」，想再问问这件事当时的情况。你愿意说说吗？"


def _compact(value: str, limit: int) -> str:
    normalized = " ".join(value.split())
    return normalized if len(normalized) <= limit else normalized[: limit - 1].rstrip() + "…"


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
