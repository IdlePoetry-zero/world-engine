from __future__ import annotations

import importlib.util
from pathlib import Path
import sys


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit-social-plan-overlaps.py"
SPEC = importlib.util.spec_from_file_location("audit_social_plan_overlaps", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
auditor = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = auditor
SPEC.loader.exec_module(auditor)


def test_inspection_report_source_allows_receipt_owner_to_differ_from_subject() -> None:
    reporter_id = "reporter"
    subject_id = "investigated-person"
    topic_id = "original-observation"
    receipt_id = "inspection-receipt"
    message = {
        "source_refs": [receipt_id, topic_id],
    }
    source_records = {
        auditor._norm(topic_id): {
            "id": topic_id,
            "kind": "observation",
            "holder_id": reporter_id,
            "subject_id": subject_id,
            "source_refs": [],
        },
        auditor._norm(receipt_id): {
            "id": receipt_id,
            "kind": "observation",
            "owner_id": reporter_id,
            "subject_id": subject_id,
            "source_refs": [topic_id],
            "topic_inspection": "nothing_hidden_found",
        },
    }

    assert reporter_id != subject_id
    record_sequences = {
        auditor._norm(topic_id): 4,
        auditor._norm(receipt_id): 8,
    }
    assert auditor._inspection_report_sources(message, reporter_id, source_records, record_sequences, 9) == (
        auditor._norm(receipt_id),
        auditor._norm(topic_id),
    )

    source_records[auditor._norm(receipt_id)]["subject_id"] = "unrelated-person"
    assert auditor._inspection_report_sources(message, reporter_id, source_records, record_sequences, 9) is None
    source_records[auditor._norm(receipt_id)]["subject_id"] = subject_id
    record_sequences[auditor._norm(receipt_id)] = 9
    assert auditor._inspection_report_sources(message, reporter_id, source_records, record_sequences, 9) is None
