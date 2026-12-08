"""Bind each explicit material question to one or more player-visible answers."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .testimony_context import asks_open_personal_history
from .testimony_readback import render_testimony_readback


@dataclass(frozen=True)
class MaterialAnswer:
    kind: str
    reference: str
    subject: str
    text: str


def material_questions(question: str) -> list[str]:
    # Take only independent questions. Leave open-ended compound phrasing to
    # the normal dialogue reviewer, which also understands intentions and acts.
    units = [part.strip() for part in re.findall(r"[^?？。.!！]+[?？。.!！]*", question) if part.strip()]
    if len(units) == 1:
        # Coordinated questions often share a single question mark. Split only
        # when both sides carry a question of their own, keeping topic prefaces
        # and alternatives such as “or did you leave it alone” attached.
        fragments = re.split(r"[,，;；]|\s+and\s+(?=who|where|when|what|how|did|have|is)", units[0], flags=re.I)
        interrogative = re.compile(r"谁|哪|什么|怎样|如何|是否|有没有|多少|"
                                   r"\b(?:who|where|when|what|how|did|have you|is it)\b", re.I)
        units = []
        for fragment in fragments:
            fragment = fragment.strip()
            if not fragment:
                continue
            if units and (not interrogative.search(units[-1]) or not interrogative.search(fragment)):
                units[-1] += "，" + fragment if re.search(r"[\u3400-\u9fff]", question) else ", " + fragment
            else:
                units.append(fragment)
    # Keep delivery instructions as context in the full speech. A polite last
    # sentence about how to answer must not discard the actual questions.
    units = [unit for unit in units if not _delivery_aside(unit)]
    return units if 2 <= len(units) <= 8 else []


def _delivery_aside(unit: str) -> bool:
    if unit.endswith(("?", "？")):
        return False
    text = unit.strip(" 。.!！")
    if re.search(r"谁|哪|什么|为何|多少|是否|\b(?:who|where|what|why|whether|when)\b", text, re.I):
        return False
    return bool(re.match(
        r"(?:请)?(?:按|照|凭)(?:你|您)(?:的记忆|所知|所见|知道|看到|记得|了解|亲历).{0,25}(?:说|答)|"
        r"(?:不确定|记不清|不清楚).{0,8}(?:可以|就|请).{0,5}(?:直说|说明|保留)|"
        r"(?:please )?(?:answer|speak) (?:in your own words|from memory|as best you can)",
        text, re.I,
    ))


def material_answers(experience, speaker, listener, question) -> dict[str, MaterialAnswer]:
    choices = {}
    for row in experience.get("artifacts", ()):
        if row.get("semantic_type") != "artifact_custody" or row.get("holder_id") != str(speaker):
            continue
        for key in ("describe", "editing", "custody"):
            selected = {"artifact_id": row["artifact_id"], key: True}
            rendered = render_testimony_readback(selected, experience, speaker, listener, question)
            if rendered:
                ref = ("artifact-description:" + row["artifact_id"]) if key == "describe" else row["evidence_ref"]
                choices[f"fact{len(choices)}"] = MaterialAnswer(key, ref, row["text"], rendered)
    for row in experience.get("heard_claims", ()):
        for sentence in re.findall(r"[^。！？.!?]+[。.!?！？]?", row.get("text", "")):
            selected = {"report_ref": row["evidence_ref"], "report_excerpt": sentence.strip()}
            rendered = render_testimony_readback(selected, experience, speaker, listener, question)
            if rendered and not any(
                choice.reference == row["evidence_ref"] and sentence.strip() in choice.text
                for choice in choices.values()
            ):
                choices[f"fact{len(choices)}"] = MaterialAnswer("report", row["evidence_ref"],
                                                            row["speaker_name"], rendered)
    chinese = bool(re.search(r"[\u3400-\u9fff]", question))
    unknown = {
        "report": ("这段消息是谁传的，我说不准。", "I couldn’t say who reported that."),
        "describe": ("它究竟是什么样，我说不清。", "I’m not sure what it looks like."),
        "editing": ("有没有人改过它，我说不准。", "I couldn’t say whether it was changed."),
        "custody": ("我说不准现在是谁收着它。", "I couldn’t say who has it now."),
    }
    for kind, words in unknown.items():
        choices["unknown_" + kind] = MaterialAnswer(kind, "", "", words[0 if chinese else 1])
    return choices


def material_selection_schema(questions, choices, refusals):
    # Named required properties prevent omission of a whole question even when
    # the model cannot find evidence. No copy of generated prose is trusted.
    options = [*choices, *refusals, "aside", "other"]
    slot = {"type": "array", "minItems": 1, "maxItems": 4, "items": {"enum": options}}
    return {"type": "object", "properties": {str(i): slot for i in range(len(questions))},
            "required": [str(i) for i in range(len(questions))], "additionalProperties": False}


def actual_refusals(review, answer):
    return {f"decline{row.index}": row.text + row.ending for row in review or ()
            if row.action == "keep" and row.basis == "non_factual" and row.text in answer
            and re.search(r"不愿|不想(?:说|谈)|不方便(?:说|谈)|won.t (?:say|discuss)|rather not", row.text, re.I)}


def selected_reports(decision, questions, choices):
    """Compare every admissible report against each requested source topic."""
    checks = {}
    if not isinstance(decision, dict):
        return checks
    for index, question in enumerate(questions):
        keys = decision.get(str(index))
        if not isinstance(keys, list) or not any(
            isinstance(key, str) and key in choices and choices[key].kind == "report" for key in keys
        ):
            continue
        for key, choice in choices.items():
            if choice.kind == "report" and choice.reference:
                checks[f"{index}_{key}"] = {"question": question, "quote": choice.text}
    return checks


def _limited_firsthand_answer(question, quote):
    # A statement may identify what the source personally checked, while
    # explicitly leaving the rest unknown. Preserve that qualification even
    # when a reviewer reads the question as asking for a definitive finding.
    match = re.search(r"关于(?:最近|近期|目前|现在|当时)?的?([^，,。？?]{1,24})", question)
    if not match or not re.search(r"我(?:自己|亲自|亲眼|亲身|亲手)", quote):
        return False
    topic = re.sub(r"(?:的?(?:情况|状况|问题|消息|进展)|况)$", "", match[1]).strip("的 ")
    return bool(topic and topic in quote and re.search(r"没有核实|未核实|没核实|未确认|尚不确定", quote))


def screen_selected_reports(decision, checks, verdict):
    screened = {}
    for slot, keys in decision.items():
        if not isinstance(keys, list):
            return decision
        candidates = {
            name.split("_", 1)[1]: item for name, item in checks.items() if name.startswith(slot + "_")
        }
        if not candidates:
            screened[slot] = keys
            continue
        qualified = [key for key, item in candidates.items() if _limited_firsthand_answer(item["question"], item["quote"])]
        relevant = [key for key in candidates if isinstance(verdict, dict) and verdict.get(f"{slot}_{key}") is True]
        original_choices = [key for key in keys if isinstance(key, str) and key in relevant]
        retained = list(dict.fromkeys(qualified + (original_choices or relevant)))[:2]
        other_keys = [key for key in keys if isinstance(key, str) and key not in candidates and key != "unknown_report"]
        screened[slot] = other_keys + (retained or ["unknown_report"])
    return screened


def material_reply(decision, questions, choices, refusals, review, original):
    # The material picker has no option for an action performed by the
    # speaker. Hand the entire mixed question to the general testimony pass.
    if any(asks_open_personal_history(question) for question in questions):
        return None
    if not isinstance(decision, dict) or set(decision) != {str(i) for i in range(len(questions))}:
        return None
    parts = []
    for i in range(len(questions)):
        keys = decision[str(i)]
        if not isinstance(keys, list) or not keys or len(keys) > 4:
            return None
        proven = {choices[k].kind for k in keys if isinstance(k, str) and k in choices and choices[k].reference}
        for key in keys:
            if not isinstance(key, str):
                return None
            if key == "aside" and len(keys) == 1 and not re.search(
                r"[?？]|谁|哪|什么|怎么|是否|\b(?:who|where|when|what|how|whether)\b", questions[i], re.I,
            ):
                continue
            if key in refusals:
                line = refusals[key]
            elif key in choices:
                choice = choices[key]
                if not choice.reference and choice.kind in proven:
                    continue
                if choice.kind == "custody" and "describe" in proven:
                    # A holding record identifies which object we describe.
                    # Repeat it only when this question also asks who holds it.
                    if not re.search(r"谁.{0,5}(?:拿|收|持|保管)|谁手|是否.{0,5}(?:拿|持有|保管)|who (?:has|keeps|holds)", questions[i], re.I):
                        continue
                line = choice.text
                # An appearance can retain the character's verified wording.
                # Reports use the attributed readback with its qualification.
                if choice.kind == "describe" and choice.reference:
                    line = next((row.text + row.ending for row in review or ()
                                 if row.action == "keep" and row.basis == "artifact_description"
                                 and row.evidence_refs == (choice.reference,) and row.text in original), line)
            else:
                return None  # Includes non-material questions. Use general coverage.
            if line not in parts:
                parts.append(line)
    answer = ("" if any(re.search(r"[\u3400-\u9fff]", q) for q in questions) else " ").join(parts)
    return answer if 0 < len(answer) <= 4000 else None
