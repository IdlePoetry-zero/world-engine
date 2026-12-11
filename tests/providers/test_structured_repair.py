"""Exercise production routing and provider serializers with recorded failure shapes."""

import json
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator
import pytest

from world_engine.adapters.models import (
    ChatMessage, EnvironmentSecretResolver, ModelGateway, ModelRequest, ProviderKind, RoleTask,
)
from world_engine.adapters.models.errors import ProviderError
from world_engine.adapters.models.structured import strict_compatible, transport_schema
from world_engine.application.operations import ModelOperations, OperationsStore
from world_engine.domain.models import AccessScope


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tag: str = Field(pattern=r"^[a-z]+$")
    delta: int
    duration_seconds: int = Field(le=3600)

    @field_validator("delta")
    @classmethod
    def limited_delta(cls, value):
        if abs(value) > 3:
            raise ValueError("outside the permitted delta")
        return value


GOOD = {"tag": "read", "delta": 1, "duration_seconds": 120}
ENDPOINTS = {
    ProviderKind.DEEPSEEK: "https://api.deepseek.com",
    ProviderKind.ANTHROPIC: "https://api.anthropic.com",
    ProviderKind.OPENAI_COMPATIBLE: "https://api.openai.com/v1",
    ProviderKind.OLLAMA: "http://127.0.0.1:11434",
}


def routed(tmp_path, kind, replies, retry_limit=1):
    received = []

    def handle(request):
        received.append(json.loads(request.content))
        message = replies[len(received) - 1]
        if isinstance(message, int):
            return httpx.Response(message, json={})
        if kind is ProviderKind.ANTHROPIC:
            data = {"model": "fixture", "content": [{"type": "text", "text": message}],
                    "stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 5}}
        elif kind is ProviderKind.OLLAMA:
            data = {"model": "fixture", "message": {"role": "assistant", "content": message},
                    "done": True, "done_reason": "stop", "prompt_eval_count": 10, "eval_count": 5}
        else:
            finish = "length" if message is None else "stop"
            data = {"model": "fixture", "choices": [{"finish_reason": finish, "message": {"content": message or '{"tag":'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        return httpx.Response(200, json=data)

    store = OperationsStore(tmp_path / "ops.db")
    user = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    provider = store.save_provider(user, {
        "kind": kind.value, "name": "fixture", "base_url": ENDPOINTS[kind], "default_model": "fixture",
        "secret_ref": None if kind is ProviderKind.OLLAMA else "env:MODEL_FIXTURE",
        "max_retries": retry_limit, "enabled": True,
        "capability_overrides": {"json_schema": kind is not ProviderKind.DEEPSEEK, "json_mode": True},
    })
    store.save_settings(user, {"routes": {"intent": {"provider_id": provider["provider_id"]}}, "local_only": False})
    gateway = ModelGateway(
        secret_resolver=EnvironmentSecretResolver({"MODEL_FIXTURE"}, environ={"MODEL_FIXTURE": "fixture-value"}),
        transports={kind: httpx.MockTransport(handle)},
    )
    return ModelOperations(store, gateway), user, received


def request(**kwargs):
    return ModelRequest(role_task=RoleTask.INTENT, messages=(ChatMessage("user", "原始意图"),),
                        output_schema=Decision.model_json_schema(), validate_structure=Decision.model_validate, **kwargs)


@pytest.mark.parametrize("kind", list(ENDPOINTS))
@pytest.mark.parametrize(("broken", "field"), [
    (json.dumps(GOOD | {"tag": "123"}), "tag"),
    (json.dumps(GOOD | {"carried_rumor_source_id_placeholder": "private"}), "additionalProperties"),
    (json.dumps(GOOD | {"delta": 9}), "delta"),
    (json.dumps(GOOD | {"duration_seconds": 7200}), "duration_seconds"),
    ('{"tag":', "json_invalid"),
])
async def test_one_bounded_repair_across_providers(tmp_path, kind, broken, field):
    service, user, calls = routed(tmp_path, kind, [broken, json.dumps(GOOD)])
    reservations = []
    result = await service.generate(user, request(reserve_repair=lambda attempt: not reservations.append(attempt)))
    assert result.normalized_output == GOOD
    assert len(calls) == len(service.store.list_calls(user)) == 2
    assert len(reservations) == 1 and reservations[0].timeout_policy.deadline_at is not None
    assert field in json.dumps(calls[1]) and "private" not in json.dumps(calls[1])
    assert result.call_trace.parent_trace is not None


@pytest.mark.parametrize(("allowed", "limit", "second", "total"), [
    (False, 2, "{}", 1), (True, 0, "{}", 1), (True, 2, "{}", 2), (True, 2, 503, 2),
])
async def test_refused_budget_disabled_retry_and_failed_correction(tmp_path, allowed, limit, second, total):
    service, user, calls = routed(tmp_path, ProviderKind.DEEPSEEK, ["{}", second], limit)
    with pytest.raises(ProviderError):
        await service.generate(user, request(reserve_repair=lambda _: allowed))
    assert len(calls) == len(service.store.list_calls(user)) == total


async def test_explicit_output_limit_corrects_once_without_increasing_tokens(tmp_path):
    service, user, calls = routed(tmp_path, ProviderKind.DEEPSEEK, [None, json.dumps(GOOD)])
    result = await service.generate(user, request())
    assert result.normalized_output == GOOD
    assert "output_limit" in json.dumps(calls[1])
    assert calls[0].get("max_tokens") == calls[1].get("max_tokens")


async def test_external_correction_does_not_stack_another_provider_retry(tmp_path):
    service, user, calls = routed(tmp_path, ProviderKind.DEEPSEEK, ["{}", json.dumps(GOOD)])
    with pytest.raises(ProviderError) as exc:
        await service.generate(user, request(repair_managed_externally=True))
    assert len(calls) == 1
    assert "required" in exc.value.repair_hint


def test_optional_and_literal_default_are_not_lost():
    schema = {"type": "object", "properties": {"default": {"anyOf": [{"type": "null"}, {"type": "string"}],
                                                          "default": None}}, "additionalProperties": False}
    transported = transport_schema(schema)
    assert "default" in transported["properties"]
    assert "default" not in transported["properties"]["default"]
    assert not strict_compatible(transported)
    assert strict_compatible(transported | {"required": ["default"]})
    assert "default" in schema["properties"]["default"]
