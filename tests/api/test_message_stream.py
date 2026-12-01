import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from world_engine.api.conversation import conversation_router
from world_engine.application.narrative_stream import generate_with_progress
from world_engine.adapters.models.contracts import StreamEventKind


def test_sse_returns_identical_receipt_and_preserves_request_identity():
    seen = []

    class Service:
        async def send(self, scope, body):
            seen.append(body.request_id)
            return {"content": "只读答复", "world_effect": False}

    ids = {key: str(uuid4()) for key in ("request_id", "world_id", "branch_id", "session_id", "actor_id")}
    body = {**ids, "mode": "ask_gm", "text": "这里是哪里？", "expected_state_version": "0"}
    app = FastAPI()
    app.include_router(conversation_router(Service(), lambda request: "owner"))
    with TestClient(app) as http:
        url = f"/api/v1/worlds/{ids['world_id']}/messages"
        reply = http.post(url, json=body, headers={"Accept": "text/event-stream"})
        assert reply.headers["content-type"].startswith("text/event-stream")
        frames = dict(tuple(line.split(": ", 1)[1] for line in frame.splitlines())
                      for frame in reply.text.strip().split("\n\n"))
        assert json.loads(frames["started"]) == {"request_id": ids["request_id"]}
        assert list(frames).index("receipt") < list(frames).index("narrative")
        assert json.loads(frames["narrative"])["text"] == "只读答复"
        assert json.loads(frames["result"]) == http.post(url, json=body).json()
    assert len(seen) == 2 and seen[0] == seen[1]


async def test_unvalidated_model_text_never_enters_progress_callback():
    class Gateway:
        async def stream(self, config, request):
            yield SimpleNamespace(kind=StreamEventKind.TEXT_DELTA, text="invalid reference")
            yield SimpleNamespace(kind=StreamEventKind.COMPLETED, result="validated envelope")

    progress = []
    result = await generate_with_progress(Gateway(), None, None, progress.append)
    assert result == "validated envelope"
    assert progress == [len("invalid reference")]
