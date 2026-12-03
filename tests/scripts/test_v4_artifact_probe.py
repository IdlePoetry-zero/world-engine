import asyncio
from itertools import count
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from world_engine.domain.models import AccessScope


class OfflineArtifactModels:
    def __init__(self, folder: Path):
        self.scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
        self.folder = folder
        self.requests = 0
        self.create_requests = 0

    async def generate(self, _scope, request):
        self.requests += 1
        body = json.loads(request.messages[-1].content)
        prompt = body["player_request"]
        scene = body["scene_context"]
        actor_id = scene["actor"]["id"]
        people = {row["name"]: row["id"] for row in scene["co_located_people"]}
        items = scene["local_items"]

        if "周远" in prompt:
            item = items[0]
            intent = {
                "kind": "open_action",
                "category": "daily_life",
                "action_summary": "一起观察物件并交流细节。",
                "duration_seconds": 300,
                "difficulty": "trivial",
                "participant_ids": [people["唐梨"], people["周远"]],
            }
        elif items:
            item = next(
                (row for row in items if row.get("holder_id") == actor_id),
                items[0],
            )
            transfer = {
                "artifact_id": item["id"],
                "new_holder_id": people["唐梨"],
            }
            intent = {
                "kind": "open_action",
                "category": "daily_life",
                "action_summary": "当面把物件交给唐梨保管。",
                "duration_seconds": 300,
                "difficulty": "trivial",
                "participant_ids": [people["唐梨"]],
                "on_success": {"transfer_artifact": transfer},
                "on_partial": {"transfer_artifact": transfer},
            }
        else:
            self.create_requests += 1
            if self.create_requests == 1:
                return SimpleNamespace(normalized_output={
                    "decision": "defer",
                    "reason": "先确认手边是否有合适材料。",
                })
            creation = {
                "name": "手绘索引卡",
                "description": "一张带有独特记号、可单独辨认的纸卡。",
                "holder_id": actor_id,
            }
            intent = {
                "kind": "open_action",
                "category": "craft_repair",
                "action_summary": "制作一张可辨认的索引卡。",
                "duration_seconds": 300,
                "difficulty": "trivial",
                "on_success": {"create_artifact": creation},
                "on_partial": {"create_artifact": creation},
            }

        return SimpleNamespace(normalized_output={
            "decision": "execute",
            "reason": "动作在当前地点可行。",
            "intent": intent,
        })


def test_v4_artifact_probe_runs_fully_offline_through_adjudicator_and_repository(tmp_path, monkeypatch):
    from scripts import v4_artifact_probe

    app = OfflineArtifactModels(tmp_path)
    fixture_ids = count(1)
    monkeypatch.setattr(v4_artifact_probe, "uuid4", lambda: UUID(int=next(fixture_ids)))
    report = asyncio.run(v4_artifact_probe.run(app))

    assert report["status"] == "passed"
    assert (tmp_path / "artifact.json").is_file()
    saved = json.loads((tmp_path / "artifact.json").read_text(encoding="utf-8"))
    assert saved["replay"]["matches"] is True
    assert saved["artifact"]["holder_id"] == saved["artifact"]["expected_holder_id"]
    attempts = [
        attempt
        for step in saved["steps"]
        for attempt in step["attempts"]
    ]
    assert app.requests == len(attempts)
    command_ids = [attempt["command_id"] for attempt in attempts]
    assert len(command_ids) == len(set(command_ids))
    assert saved["steps"][0]["attempts"][0]["receipt"] == "adjudication_not_executable"
    assert all(attempt["committed"] for attempt in attempts if attempt["decision"] == "execute")
    interaction = saved["steps"][2]["attempts"][0]
    assert interaction["artifact_visible_to_actor"] is True
    assert saved["steps"][2]["status"] == "completed"
