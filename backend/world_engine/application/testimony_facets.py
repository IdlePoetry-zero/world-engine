"""Shared schema for semantic testimony facets returned by the selector."""

from __future__ import annotations

from typing import Any


TESTIMONY_FACETS = (
    "artifact_description",
    "artifact_custody",
    "artifact_editing",
    "first_hand_observation",
    "reported_source",
    "personal_action",
    "invitation",
    "recipient_response",
    "recipient_attendance",
    "recipient_inspection",
    "follow_up_intent",
    "event_relation",
)

TESTIMONY_FACET_SELECTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "facet": {"enum": list(TESTIMONY_FACETS)},
        "question_excerpt": {"type": "string", "maxLength": 200},
        "answered_excerpt": {"type": ["string", "null"], "maxLength": 1200},
        "evidence_refs": {
            "type": "array", "items": {"type": "string", "maxLength": 200}, "maxItems": 8,
        },
        "answer_kind": {"enum": ["supported", "uncertain", "refused", "none"]},
    },
    "required": ["facet", "question_excerpt", "answered_excerpt", "evidence_refs", "answer_kind"],
    "additionalProperties": False,
}
