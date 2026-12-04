from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from world_engine.domain.async_letters import (
    AsyncLetterRecord,
    metadata_with_async_letters,
    plan_async_letter_followup_opportunity,
)
from world_engine.domain.components import PlaceComponent
from world_engine.domain.models import AccessScope, CommandEnvelope, NewWorld, WorldEntity, WorldState
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository

from scripts import v4_letter_followup_probe


class _FakeApp:
    def __init__(self, folder: Path, scope: AccessScope):
        self.folder = folder
        self.scope = scope
        self.case = None
        self.tick = None
        self.calls = []

    async def generate(self, scope, request):
        self.calls.append(request)
        return SimpleNamespace(
            normalized_output={
                "decision": "defer",
                "reason": "我看到了来信，先把手头的修理收尾，之后再去找写信的人。",
                "intent": None,
            },
            reported_model="offline-mock",
            to_public_dict=lambda: {"provider_usage": {"input_tokens": 0, "output_tokens": 0}},
        )


def _create_source_bundle(source_folder: Path, scope: AccessScope):
    world_id, branch_id = uuid4(), uuid4()
    player_id, npc_id, place_id, letter_id, delivery_event_id = (uuid4() for _ in range(5))
    tick = 1_000
    letter = AsyncLetterRecord(
        letter_id=letter_id,
        sender_id=player_id,
        sender_name="季岚",
        recipient_id=npc_id,
        origin_place_id=place_id,
        delivery_method="registered_contact",
        delivery_channel="local-post",
        text="我已经到修理棚，底片洗好后我们一起看。",
        sent_tick=tick,
        delivered_tick=tick,
        last_event_id=delivery_event_id,
    )
    state = WorldState(
        current_tick=tick,
        player_id=player_id,
        entities={
            place_id: WorldEntity(
                id=place_id,
                kind="place",
                name="修理棚",
                components={"place": PlaceComponent().model_dump(mode="json")},
            ),
            player_id: WorldEntity(id=player_id, kind="character", name="季岚", location_id=place_id),
            npc_id: WorldEntity(id=npc_id, kind="character", name="林沅", location_id=place_id),
        },
        metadata=metadata_with_async_letters(
            {"living_world_tier_promotion_policy": "living_world_tiers.v1"}, [letter],
        ),
    )
    source_folder.mkdir(parents=True, exist_ok=True)
    database_path = source_folder / "letter-probe.sqlite3"
    database = Database("sqlite:///" + database_path.as_posix())
    repository = WorldRepository(database)
    repository.create_schema()
    repository.create_world(scope, NewWorld(
        world_id=world_id,
        branch_id=branch_id,
        title="Offline letter follow-up test",
        ruleset_version="1.0.0",
        state=state,
    ))
    command_id = uuid4()
    opportunity = plan_async_letter_followup_opportunity(
        state,
        letter,
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version="1.0.0",
        delivery_event_id=delivery_event_id,
    )
    assert opportunity is not None
    repository.commit_command(
        scope,
        world_id,
        branch_id,
        CommandEnvelope(
            command_id=command_id,
            actor_id=player_id,
            idempotency_key="offline-letter-opportunity",
            expected_state_version=0,
            command_type="letter.followup.opportunity",
            payload={},
        ),
        [opportunity],
    )
    head = repository.read_world(scope, world_id, branch_id)
    replay = repository.replay(scope, world_id, branch_id, from_genesis=True)
    assert replay.state_hash == head.state_hash
    database.dispose()
    (source_folder / "letter.json").write_text(json.dumps({
        "probe": "offline-source-letter",
        "status": "passed",
        "world_id": str(world_id),
        "branch_id": str(branch_id),
        "verification": {
            "reply_letter_id": str(letter_id),
            "head_state_hash": head.state_hash,
            "replay_matches_head": True,
        },
    }, ensure_ascii=False), encoding="utf-8")
    return world_id, branch_id, letter_id


def test_followup_probe_runs_against_isolated_sqlite_copy_with_offline_model(tmp_path, monkeypatch):
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    source_folder = tmp_path / "v4-letter-delivery"
    output_folder = tmp_path / "v4-letter-followup"
    _, _, letter_id = _create_source_bundle(source_folder, scope)
    source_report_before = (source_folder / "letter.json").read_bytes()
    source_db_before = (source_folder / "letter-probe.sqlite3").read_bytes()
    monkeypatch.setenv("V4_LETTER_SOURCE", "v4-letter-delivery")
    app = _FakeApp(output_folder, scope)

    report_path = asyncio.run(v4_letter_followup_probe.run(app))

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "passed"
    assert report["source"]["reply_letter_id"] == str(letter_id)
    assert report["job"]["encountered_recipient_beat"] is True
    assert report["npc_model_context"]["incoming_reply_text_present_in_actual_model_request"] is False
    assert report["npc_model_context"]["sealed_envelope_present_in_actual_model_request"] is True
    assert report["npc_model_context"]["unread_body_absent_from_actual_model_request"] is True
    assert report["verification"]["reply_body_absent_from_actual_model"] is True
    assert report["visible_material_before_beat"]["letter"]["sealed"] is True
    assert "text" not in report["visible_material_before_beat"]["letter"]
    assert report["reaction"]["read"] is False
    assert report["reaction"]["reply"] is False
    assert report["reaction"]["left_unread"] is True
    assert report["reaction"]["mentioned"] is True
    assert report["target_model_evidence"]["classification"] == "model_response_returned"
    assert report["target_model_evidence"]["model_call_attempted"] is True
    assert report["target_model_evidence"]["model_response_received"] is True
    assert report["reaction"]["independent_action_observed"] is False
    assert report["verification"]["final_replay_matches_head"] is True
    assert report["verification"]["source_letter_report_preserved"] is True
    assert report["verification"]["source_database_preserved"] is True
    assert len(app.calls) == 1
    assert (source_folder / "letter.json").read_bytes() == source_report_before
    assert (source_folder / "letter-probe.sqlite3").read_bytes() == source_db_before
    assert (output_folder / "letter-followup.sqlite3").is_file()
    assert (source_folder / "letter-followup.sqlite3").exists() is False


def test_model_proposal_blocked_by_player_control_is_not_reported_as_no_model_call():
    player_id = str(uuid4())
    evidence = v4_letter_followup_probe._target_model_evidence(
        [{
            "reported_model": "offline-mock",
            "normalized_model_text": {
                "decision": "execute",
                "intent": {
                    "participant_ids": [player_id],
                    "on_success": {"letter_action": {"operation": "read"}},
                },
            },
        }],
        {
            "source": "policy",
            "living_npc_decision": "defer",
            "explanation": "A player-controlled participant must choose to join.",
        },
        {player_id},
    )

    assert evidence["model_call_attempted"] is True
    assert evidence["model_response_received"] is True
    assert evidence["proposal_decision"] == "execute"
    assert evidence["proposal_controlled_participant_count"] == 1
    assert evidence["proposed_letter_actions"] == [{"outcome": "on_success", "operation": "read"}]
    assert evidence["host_response_source"] == "policy"
    assert evidence["host_living_npc_decision"] == "defer"
    assert evidence["classification"] == "model_proposal_blocked_for_controlled_participant"


def test_followup_without_target_model_call_is_classified_separately():
    evidence = v4_letter_followup_probe._target_model_evidence([], None, set())

    assert evidence["model_call_attempted"] is False
    assert evidence["model_response_received"] is False
    assert evidence["classification"] == "no_model_call"
