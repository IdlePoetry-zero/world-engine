"""Shared proposal schemas, scene projection and navigation checks."""

import re
from decimal import Decimal
from uuid import UUID
from pydantic.json_schema import GenerateJsonSchema
from world_engine.agents import build_agent_knowledge
from world_engine.domain.components import HealthComponent, InventoryComponent, PlaceRoute
from world_engine.domain.inventory import allocate_fifo_lots
from world_engine.domain.evidence_destruction import validate_destroyable_historical_item
from world_engine.domain.models import WorldState
from world_engine.domain.treatment import is_medicine_resource
from world_engine.rules.engine import route_accessible
from ..institutional_credit_context import institutional_credit_context
from ..itinerary_chat import QueueItineraryIntent
from ..life_arrangements import PlayerArrangementIntent
from ..private_gift_decisions import RequestPrivateGiftReplyIntent
from ..combat_truce_context import combat_cover_options, combat_truce_options
from ..safe_conduct_context import safe_conduct_action_context
from ..shipment_context import shipment_dispatch_options
from ..study_chat import QueueStudyIntent
from ..visibility import project_player_state
from ..scene_followups import project_scene_followups
from ..work_chat import FollowWorkRoutineIntent, QueueWorkIntent


_MEETING_UNAVAILABLE_CODE = "relationship_invitation_meeting_unavailable"
_MEETING_UNAVAILABLE_TEXT = "这段约会时间已过或不可用，未确认安排。"
_ATTENDANCE_UNAVAILABLE_TEXT = "目前无法登记这份赴约。请确认邀约已接受、双方在时段内同场且有空，并且你尚未登记。"
_INTERLOCUTOR_CUSTODY_RE = re.compile(
    r"(?:你[^，,。！？!?;；]{0,28}(?:保管|收着|收好|拿着|带着|持有|留着|保存|放着|还有)"
    r"|(?:保管|收着|收好|拿着|带着|持有|留着|保存|放着)[^，,。！？!?;；]{0,16}(?:你|您)"
    r"|在(?:你|您)(?:那儿|那里|这儿|这里|手里|手上|身边)"
    r"|\b(?:do you|are you)\s+(?:still\s+)?(?:have|holding|keeping|carrying|in possession of)\b"
    r"|\bin your (?:hands|possession)\b)",
    re.IGNORECASE,
)


def _asks_interlocutor_about_item_custody(text: str) -> bool:
    """Recognize narrow direct questions about whether the interlocutor holds an item."""
    return bool(_INTERLOCUTOR_CUSTODY_RE.search(text))


def action_command_payload(action) -> dict[str, object]:
    """Keep private letter bodies only in the pair-private event, not command audit payloads."""
    payload = action.model_dump(mode="json")
    if action.kind == "async_letter":
        if action.operation == "reply":
            payload["reply_text"] = "[stored in pair-private letter event]"
        return payload
    if action.kind != "open_action":
        return payload

    branch_names = ("on_success", "on_partial", "on_failure")
    branches = [payload.get(name) for name in branch_names]
    if not any(
        isinstance(branch, dict) and (branch.get("leave_note") is not None or branch.get("letter_action") is not None)
        for branch in branches
    ):
        return payload

    payload["action_summary"] = "处理一封信件"
    for branch in branches:
        if not isinstance(branch, dict):
            continue
        for field in (
            "tag_changes", "need_shifts", "relation_shifts", "relation_labels", "skill_xp",
        ):
            branch[field] = []
        for field in (
            "witness_memory", "resulting_mood", "resulting_whim", "inscribe_chapter_memory",
            "inscribe_core_memory", "evolved_life_pursuit", "reputation_tag", "rumor_seed",
            "echo_seed", "settled_echo_id", "echo_settlement", "create_artifact", "transfer_artifact",
        ):
            branch[field] = None
        note = branch.get("leave_note")
        if isinstance(note, dict):
            note["text"] = "[stored in pair-private letter event]"
        letter_action = branch.get("letter_action")
        if isinstance(letter_action, dict) and letter_action.get("reply_text") is not None:
            letter_action["reply_text"] = "[stored in pair-private letter event]"
    return payload


class _ActionProposalSchemaGenerator(GenerateJsonSchema):
    """Keep inferred field-name titles out of the model's action proposal schema."""

    def field_title_should_be_set(self, schema) -> bool:
        # This generator is used only for the action proposal sent to the
        # structured-output model. Explicit Field(title=...) metadata is already
        # present in the generated property and remains preserved by Pydantic.
        return False


def _build_action_proposal_schema(intent_adapter, *, schema_generator=None, include_life_arrangement=False):
    generator_options = {} if schema_generator is None else {"schema_generator": schema_generator}
    action_intent_schema = intent_adapter.json_schema(**generator_options)
    study_intent_schema = QueueStudyIntent.model_json_schema(**generator_options)
    work_intent_schema = QueueWorkIntent.model_json_schema(**generator_options)
    saved_work_routine_schema = FollowWorkRoutineIntent.model_json_schema(**generator_options)
    itinerary_intent_schema = QueueItineraryIntent.model_json_schema(**generator_options)
    arrangement_intent_schema = (
        PlayerArrangementIntent.model_json_schema(**generator_options) if include_life_arrangement else None
    )
    gift_reply_schema = RequestPrivateGiftReplyIntent.model_json_schema(**generator_options)
    schema = {
        "type": "object",
        "properties": {
            "action": {"anyOf": [
                action_intent_schema, study_intent_schema, work_intent_schema, saved_work_routine_schema,
                itinerary_intent_schema, gift_reply_schema,
                {"type": "null"},
            ]},
            "clarification": {"type": "string", "maxLength": 1000},
            # Optional so integrations that still return the v1 {action,
            # clarification} envelope remain schema-compatible. Missing
            # classifications are handled fail-closed below.
            "classification": {
                "type": "string",
                "enum": ["execute", "missing_detail", "unsupported", "inquiry"],
            },
        },
        "required": ["action", "clarification"],
        "additionalProperties": False,
    }
    if include_life_arrangement:
        schema["properties"]["life_arrangement"] = {
            "anyOf": [arrangement_intent_schema, {"type": "null"}],
        }
    definitions = {}
    for item in (
        action_intent_schema, study_intent_schema, work_intent_schema, saved_work_routine_schema,
        itinerary_intent_schema, gift_reply_schema, arrangement_intent_schema,
    ):
        if item is not None:
            definitions.update(item.pop("$defs", {}))
    if definitions:
        schema["$defs"] = definitions
    return schema


def _requests_life_arrangement(text: str) -> bool:
    """Include the larger optional contract only for an explicit ongoing-policy request."""
    normalized = text.casefold()
    cues = (
        "如果", "要是", "一旦", "期间", "来找我", "来访", "暂停", "收到信", "来信", "新消息",
        "汇报", "报告", "总结", "复盘", "告诉我有没有", "结束时我想知道",
        "every day", "every evening", "every week", "routine", "ongoing", "long-term",
        "if i receive", "if i get", "pause when", "report back", "summarize",
    )
    has_cue = any(cue in normalized for cue in cues)
    describes_persisting_action = any(word in normalized for word in (
        "安顿下来", "长期", "持续", "例行", "日常", "每晚", "每天", "每周", "目标", "routine", "ongoing",
    ))
    return has_cue and (describes_persisting_action or any(word in normalized for word in (
        "暂停", "报告", "汇报", "总结", "复盘", "pause", "report", "summarize",
    )))


_DIALOGUE_TARGET_SCHEMA = {
    "type": "object",
    "properties": {"target_id": {"type": ["string", "null"]},
                   "purpose": {"enum": ["dialogue", "ask_npc_claim"]},
                   "testimony_focus": {"enum": ["none", "self_experience", "explicit_fact_query"]},
                   "requests_material_or_report_source": {"type": "boolean"},
                   "requests_compound_testimony_coverage": {"type": "boolean"},
                   "navigation_intent": {
                       "enum": ["none", "destination", "person", "both", "lodging", "service", "resource"]
                   },
                   "subject_id": {"type": ["string", "null"]},
                   "predicate": {"type": ["string", "null"], "enum": ["entity_status", "entity_location", None]},
                   "effective_tick": {"type": ["integer", "null"]},
                   "clarification": {"type": "string", "maxLength": 400}},
    "required": ["target_id", "clarification", "navigation_intent"],
    "additionalProperties": False,
}
_DIALOGUE_REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "utterance": {"type": "string", "minLength": 1, "maxLength": 1200},
        "testimony_focus": {"enum": ["none", "self_experience"]},
        "navigation": {
            "type": "object",
            "properties": {
                "kind": {"enum": ["none", "destination", "person", "rumor", "unknown"]},
                "route_id": {"type": ["string", "null"]},
                "to_place_id": {"type": ["string", "null"]},
                "person_id": {"type": ["string", "null"]},
                "rumor_record_id": {"type": ["string", "null"]},
            },
            "required": ["kind", "route_id", "to_place_id", "person_id", "rumor_record_id"],
            "additionalProperties": False,
        },
    },
    "required": ["utterance", "navigation"],
    "additionalProperties": False,
}


_ACTIONABLE_NAVIGATION_RE = re.compile(
    r"\b(?:you can|you should|go to|head to|try|ask|find|look for|stay at)\b"
    r"|(?:你(?:可以|不妨|最好|应该|先)?\s*(?:去|前往|走到|找|问|询问|打听|投宿|落脚|住宿)"
    r"|(?:可以|建议|不妨|最好|不如|应该|先)\s*(?:你\s*)?(?:去|前往|走到|找|问|询问|打听|投宿|落脚|住宿)"
    r"|^\s*(?:先)?(?:去|前往|走到|问问|询问|打听|找)"
    r"|(?:去|前往|走到).{0,20}(?:找|问|打听|投宿|落脚)"
    r"|(?:问问|询问|打听|找).{0,20}(?:掌柜|店主|店家|老板|路人|居民|人|旅店|客栈|住处|地方|地点))",
    re.IGNORECASE,
)
_SELF_DIRECTED_NAVIGATION_INTENT_RE = re.compile(
    r"^\s*(?:我|我们|咱们|在下)\s*.{0,24}"
    r"(?:想|要|打算|准备|计划|愿意|需要|得|可以|先|就)\s*"
    r"(?:去|前往|走到|往|找|问|询问|打听)"
    r"|^\s*(?:I|we)\b.{0,32}\b(?:want|plan|intend|need|hope|can|will|should)\b"
    r".{0,16}\b(?:go|head|walk|find|ask|look|stay)\b",
    re.IGNORECASE,
)
_NAVIGATION_CONDITIONAL_LEADIN_RE = re.compile(
    r"^\s*(?:你|你们|如果|要是|若|倘若).{0,32}(?:愿意|有空|方便|肯|可以|帮忙|搭把手|乐意)"
)


def _contains_actionable_navigation_advice(text: str) -> bool:
    if not isinstance(text, str):
        return False
    if _SELF_DIRECTED_NAVIGATION_INTENT_RE.search(text):
        return False
    return _ACTIONABLE_NAVIGATION_RE.search(text) is not None


def _remove_unverified_navigation_clauses(text: str) -> str:
    """Drop only free-form clauses that contain actionable navigation advice."""
    if not isinstance(text, str):
        return ""
    parts = re.split(r"([，,；;：:—–。！？!?\n])", text)
    clauses = parts[::2]
    separators = parts[1::2]
    removed = [bool(clause.strip()) and _contains_actionable_navigation_advice(clause) for clause in clauses]
    for index, drop in enumerate(removed):
        if (drop and index > 0 and separators[index - 1] in {"，", ",", "：", ":", "—", "–"}
                and _NAVIGATION_CONDITIONAL_LEADIN_RE.search(clauses[index - 1])):
            removed[index - 1] = True

    rendered = []
    for index, clause in enumerate(clauses):
        if removed[index]:
            continue
        rendered.append(clause)
        if index < len(separators):
            separator = separators[index]
            if index + 1 < len(clauses) and removed[index + 1] and separator in {"，", ",", "：", ":", "—", "–"}:
                separator = "。"
            rendered.append(separator)
    return "".join(rendered).strip()


def _validate_dialogue_navigation(
    navigation, destinations, askable_people, known_rumors, *, navigation_intent="none",
):
    """Resolve NPC navigation advice against this player's current scene."""
    if not isinstance(navigation, dict):
        return None

    kind = navigation.get("kind")
    if navigation_intent in {"lodging", "service", "resource"} and kind in {"destination", "person"}:
        # Reachability and presence alone do not establish that a place or person
        # offers the requested accommodation, service, or goods.
        return {"kind": "unknown"}
    if kind == "destination":
        route_id, destination_id = navigation.get("route_id"), navigation.get("to_place_id")
        row = next((item for item in destinations
                    if item.get("route_id") == route_id and item.get("to_place_id") == destination_id), None)
        if row is None:
            return {"kind": "unknown"}
        return {
            "kind": "destination", "route_id": route_id, "destination_id": destination_id,
            "destination_name": row["destination_name"],
        }
    if kind == "person":
        person_id = navigation.get("person_id")
        person = next((item for item in askable_people if item.get("person_id") == person_id), None)
        if person is None:
            return {"kind": "unknown"}
        return {"kind": "person", "person_id": person_id, "person_name": person["name"]}
    if kind == "rumor":
        rumor_id = navigation.get("rumor_record_id")
        rumor = next((item for item in known_rumors if item.get("rumor_id") == rumor_id), None)
        if rumor is None or _contains_actionable_navigation_advice(rumor["claim"]):
            return {"kind": "unknown"}
        return {
            "kind": "rumor", "rumor_record_id": rumor_id,
            "text": rumor["claim"], "status": "unverified",
        }
    if kind == "unknown":
        return {"kind": "unknown"}
    if kind == "none":
        return None
    return {"kind": "unknown"}


def _render_dialogue_navigation(guidance, navigation_intent="none", *, route_check=None):
    """Build the complete navigation reply from validated scene references."""
    if guidance is None:
        return ""
    if guidance["kind"] == "destination":
        return f"我能确认的下一站是{guidance['destination_name']}，从这里现在可以走过去。"
    if guidance["kind"] == "person":
        return f"现在在场、可以当面询问的人是{guidance['person_name']}。"
    if guidance["kind"] == "rumor":
        rumor = guidance["text"].rstrip("。")
        if not rumor.startswith(("听说", "据说", "有人说", "传言")):
            rumor = f"听说{rumor}"
        matches = (route_check or {}).get("matched_places", [])
        if matches and route_check.get("status") == "reachable_public_destination_match":
            place = matches[0]["place_name"]
            return f"{rumor}。我只知道有路去{place}，传闻里的事尚未核实。"
        return f"{rumor}。这消息尚未核实，眼下我也指不出一条能走的路。"
    unknown_by_intent = {
        "lodging": "住宿这件事，我暂时无法确认哪里能提供，也不确定该问谁。",
        "service": "你要找的服务，我暂时无法确认哪里能提供，也不确定该问谁。",
        "resource": "你要找的物资，我暂时无法确认哪里有，也不确定该问谁。",
    }
    return unknown_by_intent.get(navigation_intent, "这件事我暂时不知道该去哪里打听，也不确定该问谁。")


def _scene_accessible_routes(state, actor_id, visible, authoritative):
    entities = state["entities"]
    actor = entities[actor_id]
    location = actor.get("location_id")
    components = entities.get(location, {}).get("components", {})
    routes = []
    for route in components.get("place", {}).get("routes", []):
        destination = entities.get(route["to_place_id"], {})
        if route["from_place_id"] != location or not route["is_open"]:
            continue
        if not destination or (destination.get("components", {}).get("hidden") and route["to_place_id"] not in visible["entities"]):
            continue
        if authoritative is None and (route["access_tags"] or
            destination["components"].get("place", {}).get("access_policy", "open") != "open"):
            continue
        if authoritative is not None:
            if not route_accessible(authoritative, authoritative.entities[UUID(actor_id)],
                                    PlaceRoute.model_validate(route)):
                continue
        routes.append({key: route[key] for key in ("route_id", "to_place_id", "travel_ticks")}
                      | {"destination_name": destination["name"]})
    return routes


def action_scene(state, actor_id, *, authoritative: WorldState | None = None):
    visible = project_player_state(state, actor_id)
    entities = state["entities"]
    actor = entities[actor_id]
    location = actor.get("location_id")
    routes = _scene_accessible_routes(state, actor_id, visible, authoritative)
    recipes = [
        recipe | {"producer_id": producer["id"]}
        for producer in (actor, entities.get(location, {}))
        for recipe in producer.get("components", {}).get("production", {}).get("recipes", [])
    ]
    local_market = visible["market_offers"]
    scene = visible | {"routes": routes, "market_offers": local_market["offers"],
                       "market_currency_resource_id": local_market["currency_resource_id"], "recipes": recipes,
                       "current_tick": state.get("current_tick", 0),
                       "actor_skills": actor["components"].get("skills", {})}
    scene["scene_followups"] = project_scene_followups(
        state, actor_id, visible["entities"], traveling=bool(visible.get("own_active_travel")),
    )
    scene["shipment_dispatch_options"] = shipment_dispatch_options(state, visible, routes, actor_id)
    if authoritative is not None:
        scene.update(safe_conduct_action_context(authoritative, visible, actor_id))
        credit = institutional_credit_context(authoritative, UUID(actor_id), visible_organization_ids=set(map(UUID, visible["entities"])))
        if credit["represented_institutions"]:
            scene["institutional_credit"] = credit
        destroyable_historical_items = []
        for visible_id in visible["entities"]:
            try:
                item, _artifact, _location_id = validate_destroyable_historical_item(
                    authoritative, actor_id=UUID(actor_id), target_id=UUID(visible_id),
                )
            except ValueError:
                continue
            destroyable_historical_items.append({"target_id": str(item.id), "name": item.name})
        scene["destroyable_sources"] = destroyable_historical_items
        actor_knowledge = build_agent_knowledge(authoritative, UUID(actor_id))
        scene["investigation_records"] = [
            {
                "record_id": str(record.id),
                "subject_id": str(record.subject_id),
                "kind": record.kind,
                "claim": record.claim,
                "fact": record.fact.model_dump(mode="json"),
                "received_tick": record.received_tick,
            }
            for record in actor_knowledge.known_records
            if record.fact is not None and record.subject_id is not None
            and record.kind in {"observation", "rumor", "claim", "belief"}
        ]
        scene["case_evidence_assessments"] = [
            {
                "record_id": str(record.id),
                "subject_id": str(record.subject_id) if record.subject_id is not None else None,
                "summary": record.summary,
                "finding": record.assessment.finding,
                "predicate": record.assessment.predicate,
                "effective_tick": record.assessment.effective_tick,
            }
            for record in actor_knowledge.known_records
            if record.assessment is not None and record.owner_id == UUID(actor_id)
        ]
    combat = actor["components"].get("combat_encounter")
    if (actor.get("status") == "active" and isinstance(combat, dict)
        and combat.get("status") == "active" and combat.get("location_id") == location):
        opponent_id = combat.get("opponent_id")
        opponent = visible["entities"].get(opponent_id, {})
        opponent_encounter = entities.get(opponent_id, {}).get("components", {}).get("combat_encounter", {})
        if (
            opponent.get("location_id") == location and opponent.get("status") == "active"
            and isinstance(opponent_encounter, dict) and opponent_encounter.get("opponent_id") == actor_id
            and opponent_encounter.get("encounter_id") == combat.get("encounter_id")
            and opponent_encounter.get("status") == "active"
        ):
            scene["active_combat"] = {"opponent_id": opponent_id, "opponent_name": opponent.get("name")}
    if authoritative is not None:
        truce = combat_truce_options(authoritative, UUID(actor_id), visible["entities"])
        if truce is not None:
            scene["combat_truce_options"] = truce
        cover = combat_cover_options(authoritative, UUID(actor_id), visible["entities"])
        if cover is not None:
            scene["combat_cover_options"] = cover
    current_tick = int(state.get("current_tick", 0))
    treatment = _self_treatment_context(actor, visible["resources"], current_tick)
    if treatment is not None:
        scene["self_treatment"] = treatment
    if actor.get("status") == "active" and location is not None:
        patients = []
        for target_id, target in visible["entities"].items():
            if (
                target_id == actor_id or target.get("location_id") != location
                or target.get("kind") not in {"character", "person"} or target.get("status") != "incapacitated"
            ):
                continue
            health = entities[target_id]["components"].get("health", {})
            injury_id = health.get("incapacitating_injury_id")
            if injury_id is not None:
                patients.append({"target_id": target_id, "name": target.get("name"), "injury_id": str(injury_id)})
        if patients:
            medicine_ids = (
                treatment["medicine_resource_ids"] if treatment is not None
                else _owned_treatment_medicine(actor, visible["resources"], current_tick)
            )
            if medicine_ids:
                scene["nearby_incapacitated_treatment"] = {"targets": patients, "medicine_resource_ids": medicine_ids}
    return scene


def _self_treatment_context(actor, resources, current_tick):
    components = actor["components"]
    raw_health = components.get("health")
    if actor.get("status") != "active" or not isinstance(raw_health, dict) or not raw_health.get("injuries"):
        return None
    health = HealthComponent.model_validate(raw_health)
    untreated = [
        {"injury_id": str(injury.injury_id), "injury_type": injury.injury_type, "severity": injury.severity}
        for injury in health.injuries if not injury.treated
    ]
    if not untreated:
        return None
    return {
        "target_id": actor["id"], "injuries": untreated,
        "medicine_resource_ids": _owned_treatment_medicine(actor, resources, current_tick),
    }


def _owned_treatment_medicine(actor, resources, current_tick):
    inventory = InventoryComponent.model_validate(actor["components"].get("inventory", {}))
    medicine_ids = set()
    for account_id, account in resources.items():
        resource_id = account["resource_id"]
        if not is_medicine_resource(resource_id) or Decimal(account["balance"]) < 1:
            continue
        try:
            allocate_fifo_lots(
                inventory, resource_id=resource_id, quantity=Decimal("1"),
                at_tick=current_tick, account_id=UUID(account_id),
            )
        except ValueError:
            continue
        medicine_ids.add(resource_id)
    return sorted(medicine_ids)
