import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import replace
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import time
from threading import Event, Thread, Timer
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from world_engine.api.app import create_app
from world_engine.api.contracts import RoleRoute
from world_engine.api.security import LocalSession
from world_engine.application.errors import ApplicationFailure
from world_engine.application.operations import ModelOperations, OperationsStore
from world_engine.adapters.models.contracts import (
    AttemptRecord, CallTrace, ChatMessage, CostRecord, CostState, DataPolicy, DepthProfile, FinishReason,
    GenerationProfile, ModelRequest, PriceVersion, ProviderKind, ProviderUsage, RoleTask, SpeedProfile,
    TimeoutPolicy, TraceContext, utc_now,
)
from world_engine.adapters.models.errors import ProviderError, ProviderErrorCode, TransportFailureKind
from world_engine.adapters.models.gateway import ModelGateway
from world_engine.domain.errors import Conflict, NotFound
from world_engine.domain.models import AccessScope


def scope():
    return AccessScope(tenant_id=uuid4(), user_id=uuid4())


def provider_document(url="http://127.0.0.1:9999/v1"):
    return {"kind": "openai_compatible", "name": "Test endpoint", "base_url": url,
            "default_model": "fixture", "enabled": True, "secret_ref": None}


@dataclass(frozen=True)
class _SyntheticCallTrace:
    request_id: str
    started_at: datetime

    def to_public_dict(self):
        return {
            "request_id": self.request_id,
            "parent_trace": None,
            "world_id": None,
            "branch_id": None,
            "job_id": None,
            "role_task": RoleTask.GM_ANSWER.value,
            "provider_id": "fixture",
            "provider_kind": ProviderKind.OPENAI_COMPATIBLE.value,
            "requested_model": "fixture",
            "reported_model": "fixture",
            "started_at": self.started_at.isoformat(),
            "ended_at": self.started_at.isoformat(),
            "queue_seconds": None,
            "first_token_seconds": None,
            "validation_seconds": None,
            "attempts": [],
            "finish_reason": "stop",
            "usage": {"source": "reported", "total_tokens": 2, "input_tokens": 1, "output_tokens": 1},
            "cost": {"state": "unknown", "amount": None, "currency": None, "components": {}},
            "error_code": None,
            "end_reason": "completed",
        }


@dataclass(frozen=True)
class _StubResult:
    normalized_output: str
    call_trace: CallTrace


def _budget_request(request_id: str) -> ModelRequest:
    return ModelRequest(
        role_task=RoleTask.GM_ANSWER,
        messages=(ChatMessage("user", "fixture budget input"),),
        profile=GenerationProfile(SpeedProfile.BALANCED, DepthProfile.DEEP, 8),
        trace_context=TraceContext(request_id=request_id, correlation_id="budget-test"),
    )


def _fixture_price(provider_id: str) -> PriceVersion:
    return PriceVersion(
        provider_id=provider_id, model_id="fixture", currency="USD",
        source_url="https://prices.example/fixture",
        effective_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        input_per_million=Decimal("1000"), cached_input_per_million=Decimal("1000"),
        output_per_million=Decimal("1000"),
    )

def _configure_cloud_route(store: OperationsStore, user, provider, *, budget=None) -> None:
    settings = {
        "cloud_allowed": True, "local_only": False,
        "routes": {"gm_answer": {"provider_id": provider["provider_id"], "max_output_tokens": 8}},
    }
    if budget is not None:
        settings["budget"] = budget
    store.save_settings(user, settings)


def _stub_trace(config, request, *, error=None):
    now = utc_now()
    attempts = () if error is None else (AttemptRecord(
        attempt_number=1,
        started_at=now,
        ended_at=now,
        elapsed_seconds=0.0,
        outcome="error",
        retryable=error.retryable,
        possibly_billed=error.possibly_billed,
        usage=ProviderUsage(),
        error_code=error.code.value,
        transport_failure_kind=error.transport_failure_kind,
    ),)
    return CallTrace(
        request_id=request.trace_context.request_id,
        parent_trace=request.trace_context.parent_trace,
        world_id=request.trace_context.world_id,
        branch_id=request.trace_context.branch_id,
        job_id=request.trace_context.job_id,
        role_task=request.role_task,
        speed_profile=request.profile.speed,
        depth_profile=request.profile.depth,
        data_policy=request.data_policy,
        provider_id=config.provider_id,
        provider_kind=config.kind,
        requested_model=request.model or config.default_model or "unknown",
        reported_model=None if error else request.model or config.default_model,
        started_at=now,
        ended_at=now,
        queue_seconds=None,
        first_token_seconds=None,
        validation_seconds=None,
        attempts=attempts,
        finish_reason=None if error else FinishReason.STOP,
        usage=ProviderUsage(),
        error_code=error.code.value if error else None,
        error_message=error.safe_message if error else None,
        end_reason="provider_error" if error else "completed",
        max_output_tokens=request.profile.max_output_tokens,
        transport_failure_kind=error.transport_failure_kind if error else None,
    )


class _RecordingGateway:
    def __init__(self, outcome_by_provider=None):
        self.outcome_by_provider = outcome_by_provider or {}
        self.calls = []

    async def generate(self, config, request):
        self.calls.append((config, request))
        outcome = self.outcome_by_provider.get(config.provider_id)
        if isinstance(outcome, BaseException):
            if isinstance(outcome, ProviderError):
                outcome.call_trace = _stub_trace(config, request, error=outcome)
            raise outcome
        return _StubResult("safe answer", _stub_trace(config, request))


class _RecordingScheduler:
    def __init__(self):
        self.providers = []

    @asynccontextmanager
    async def slot(self, config, speed, *, deadline_at=None):
        self.providers.append(config.provider_id)
        yield 0.0


def _npc_plan_review_request(*, max_output_tokens=2048):
    return ModelRequest(
        role_task=RoleTask.NPC_PLAN_REVIEW,
        messages=(ChatMessage("user", "review this NPC plan"),),
        profile=GenerationProfile(SpeedProfile.PATIENT, DepthProfile.EXHAUSTIVE, max_output_tokens),
        trace_context=TraceContext(request_id="review-request", parent_trace="review-parent"),
    )


def test_role_route_legacy_roundtrip_omits_empty_fallbacks_and_validates_targets():
    route = RoleRoute.model_validate({"provider_id": "primary", "model": "fixture"})
    assert route.model_dump() == {"provider_id": "primary", "model": "fixture"}

    with pytest.raises(ValidationError, match="primary provider"):
        RoleRoute.model_validate({"fallbacks": [{"provider_id": "fallback"}]})
    with pytest.raises(ValidationError, match="repeat"):
        RoleRoute.model_validate({
            "provider_id": "primary", "model": "fixture",
            "fallbacks": [{"provider_id": "primary", "model": "fixture"}],
        })
    with pytest.raises(ValidationError):
        RoleRoute.model_validate({
            "provider_id": "primary",
            "fallbacks": [{"provider_id": f"fallback-{index}"} for index in range(4)],
        })


def test_settings_validate_fallback_provider_references_and_effective_duplicates(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document())
    disabled = store.save_provider(user, provider_document() | {"enabled": False})

    with pytest.raises(Conflict, match="disabled"):
        store.save_settings(user, {
            "speed": "balanced", "depth": "deep", "local_only": False,
            "routes": {"gm_answer": {
                "provider_id": primary["provider_id"],
                "fallbacks": [{"provider_id": disabled["provider_id"]}],
            }},
        })
    with pytest.raises(NotFound):
        store.save_settings(user, {
            "speed": "balanced", "depth": "deep", "local_only": False,
            "routes": {"gm_answer": {
                "provider_id": primary["provider_id"],
                "fallbacks": [{"provider_id": "missing-provider"}],
            }},
        })
    with pytest.raises(ValueError, match="repeat"):
        store.save_settings(user, {
            "speed": "balanced", "depth": "deep", "local_only": False,
            "routes": {"gm_answer": {
                "provider_id": primary["provider_id"], "model": "fixture",
                "fallbacks": [{"provider_id": primary["provider_id"]}],
            }},
        })


@pytest.mark.asyncio
async def test_real_gateway_fallback_sends_target_caps_and_audits_both_http_calls(tmp_path):
    sent = []

    def handle(request):
        payload = json.loads(request.content)
        sent.append((request.url.host, payload))
        if request.url.host == "primary.example":
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        return httpx.Response(200, json={
            "id": "fallback-call",
            "model": "fallback-reported",
            "choices": [{"message": {"content": "fallback succeeded"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
        })

    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document("https://primary.example/v1") | {"max_retries": 0})
    fallback = store.save_provider(user, provider_document("https://fallback.example/v1") | {"max_retries": 0})
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {
            "provider_id": primary["provider_id"], "model": "primary-model", "max_output_tokens": 101,
            "fallbacks": [{
                "provider_id": fallback["provider_id"], "model": "fallback-model", "max_output_tokens": 202,
            }],
        }},
    })
    gateway = ModelGateway(transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)})

    result = await ModelOperations(store, gateway).generate(
        user,
        ModelRequest(
            role_task=RoleTask.GM_ANSWER,
            messages=(ChatMessage("user", "question"),),
            trace_context=TraceContext(request_id="http-root", parent_trace="chat-parent"),
        ),
    )

    assert result.normalized_output == "fallback succeeded"
    assert [(host, payload["model"], payload["max_tokens"]) for host, payload in sent] == [
        ("primary.example", "primary-model", 101),
        ("fallback.example", "fallback-model", 202),
    ]
    traces = {trace["request_id"]: trace for trace in store.list_calls(user)}
    assert set(traces) == {"http-root", result.call_trace.request_id}
    assert traces["http-root"]["provider_id"] == primary["provider_id"]
    assert traces["http-root"]["error_code"] == ProviderErrorCode.SERVER.value
    assert traces["http-root"]["attempts"][0]["status_code"] == 503
    assert traces[result.call_trace.request_id]["provider_id"] == fallback["provider_id"]
    assert traces[result.call_trace.request_id]["parent_trace"] == "chat-parent"
    assert traces[result.call_trace.request_id]["reported_model"] == "fallback-reported"
    assert traces[result.call_trace.request_id]["usage"]["total_tokens"] == 13


@pytest.mark.asyncio
async def test_ordered_fallback_preserves_request_profile_correlation_and_call_traces(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document("http://127.0.0.1:9101/v1"))
    fallback = store.save_provider(user, provider_document("http://127.0.0.1:9102/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {
            "provider_id": primary["provider_id"], "model": "primary-model", "max_output_tokens": 111,
            "fallbacks": [{
                "provider_id": fallback["provider_id"], "model": "fallback-model", "max_output_tokens": 222,
            }],
        }},
    })
    gateway = _RecordingGateway({
        primary["provider_id"]: ProviderError(
            ProviderErrorCode.NETWORK,
            "Connection closed before response",
            retryable=False,
            transport_failure_kind=TransportFailureKind.REMOTE_PROTOCOL,
            possibly_billed=True,
        ),
    })
    operations = ModelOperations(store, gateway)
    original = TraceContext(
        request_id="root-request", parent_trace="existing-parent", world_id="world",
        branch_id="branch", job_id="job", correlation_id="chat-session",
    )
    request = ModelRequest(
        role_task=RoleTask.GM_ANSWER,
        messages=(ChatMessage("user", "private question"),),
        profile=GenerationProfile(SpeedProfile.PATIENT, DepthProfile.EXHAUSTIVE, 17),
        trace_context=original,
    )

    result = await operations.generate(user, request)

    assert result.normalized_output == "safe answer"
    assert [config.provider_id for config, _ in gateway.calls] == [primary["provider_id"], fallback["provider_id"]]
    first_request, second_request = (entry[1] for entry in gateway.calls)
    assert (first_request.model, first_request.profile.max_output_tokens) == ("primary-model", 111)
    assert (second_request.model, second_request.profile.max_output_tokens) == ("fallback-model", 222)
    assert all(item.profile.speed is SpeedProfile.PATIENT for _, item in gateway.calls)
    assert all(item.profile.depth is DepthProfile.EXHAUSTIVE for _, item in gateway.calls)
    assert first_request.trace_context.request_id == "root-request"
    assert first_request.trace_context.parent_trace == "existing-parent"
    assert second_request.trace_context.request_id != first_request.trace_context.request_id
    assert second_request.trace_context.parent_trace == "existing-parent"
    assert second_request.trace_context.world_id == "world"
    assert second_request.trace_context.branch_id == "branch"
    assert second_request.trace_context.job_id == "job"
    assert second_request.trace_context.correlation_id == "chat-session"

    traces = {trace["request_id"]: trace for trace in store.list_calls(user)}
    assert set(traces) == {first_request.trace_context.request_id, second_request.trace_context.request_id}
    assert traces["root-request"]["provider_id"] == primary["provider_id"]
    assert traces["root-request"]["error_code"] == ProviderErrorCode.NETWORK.value
    assert traces["root-request"]["transport_failure_kind"] == TransportFailureKind.REMOTE_PROTOCOL.value
    assert traces["root-request"]["attempts"][0]["possibly_billed"] is True
    assert traces[second_request.trace_context.request_id]["provider_id"] == fallback["provider_id"]
    assert traces[second_request.trace_context.request_id]["end_reason"] == "completed"


@pytest.mark.asyncio
async def test_fallback_request_links_to_original_when_caller_has_no_parent(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document("http://127.0.0.1:9111/v1"))
    fallback = store.save_provider(user, provider_document("http://127.0.0.1:9112/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {
            "provider_id": primary["provider_id"],
            "fallbacks": [{"provider_id": fallback["provider_id"]}],
        }},
    })
    gateway = _RecordingGateway({
        primary["provider_id"]: ProviderError(ProviderErrorCode.SERVER, "temporary server failure", retryable=True),
    })
    request = ModelRequest(
        role_task=RoleTask.GM_ANSWER,
        messages=(ChatMessage("user", "question"),),
        trace_context=TraceContext(request_id="initial-without-parent"),
    )

    await ModelOperations(store, gateway).generate(user, request)

    first, second = (entry[1].trace_context for entry in gateway.calls)
    assert first.request_id == "initial-without-parent" and first.parent_trace is None
    assert second.request_id != first.request_id
    assert second.parent_trace == first.request_id


@pytest.mark.asyncio
async def test_explicit_npc_plan_review_route_and_fallback_keep_review_role(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    decision = store.save_provider(user, provider_document("http://127.0.0.1:9151/v1"))
    reviewer = store.save_provider(user, provider_document("http://127.0.0.1:9152/v1"))
    reviewer_fallback = store.save_provider(user, provider_document("http://127.0.0.1:9153/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {
            RoleTask.NPC_DECISION.value: {"provider_id": decision["provider_id"], "model": "decision-model"},
            RoleTask.NPC_PLAN_REVIEW.value: {
                "provider_id": reviewer["provider_id"], "model": "review-model",
                "fallbacks": [{"provider_id": reviewer_fallback["provider_id"], "model": "review-fallback"}],
            },
        },
    })
    gateway = _RecordingGateway({
        reviewer["provider_id"]: ProviderError(ProviderErrorCode.SERVER, "temporary failure", retryable=True),
    })

    await ModelOperations(store, gateway).generate(user, _npc_plan_review_request())

    assert [config.provider_id for config, _ in gateway.calls] == [
        reviewer["provider_id"], reviewer_fallback["provider_id"],
    ]
    assert all(request.role_task is RoleTask.NPC_PLAN_REVIEW for _, request in gateway.calls)
    traces = store.list_calls(user)
    assert {trace["role_task"] for trace in traces} == {RoleTask.NPC_PLAN_REVIEW.value}


@pytest.mark.asyncio
async def test_legacy_npc_plan_review_inherits_decision_route_without_settings_write(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    decision = store.save_provider(user, provider_document("http://127.0.0.1:9161/v1"))
    fallback = store.save_provider(user, provider_document("http://127.0.0.1:9162/v1"))
    settings = {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {RoleTask.NPC_DECISION.value: {
            "provider_id": decision["provider_id"],
            "fallbacks": [{"provider_id": fallback["provider_id"]}],
        }},
    }
    store.save_settings(user, settings)
    settings_before = store.settings(user)
    gateway = _RecordingGateway({
        decision["provider_id"]: ProviderError(ProviderErrorCode.SERVER, "temporary failure", retryable=True),
    })

    await ModelOperations(store, gateway).generate(user, _npc_plan_review_request())

    assert [config.provider_id for config, _ in gateway.calls] == [decision["provider_id"], fallback["provider_id"]]
    assert all(request.role_task is RoleTask.NPC_PLAN_REVIEW for _, request in gateway.calls)
    assert store.settings(user) == settings_before
    assert {trace["role_task"] for trace in store.list_calls(user)} == {RoleTask.NPC_PLAN_REVIEW.value}


@pytest.mark.asyncio
async def test_npc_plan_review_requires_route_when_both_reviewer_and_decision_are_unset(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    store.save_settings(user, {"speed": "balanced", "depth": "deep", "local_only": False, "routes": {}})
    gateway = _RecordingGateway()

    with pytest.raises(ApplicationFailure) as caught:
        await ModelOperations(store, gateway).generate(user, _npc_plan_review_request())

    assert caught.value.code == "MODEL_ROUTE_REQUIRED"
    assert gateway.calls == []
    assert store.list_calls(user) == []


@pytest.mark.asyncio
async def test_inherited_npc_plan_review_route_obeys_local_only_before_scheduler(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    cloud = store.save_provider(user, provider_document("https://cloud.example/v1"))
    local = store.save_provider(user, provider_document("http://127.0.0.1:9172/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": True,
        "routes": {RoleTask.NPC_DECISION.value: {
            "provider_id": cloud["provider_id"],
            "fallbacks": [{"provider_id": local["provider_id"]}],
        }},
    })
    gateway = _RecordingGateway()
    scheduler = _RecordingScheduler()

    await ModelOperations(store, gateway, scheduler=scheduler).generate(user, _npc_plan_review_request())

    assert [config.provider_id for config, _ in gateway.calls] == [local["provider_id"]]
    assert scheduler.providers == [local["provider_id"]]
    assert gateway.calls[0][1].role_task is RoleTask.NPC_PLAN_REVIEW
    assert gateway.calls[0][1].data_policy is DataPolicy.LOCAL_ONLY
    assert store.list_calls(user)[0]["role_task"] == RoleTask.NPC_PLAN_REVIEW.value


@pytest.mark.asyncio
async def test_npc_plan_review_route_caps_cannot_exceed_request_but_can_reduce_it(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document("http://127.0.0.1:9181/v1"))
    fallback = store.save_provider(user, provider_document("http://127.0.0.1:9182/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {RoleTask.NPC_PLAN_REVIEW.value: {
            "provider_id": primary["provider_id"], "max_output_tokens": 5000,
            "fallbacks": [{"provider_id": fallback["provider_id"], "max_output_tokens": 1024}],
        }},
    })
    gateway = _RecordingGateway({
        primary["provider_id"]: ProviderError(ProviderErrorCode.SERVER, "temporary failure", retryable=True),
    })

    await ModelOperations(store, gateway).generate(user, _npc_plan_review_request(max_output_tokens=3000))

    assert [request.profile.max_output_tokens for _, request in gateway.calls] == [3000, 1024]
    assert all(request.profile.speed is SpeedProfile.PATIENT for _, request in gateway.calls)
    assert all(request.profile.depth is DepthProfile.EXHAUSTIVE for _, request in gateway.calls)


@pytest.mark.asyncio
async def test_only_internal_npc_reflection_memory_summary_schema_clamps_route_cap(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    provider = store.save_provider(user, provider_document("http://127.0.0.1:9191/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {RoleTask.MEMORY_SUMMARY.value: {
            "provider_id": provider["provider_id"], "max_output_tokens": 1200,
        }},
    })
    gateway = _RecordingGateway()
    operations = ModelOperations(store, gateway)
    reflection_request = ModelRequest(
        role_task=RoleTask.MEMORY_SUMMARY,
        schema_ref="npc_reflection_goal_completion_v1",
        output_schema={"type": "object", "properties": {"outlook": {"enum": ["defer"]}}},
        messages=(ChatMessage("user", "authorized evidence"),),
        profile=GenerationProfile(SpeedProfile.BALANCED, DepthProfile.DEEP, 768),
    )
    generic_request = ModelRequest(
        role_task=RoleTask.MEMORY_SUMMARY,
        schema_ref="ordinary_memory_summary_v1",
        messages=(ChatMessage("user", "ordinary summary"),),
        profile=GenerationProfile(SpeedProfile.BALANCED, DepthProfile.DEEP, 128),
    )

    await operations.generate(user, reflection_request)
    await operations.generate(user, generic_request)

    assert [request.profile.max_output_tokens for _, request in gateway.calls] == [768, 1200]
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {RoleTask.MEMORY_SUMMARY.value: {
            "provider_id": provider["provider_id"], "max_output_tokens": 256,
        }},
    })
    await operations.generate(user, reflection_request)
    assert gateway.calls[2][1].profile.max_output_tokens == 256


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "retryable"),
    [
        (ProviderErrorCode.NETWORK, True),
        (ProviderErrorCode.TIMEOUT, True),
        (ProviderErrorCode.RATE_LIMITED, True),
        (ProviderErrorCode.SERVER, True),
        (ProviderErrorCode.UNAVAILABLE, False),
    ],
)
async def test_retryable_provider_error_classes_advance_in_configured_order(tmp_path, code, retryable):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document("http://127.0.0.1:9113/v1"))
    fallback = store.save_provider(user, provider_document("http://127.0.0.1:9114/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {
            "provider_id": primary["provider_id"],
            "fallbacks": [{"provider_id": fallback["provider_id"]}],
        }},
    })
    gateway = _RecordingGateway({primary["provider_id"]: ProviderError(code, "temporary failure", retryable=retryable)})

    result = await ModelOperations(store, gateway).generate(
        user, ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "question"),)),
    )

    assert result.normalized_output == "safe answer"
    assert [config.provider_id for config, _ in gateway.calls] == [primary["provider_id"], fallback["provider_id"]]
    assert len(store.list_calls(user)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "retryable", "transport_kind"),
    [
        (ProviderErrorCode.NETWORK, False, TransportFailureKind.REQUEST),
        (ProviderErrorCode.AUTHENTICATION, False, None),
        (ProviderErrorCode.CLIENT, False, None),
        (ProviderErrorCode.SECRET, False, None),
        (ProviderErrorCode.INVALID_OUTPUT, False, None),
        (ProviderErrorCode.TRUNCATED, False, None),
        (ProviderErrorCode.UNSUPPORTED_CAPABILITY, False, None),
    ],
)
async def test_hard_failures_do_not_advance_to_fallback(tmp_path, code, retryable, transport_kind):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document("http://127.0.0.1:9121/v1"))
    fallback = store.save_provider(user, provider_document("http://127.0.0.1:9122/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {
            "provider_id": primary["provider_id"],
            "fallbacks": [{"provider_id": fallback["provider_id"]}],
        }},
    })
    gateway = _RecordingGateway({primary["provider_id"]: ProviderError(
        code, "configured primary failure", retryable=retryable, transport_failure_kind=transport_kind,
    )})

    with pytest.raises(ProviderError) as caught:
        await ModelOperations(store, gateway).generate(
            user, ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "question"),)),
        )

    assert caught.value.code is code
    assert [config.provider_id for config, _ in gateway.calls] == [primary["provider_id"]]
    assert len(store.list_calls(user)) == 1


@pytest.mark.asyncio
async def test_local_only_filters_cloud_primary_before_scheduler_and_uses_local_fallback(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    cloud = store.save_provider(user, provider_document("https://cloud.example/v1"))
    local = store.save_provider(user, provider_document("http://127.0.0.1:9132/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": True,
        "routes": {"gm_answer": {
            "provider_id": cloud["provider_id"],
            "fallbacks": [{"provider_id": local["provider_id"]}],
        }},
    })
    gateway = _RecordingGateway()
    scheduler = _RecordingScheduler()

    await ModelOperations(store, gateway, scheduler=scheduler).generate(
        user, ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "question"),)),
    )

    assert [config.provider_id for config, _ in gateway.calls] == [local["provider_id"]]
    assert scheduler.providers == [local["provider_id"]]
    assert gateway.calls[0][1].data_policy is DataPolicy.LOCAL_ONLY
    assert [trace["provider_id"] for trace in store.list_calls(user)] == [local["provider_id"]]


@pytest.mark.asyncio
async def test_disabled_saved_primary_is_skipped_only_when_enabled_fallback_exists(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document("http://127.0.0.1:9141/v1"))
    fallback = store.save_provider(user, provider_document("http://127.0.0.1:9142/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {
            "provider_id": primary["provider_id"],
            "fallbacks": [{"provider_id": fallback["provider_id"]}],
        }},
    })
    store.save_provider(user, provider_document("http://127.0.0.1:9141/v1") | {"enabled": False}, primary["provider_id"])
    gateway = _RecordingGateway()

    await ModelOperations(store, gateway).generate(
        user, ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "question"),)),
    )

    assert [config.provider_id for config, _ in gateway.calls] == [fallback["provider_id"]]

    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {"provider_id": fallback["provider_id"]}},
    })
    store.save_provider(user, provider_document("http://127.0.0.1:9142/v1") | {"enabled": False}, fallback["provider_id"])
    with pytest.raises(ApplicationFailure) as caught:
        await ModelOperations(store, _RecordingGateway()).generate(
            user, ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "question"),)),
        )
    assert caught.value.code == "PROVIDER_DISABLED"


@pytest.mark.asyncio
async def test_deleted_saved_primary_is_skipped_when_enabled_fallback_exists_and_preserved_for_single_route(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document("http://127.0.0.1:9143/v1"))
    fallback = store.save_provider(user, provider_document("http://127.0.0.1:9144/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {
            "provider_id": primary["provider_id"],
            "fallbacks": [{"provider_id": fallback["provider_id"]}],
        }},
    })
    with store.connect() as db:
        db.execute(
            "DELETE FROM providers WHERE tenant=? AND principal=? AND id=?",
            (*store.identity(user), primary["provider_id"]),
        )
    gateway = _RecordingGateway()

    await ModelOperations(store, gateway).generate(
        user, ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "question"),)),
    )

    assert [config.provider_id for config, _ in gateway.calls] == [fallback["provider_id"]]

    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {"provider_id": fallback["provider_id"]}},
    })
    with store.connect() as db:
        db.execute(
            "DELETE FROM providers WHERE tenant=? AND principal=? AND id=?",
            (*store.identity(user), fallback["provider_id"]),
        )
    with pytest.raises(NotFound):
        await ModelOperations(store, _RecordingGateway()).generate(
            user, ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "question"),)),
        )


@pytest.mark.asyncio
async def test_cancellation_never_advances_to_fallback(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document("http://127.0.0.1:9151/v1"))
    fallback = store.save_provider(user, provider_document("http://127.0.0.1:9152/v1"))
    store.save_settings(user, {
        "speed": "balanced", "depth": "deep", "local_only": False,
        "routes": {"gm_answer": {
            "provider_id": primary["provider_id"],
            "fallbacks": [{"provider_id": fallback["provider_id"]}],
        }},
    })
    gateway = _RecordingGateway({primary["provider_id"]: asyncio.CancelledError()})

    with pytest.raises(asyncio.CancelledError):
        await ModelOperations(store, gateway).generate(
            user, ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "question"),)),
        )

    assert [config.provider_id for config, _ in gateway.calls] == [primary["provider_id"]]


def test_configuration_persists_and_is_account_scoped(tmp_path):
    path = tmp_path / "ops.db"
    store, user = OperationsStore(path), scope()
    provider = store.save_provider(user, provider_document())
    settings = {"speed": "fast", "depth": "deep", "local_only": True,
                "routes": {"gm_answer": {"provider_id": provider["provider_id"], "model": "fixture"}}}
    store.save_settings(user, settings)
    reopened = OperationsStore(path)
    assert reopened.settings(user) == settings | {
        "cloud_allowed": False,
        "budget": {"mode": "unlimited", "amount": None, "currency": None},
        "revision": 1,
    }
    assert reopened.provider(user, provider["provider_id"])["name"] == "Test endpoint"
    another_user = AccessScope(tenant_id=user.tenant_id, user_id=uuid4())
    assert reopened.list_providers(another_user) == []
    assert reopened.settings(another_user)["routes"] == {}
    assert reopened.settings(another_user)["revision"] == 0
    with pytest.raises(ValueError):
        store.save_provider(user, provider_document("http://remote.example/v1"))


def test_settings_compare_and_swap_serializes_concurrent_writers_on_legacy_row(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    initial = {"speed": "balanced", "depth": "deep", "local_only": False, "routes": {}}
    with store.connect() as db:
        db.execute("INSERT INTO preferences VALUES(?,?,?)", (*store.identity(user), json.dumps(initial)))
    assert store.settings(user) == initial | {
        "local_only": True,
        "cloud_allowed": False,
        "budget": {"mode": "unlimited", "amount": None, "currency": None},
        "revision": 0,
    }

    def save(patch):
        try:
            return store.save_settings(user, patch, expected_revision=0)
        except ApplicationFailure as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, [{"local_only": True}, {"speed": "fast"}]))
    assert results.count("SETTINGS_STALE") == 1
    assert next(result for result in results if isinstance(result, dict)) == store.settings(user)
    assert store.settings(user)["revision"] == 1


def test_http_settings_refresh_and_reapply_only_the_stale_tabs_intent(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    operations = ModelOperations(store, ModelGateway())
    session = LocalSession(str(user.user_id), str(user.tenant_id), frozenset({"http://testserver"}))
    app = create_app(None, session, operations=operations)
    with TestClient(app) as client:
        client.get("/api/v1/session")
        initial = client.get("/api/v1/settings").json()
        route = {"gm_answer": {"max_output_tokens": 128}}
        updated = client.put("/api/v1/settings", json=initial | {"local_only": True, "routes": route})
        assert updated.status_code == 200
        for stale in [initial, {key: value for key, value in initial.items() if key != "revision"}]:
            response = client.put(
                "/api/v1/settings",
                json=stale | {"speed": "fast", "cloud_allowed": True, "local_only": False},
            )
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "SETTINGS_STALE"
        assert client.get("/api/v1/settings").json() == updated.json()

        updated = client.put("/api/v1/settings", json=updated.json() | {"speed": "fast"})
        assert updated.status_code == 200
        assert updated.json()["speed"] == "fast"
        assert updated.json()["local_only"] is True
        assert updated.json()["routes"] == route
        legacy_field_update = client.put("/api/v1/settings", json={"depth": "exhaustive"})
        assert legacy_field_update.status_code == 200
        assert legacy_field_update.json()["local_only"] is True
        assert legacy_field_update.json()["routes"] == route
        opted_in = client.put("/api/v1/settings", json={"revision": legacy_field_update.json()["revision"], "local_only": False})
        assert opted_in.status_code == 200
        assert opted_in.json()["local_only"] is False


def test_ollama_context_configuration_roundtrips_and_is_provider_specific(tmp_path):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    document = {
        "kind": "ollama", "name": "Local Ollama", "base_url": "http://127.0.0.1:11434",
        "default_model": "qwen3:8b", "enabled": True, "ollama_context_tokens": 16384,
    }

    provider = store.save_provider(user, document)
    assert provider["ollama_context_tokens"] == 16384
    reopened = OperationsStore(tmp_path / "ops.db")
    assert reopened.provider(user, provider["provider_id"])["ollama_context_tokens"] == 16384
    assert OperationsStore.config(provider).ollama_context_tokens == 16384

    unset = store.save_provider(user, {
        "kind": "ollama", "name": "Default context", "base_url": "http://127.0.0.1:11434",
    })
    assert "ollama_context_tokens" not in unset

    with pytest.raises(ValueError, match="only valid for Ollama"):
        store.save_provider(user, provider_document() | {"ollama_context_tokens": 16384})


@pytest.mark.asyncio
async def test_calls_are_audited_without_prompts_and_locality_blocks_network(tmp_path):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"model": "fixture", "choices": [{"message": {"content": "A safe answer"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 17, "completion_tokens": 4, "total_tokens": 21}})

    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    gateway = ModelGateway(transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)})
    operations = ModelOperations(store, gateway)
    provider = store.save_provider(user, provider_document("https://cloud.example/v1"))
    settings = {"speed": "balanced", "depth": "deep", "local_only": False,
                "routes": {"gm_answer": {"provider_id": provider["provider_id"]}}}
    store.save_settings(user, settings)
    request = ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "private story text"),))
    result = await operations.generate(user, request)
    assert result.normalized_output == "A safe answer"
    traces = store.list_calls(user)
    assert len(traces) == 1 and traces[0]["usage"]["total_tokens"] == 21
    assert traces[0]["cost"]["amount"] is None
    assert "private story text" not in str(traces)
    assert store.list_calls(scope()) == []
    store.save_settings(user, settings | {"local_only": True})
    with pytest.raises(ProviderError):
        await operations.generate(user, ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "second"),)))
    assert len(calls) == 1
    assert len(store.list_calls(user)) == 2


def test_call_pages_are_stable_when_newer_calls_arrive_and_api_returns_next_cursor(tmp_path):
    store, user = OperationsStore(tmp_path / "ops-pages.db"), scope()
    start = datetime(2026, 11, 20, tzinfo=timezone.utc)
    expected = []
    for index in range(101):
        trace = _SyntheticCallTrace(f"call-{index:03}", start + timedelta(seconds=index // 4))
        expected.append(trace)
        store.record_trace(user, trace)
    expected_ids = [item.request_id for item in sorted(expected, key=lambda item: (item.started_at.isoformat(), item.request_id), reverse=True)]

    page = store.list_calls_page(user, limit=17)
    paged_ids = [item["request_id"] for item in page["items"]]
    assert page["has_more"] is True
    assert page["next_cursor"]

    # A new, more recent call sorts before the saved cursor and must not be
    # inserted into later pages or cause an existing row to repeat.
    store.record_trace(user, _SyntheticCallTrace("call-late", start + timedelta(days=1)))
    while page["next_cursor"]:
        page = store.list_calls_page(user, limit=17, cursor=page["next_cursor"])
        paged_ids.extend(item["request_id"] for item in page["items"])

    assert paged_ids == expected_ids
    assert len(paged_ids) == len(set(paged_ids)) == 101
    assert "call-late" not in paged_ids
    assert store.list_calls_page(scope(), limit=17)["items"] == []
    with pytest.raises(ValueError, match="Invalid call cursor"):
        store.list_calls_page(user, cursor="not-a-cursor")

    session = LocalSession(str(user.user_id), str(user.tenant_id), frozenset({"http://testserver"}))
    operations = ModelOperations(store, _RecordingGateway())
    with TestClient(create_app(None, session, operations=operations)) as client:
        client.get("/api/v1/session")
        response = client.get("/api/v1/operations/calls?limit=3")
        assert response.status_code == 200
        body = response.json()
        assert len(body["items"]) == 3
        assert body["has_more"] is True
        next_page = client.get("/api/v1/operations/calls", params={"limit": 3, "cursor": body["next_cursor"]})
        assert next_page.status_code == 200
        next_body = next_page.json()
        assert len(next_body["items"]) == 3
        assert not ({item["request_id"] for item in body["items"]} & {item["request_id"] for item in next_body["items"]})
        assert client.get("/api/v1/operations/calls", params={"cursor": "bad"}).status_code == 422


def test_local_policy_blocks_remote_catalogue_probe_and_generation_at_transport(tmp_path):
    outbound = []

    def handle(request):
        outbound.append((request.url.host, request.url.path, request.method, bool(request.content)))
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "fixture"}]})
        return httpx.Response(200, json={
            "model": "fixture", "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
        })

    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    local = store.save_provider(user, provider_document())
    remote = store.save_provider(user, provider_document("https://cloud.example/v1"))
    gateway = ModelGateway(transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)})
    operations = ModelOperations(store, gateway)
    session = LocalSession(str(user.user_id), str(user.tenant_id), frozenset({"http://testserver"}))
    with TestClient(create_app(None, session, operations=operations)) as client:
        client.get("/api/v1/session")
        providers = client.get("/api/v1/providers").json()["items"]
        assert {item["provider_id"]: item["is_local_endpoint"] for item in providers} == {
            local["provider_id"]: True, remote["provider_id"]: False,
        }
        initial = client.get("/api/v1/settings").json()
        routes = {"gm_answer": {
            "provider_id": remote["provider_id"], "fallbacks": [{"provider_id": local["provider_id"]}],
        }}
        local_mode = client.put("/api/v1/settings", json=initial | {"local_only": True, "routes": routes}).json()
        for endpoint, method in [
            ("/api/v1/models?provider_id=" + remote["provider_id"], client.get),
            (f"/api/v1/providers/{remote['provider_id']}/probe", client.post),
        ]:
            response = method(endpoint)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "MODEL_LOCAL_ONLY"
        assert outbound == []
        assert client.post(f"/api/v1/providers/{local['provider_id']}/probe").status_code == 200
        request = ModelRequest(role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "fixture input"),))
        assert asyncio.run(operations.generate(user, request)).normalized_output == "answer"
        assert outbound == [
            ("127.0.0.1", "/v1/models", "GET", False),
            ("127.0.0.1", "/v1/chat/completions", "POST", True),
        ]
        assert client.put(
            "/api/v1/settings", json=local_mode | {"cloud_allowed": True, "local_only": False},
        ).status_code == 200
        assert client.get("/api/v1/models", params={"provider_id": remote["provider_id"]}).status_code == 200
        assert outbound[-1] == ("cloud.example", "/v1/models", "GET", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("primary_url", ["https://primary.example/v1", "http://127.0.0.1:9999/v1"])
async def test_enabling_local_policy_during_call_blocks_next_cloud_attempt(tmp_path, primary_url):
    store, user = OperationsStore(tmp_path / "ops.db"), scope()
    primary = store.save_provider(user, provider_document(primary_url) | {"max_retries": 1})
    fallback = store.save_provider(user, provider_document("https://fallback.example/v1"))
    routes = {"gm_answer": {
        "provider_id": primary["provider_id"], "fallbacks": [{"provider_id": fallback["provider_id"]}],
    }}
    store.save_settings(user, {"routes": routes, "cloud_allowed": True})
    outbound_hosts = []

    async def handle(request):
        outbound_hosts.append(request.url.host)
        store.save_settings(user, {"local_only": True})
        return httpx.Response(503, json={"error": "temporarily unavailable"})

    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        sleeper=lambda _: asyncio.sleep(0),
    )
    operations = ModelOperations(store, gateway)
    with pytest.raises(ProviderError) as raised:
        await operations.generate(user, ModelRequest(
            role_task=RoleTask.GM_ANSWER, messages=(ChatMessage("user", "fixture input"),),
        ))
    assert raised.value.code is ProviderErrorCode.UNAVAILABLE
    assert raised.value.call_trace.data_policy is DataPolicy.LOCAL_ONLY
    assert outbound_hosts == (["primary.example"] if primary_url.startswith("https:") else ["127.0.0.1"] * 2)


def test_http_configuration_rejects_secret_values_and_unknown_roles(tmp_path):
    user = scope()
    operations = ModelOperations(OperationsStore(tmp_path / "ops.db"), ModelGateway())
    session = LocalSession(str(user.user_id), str(user.tenant_id), frozenset({"http://testserver"}))
    # These routes do not use world services. World API behavior is independently
    # covered by real repository integration tests.
    with TestClient(create_app(None, session, operations=operations)) as client:
        client.get("/api/v1/session")
        body = provider_document() | {"secret_ref": "literal-secret-value"}
        response = client.post("/api/v1/providers", json=body)
        assert response.status_code == 422 and "literal-secret-value" not in response.text
        response = client.post("/api/v1/providers", json=provider_document() | {"secret_ref": "os:stale-provider-reference"})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "PROVIDER_CREDENTIAL_REFERENCE_CONFLICT"
        response = client.post("/api/v1/providers", json=provider_document() | {"secret_ref": "env:TEST_MODEL_KEY"})
        assert response.status_code == 201
        assert response.json()["secret_ref"] == "env:TEST_MODEL_KEY"
        ollama = client.post("/api/v1/providers", json={
            "kind": "ollama", "name": "Local Ollama", "base_url": "http://127.0.0.1:11434",
            "ollama_context_tokens": 16384,
        })
        assert ollama.status_code == 201
        assert ollama.json()["ollama_context_tokens"] == 16384
        invalid_context = client.post("/api/v1/providers", json=provider_document() | {"ollama_context_tokens": 16384})
        assert invalid_context.status_code == 422
        for value in (0, -1, 2_147_483_648, 8192.0, "8192", True):
            invalid_context = client.post("/api/v1/providers", json={
                "kind": "ollama", "name": "Bad context", "base_url": "http://127.0.0.1:11434",
                "ollama_context_tokens": value,
            })
            assert invalid_context.status_code == 422
        response = client.put("/api/v1/settings", json={"routes": {"typo_role": {}}})
        assert response.status_code == 422
        assert client.get("/api/v1/settings").json()["routes"] == {}


@pytest.mark.asyncio
async def test_strict_budget_atomic_reservation_blocks_second_concurrent_send(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()
    outbound = []

    async def handle(request):
        outbound.append(request.url.host)
        entered.set()
        await release.wait()
        return httpx.Response(200, json={
            "id": "budget-call", "model": "fixture",
            "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11,
                "prompt_tokens_details": {"cached_tokens": 0},
            },
        })

    store, user = OperationsStore(tmp_path / "budget.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    price = _fixture_price(provider["provider_id"])
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_versions={(provider["provider_id"], "fixture"): price},
    )
    quote = gateway.reservation_estimate(store.config(provider), _budget_request("quote"))
    assert quote.amount is not None
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": format(quote.amount, "f"), "currency": "USD",
    })
    operations = ModelOperations(store, gateway)

    first = asyncio.create_task(operations.generate(user, _budget_request("first-request")))
    await asyncio.wait_for(entered.wait(), timeout=2)
    with pytest.raises(ApplicationFailure) as blocked:
        await operations.generate(user, _budget_request("second-request"))
    assert blocked.value.code == "MODEL_BUDGET_EXCEEDED"
    release.set()
    result = await first

    assert result.normalized_output == "answer"
    assert outbound == ["cloud.example"]
    rows = store.list_attempts_page(user)["items"]
    by_request = {row["request_id"]: row for row in rows}
    assert by_request["second-request"]["status"] == "not_sent"
    assert by_request["second-request"]["blocked_reason"] == "MODEL_BUDGET_EXCEEDED"
    assert by_request["first-request"]["reservation_state"] == "settled"
    budget = store.budget_usage(user)
    assert Decimal(budget["spent"]) == result.cost.amount
    assert Decimal(budget["reserved"]) == 0


@pytest.mark.asyncio
async def test_dynamic_price_is_rechecked_after_sqlite_wait_before_strict_reservation(tmp_path):
    lock_acquired, release_lock = Event(), Event()
    outbound = []
    price_checks = []
    store, user = OperationsStore(tmp_path / "price-boundary-lock.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    switch_at = datetime.now(timezone.utc) + timedelta(days=1)

    def resolve_price(config, model, attempt_start):
        price_checks.append(attempt_start)
        if attempt_start < switch_at:
            return PriceVersion(
                provider_id=config.provider_id, model_id=model, currency="USD",
                source_url="https://prices.example/fixture-usd", effective_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
                input_per_million=Decimal("1000"), cached_input_per_million=Decimal("1000"),
                output_per_million=Decimal("1000"),
            )
        return PriceVersion(
            provider_id=config.provider_id, model_id=model, currency="CNY",
            source_url="https://prices.example/fixture-cny", effective_from=switch_at,
            input_per_million=Decimal("1000"), cached_input_per_million=Decimal("1000"),
            output_per_million=Decimal("1000"),
        )

    def handle(request):
        outbound.append(request.url.host)
        return httpx.Response(200, json={
            "id": "price-boundary", "model": "fixture",
            "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_resolver=resolve_price,
    )
    config = store.config(provider)
    initial_quote = gateway.reservation_estimate(config, _budget_request("price-boundary-quote"), at=switch_at - timedelta(seconds=1))
    assert initial_quote.currency == "USD"
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": "1000", "currency": "USD",
    })

    def hold_writer():
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            lock_acquired.set()
            release_lock.wait(2)

    holder = Thread(target=hold_writer, daemon=True)
    holder.start()
    assert lock_acquired.wait(2)
    switch_at = datetime.now(timezone.utc) + timedelta(milliseconds=35)
    Timer(0.08, release_lock.set).start()
    operations = ModelOperations(store, gateway)
    with pytest.raises(ApplicationFailure) as blocked:
        await operations.generate(user, _budget_request("price-boundary-request"))
    holder.join(timeout=2)

    assert blocked.value.code == "MODEL_BUDGET_CURRENCY_MISMATCH"
    assert len(price_checks) >= 3  # explicit baseline quote plus pre-lock and in-lock estimates
    assert price_checks[-1] >= switch_at
    assert outbound == []
    row, = store.list_attempts_page(user)["items"]
    assert row["status"] == "not_sent"
    assert row["blocked_reason"] == "MODEL_BUDGET_CURRENCY_MISMATCH"
    assert row["cost"]["currency"] == "CNY"
    assert row["reservation_state"] == "none"
    assert Decimal(store.budget_usage(user)["reserved"]) == 0


@pytest.mark.asyncio
async def test_strict_budget_blocks_unpriced_remote_attempt_before_transport(tmp_path):
    outbound = []

    def handle(request):
        outbound.append(request.url.host)
        return httpx.Response(200, json={})

    store, user = OperationsStore(tmp_path / "unpriced.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    _configure_cloud_route(store, user, provider, budget={"mode": "strict", "amount": "1", "currency": "USD"})
    operations = ModelOperations(
        store, ModelGateway(transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)}),
    )

    with pytest.raises(ApplicationFailure) as blocked:
        await operations.generate(user, _budget_request("unpriced-request"))

    assert blocked.value.code == "MODEL_BUDGET_UNPRICEABLE"
    assert outbound == []
    row = store.list_attempts_page(user)["items"][0]
    assert row["status"] == "not_sent"
    assert row["possibly_billed"] is False


def test_in_flight_reservation_cannot_be_reconciled_or_reused(tmp_path):
    store, user = OperationsStore(tmp_path / "in-flight-budget.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1"))
    gateway = ModelGateway(price_versions={(provider["provider_id"], "fixture"): _fixture_price(provider["provider_id"])})
    request = _budget_request("in-flight")
    quote = gateway.reservation_estimate(store.config(provider), request)
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": format(quote.amount, "f"), "currency": "USD",
    })
    first_id = str(uuid4())
    store.reserve_attempt(
        user, store.config(provider), request, attempt_id=first_id,
        attempt_number=1, route_reason="primary", quote=quote,
    )

    row = store.list_attempts_page(user)["items"][0]
    assert row["reconciliation_eligibility"] == {
        "eligible": False, "reason": "attempt_in_flight", "message": "供应商请求仍在进行，完成或过期后才能核销。",
    }
    with pytest.raises(Conflict):
        store.reconcile_attempt(user, first_id, billed=False)
    with pytest.raises(NotFound):
        store.reconcile_attempt(scope(), first_id, billed=False)
    assert Decimal(store.budget_usage(user)["reserved"]) == quote.amount

    with pytest.raises(ApplicationFailure) as blocked:
        store.reserve_attempt(
            user, store.config(provider), request, attempt_id=str(uuid4()),
            attempt_number=1, route_reason="primary", quote=quote,
        )
    assert blocked.value.code == "MODEL_BUDGET_EXCEEDED"
    rows = store.list_attempts_page(user)["items"]
    assert len(rows) == 2
    blocked_row = next(item for item in rows if item["attempt_id"] != first_id)
    assert blocked_row["status"] == "not_sent"
    assert blocked_row["possibly_billed"] is False


@pytest.mark.asyncio
async def test_unknown_provider_fee_keeps_budget_hold_until_user_reconciles(tmp_path):
    outbound = []

    async def handle(request):
        outbound.append(request.url.host)
        raise httpx.ReadTimeout("response was lost after send", request=request)

    store, user = OperationsStore(tmp_path / "unknown-fee.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    price = _fixture_price(provider["provider_id"])
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_versions={(provider["provider_id"], "fixture"): price},
    )
    quote = gateway.reservation_estimate(store.config(provider), _budget_request("quote"))
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": format(quote.amount, "f"), "currency": "USD",
    })
    operations = ModelOperations(store, gateway)

    with pytest.raises(ProviderError):
        await operations.generate(user, _budget_request("unknown-fee-request"))

    row = store.list_attempts_page(user)["items"][0]
    assert row["status"] == "unknown"
    assert row["possibly_billed"] is True
    assert row["reservation_state"] == "unknown"
    assert Decimal(store.budget_usage(user)["reserved"]) == quote.amount
    reconciled = store.reconcile_attempt(user, row["attempt_id"], billed=False)
    assert reconciled["reservation_state"] == "released"
    assert reconciled["reconciliation"]["source"] == "user_confirmed"
    assert Decimal(store.budget_usage(user)["reserved"]) == 0
    assert outbound == ["cloud.example"]


@pytest.mark.asyncio
async def test_deadline_expiring_in_reservation_releases_hold_without_provider_send(tmp_path):
    outbound = []
    store, user = OperationsStore(tmp_path / "expired-during-reserve.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    price = _fixture_price(provider["provider_id"])
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(
            lambda request: (outbound.append(request.url.host), httpx.Response(200, json={}))[1],
        )},
        price_versions={(provider["provider_id"], "fixture"): price},
    )
    request = replace(_budget_request("expired-during-reserve"), timeout_policy=TimeoutPolicy(deadline_seconds=0.01))
    quote = gateway.reservation_estimate(store.config(provider), request)
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": format(quote.amount, "f"), "currency": "USD",
    })
    reserve = store.reserve_attempt

    def delayed_reserve(*args, **kwargs):
        reserve(*args, **kwargs)
        time.sleep(0.04)

    store.reserve_attempt = delayed_reserve
    with pytest.raises(ProviderError) as error:
        await ModelOperations(store, gateway).generate(user, request)

    row = store.list_attempts_page(user)["items"][0]
    assert error.value.code is ProviderErrorCode.TIMEOUT
    assert outbound == []
    assert row["status"] == "not_sent"
    assert row["possibly_billed"] is False
    assert row["error_code"] == ProviderErrorCode.TIMEOUT.value
    assert row["not_sent_reason"] == "absolute_request_deadline_elapsed_during_budget_reservation"
    assert row["reservation_state"] == "released"
    assert row["reconciliation_eligibility"]["eligible"] is False
    assert Decimal(store.budget_usage(user)["reserved"]) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("known_price", "has_usage"), [(False, True), (True, False)])
async def test_successful_unknown_cost_remains_reconcilable_and_currency_blocked(tmp_path, known_price, has_usage):
    outbound = []

    def handle(request):
        outbound.append(request.url.host)
        payload = {
            "id": "completed-unknown-cost", "model": "fixture",
            "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
        }
        if has_usage:
            payload["usage"] = {"prompt_tokens": 6, "completion_tokens": 2, "total_tokens": 8}
        return httpx.Response(200, json=payload)

    store, user = OperationsStore(tmp_path / f"completed-unknown-{known_price}-{has_usage}.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    prices = {(provider["provider_id"], "fixture"): _fixture_price(provider["provider_id"])} if known_price else None
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_versions=prices,
    )
    request = _budget_request("completed-unknown-cost")
    _configure_cloud_route(store, user, provider)

    result = await ModelOperations(store, gateway).generate(user, request)
    row = store.list_attempts_page(user)["items"][0]
    assert result.cost.state is CostState.UNKNOWN
    assert row["status"] == "completed"
    assert row["reservation_state"] == "unknown"
    assert row["reconciliation_eligibility"]["eligible"] is True
    assert outbound == ["cloud.example"]

    store.save_settings(user, {"budget": {"mode": "strict", "amount": "1", "currency": "USD"}})
    mismatch = store.reconcile_attempt(user, row["attempt_id"], billed=True, amount="0.07", currency="EUR")
    assert mismatch["reservation_state"] == "unknown"
    assert mismatch["reconciliation_eligibility"]["eligible"] is True
    assert store.budget_usage(user)["remaining"] == "0"

    settled = store.reconcile_attempt(user, row["attempt_id"], billed=True, amount="0.04", currency="USD")
    assert settled["reservation_state"] == "settled"
    assert settled["reconciliation_eligibility"]["eligible"] is False
    assert Decimal(store.budget_usage(user)["spent"]) == Decimal("0.04")
    assert Decimal(store.budget_usage(user)["reserved"]) == 0
    with pytest.raises(Conflict):
        store.reconcile_attempt(user, row["attempt_id"], billed=False)


@pytest.mark.asyncio
async def test_retry_physical_attempts_have_distinct_append_only_ledger_rows(tmp_path):
    sent = []

    def handle(request):
        sent.append(request.url.host)
        if len(sent) == 1:
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        return httpx.Response(200, json={
            "id": "retry-call", "model": "fixture",
            "choices": [{"message": {"content": "recovered"}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11,
                "prompt_tokens_details": {"cached_tokens": 0},
            },
        })

    store, user = OperationsStore(tmp_path / "retry-ledger.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 1})
    _configure_cloud_route(store, user, provider)
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)}, sleeper=lambda _: None,
    )

    result = await ModelOperations(store, gateway).generate(user, _budget_request("retry-request"))

    assert result.normalized_output == "recovered"
    rows = store.list_attempts_page(user)["items"]
    assert len(rows) == 2
    assert {row["request_id"] for row in rows} == {"retry-request"}
    assert [row["attempt_number"] for row in sorted(rows, key=lambda row: row["attempt_number"])] == [1, 2]
    assert len({row["attempt_id"] for row in rows}) == 2
    assert all(row["route_reason"] == "primary" for row in rows)
    assert len(sent) == 2


def test_budget_aggregate_migration_backfills_exact_currency_totals_and_indexes(tmp_path):
    path = tmp_path / "budget-aggregate-migration.db"
    store = OperationsStore(path)
    user = scope()
    tenant, principal = store.identity(user)
    rows = [
        (tenant, principal, "spent-usd", "2026-12-01T00:00:00+00:00", "r1", "completed", "settled", None, "0.123456789", "USD", "{}", None, 0),
        (tenant, principal, "held-usd", "2026-12-01T00:00:01+00:00", "r2", "reserved", "held", "0.000000011", None, "USD", "{}", "2099-01-01T00:00:00+00:00", 0),
        (tenant, principal, "unknown-eur", "2026-12-01T00:00:02+00:00", "r3", "unknown", "unknown", "0.2", None, "EUR", "{}", None, 1),
    ]
    with store.connect() as db:
        db.executemany(
            "INSERT INTO model_attempts(tenant,principal,id,started_at,request_id,status,reservation_state,reserved_amount,charged_amount,currency,document,expires_at,unresolved_blocker) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        db.execute("DROP TABLE model_budget_totals")
        db.execute("PRAGMA user_version=7")

    migrated = OperationsStore(path)
    with migrated.connect() as db:
        assert migrated._budget_totals(db, user, "USD") == (Decimal("0.123456789"), Decimal("0.000000011"))
        assert migrated._budget_totals(db, user, "EUR") == (Decimal("0"), Decimal("0.2"))
        expiry_plan = [tuple(row) for row in db.execute(
            "EXPLAIN QUERY PLAN SELECT id,document FROM model_attempts WHERE tenant=? AND principal=? AND status='reserved' AND expires_at IS NOT NULL AND expires_at<=?",
            (tenant, principal, "2026-12-12T00:00:00+00:00"),
        )]
        unknown_plan = [tuple(row) for row in db.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM model_attempts WHERE tenant=? AND principal=? AND reservation_state='unknown' AND (reserved_amount IS NULL OR unresolved_blocker=1)",
            (tenant, principal),
        )]
    assert any("model_attempts_expiry" in str(row) for row in expiry_plan)
    assert any("model_attempts_unpriced_unknown" in str(row) for row in unknown_plan)


def test_expired_pending_attempt_blocks_strict_budget_until_reconciled(tmp_path):
    outbound = []
    store, user = OperationsStore(tmp_path / "expired-attempt.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    price = _fixture_price(provider["provider_id"])
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(
            lambda request: (outbound.append(request.url.host), httpx.Response(200, json={}))[1],
        )},
        price_versions={(provider["provider_id"], "fixture"): price},
    )
    request = _budget_request("interrupted-request")
    quote = gateway.reservation_estimate(store.config(provider), request)
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": format(quote.amount * 2, "f"), "currency": "USD",
    })
    attempt_id = str(uuid4())
    store.reserve_attempt(
        user, store.config(provider), request, attempt_id=attempt_id,
        attempt_number=1, route_reason="primary", quote=quote,
    )
    with store.connect() as db:
        db.execute(
            "UPDATE model_attempts SET expires_at=? WHERE tenant=? AND principal=? AND id=?",
            ("2000-01-01T00:00:00+00:00", *store.identity(user), attempt_id),
        )

    budget = store.budget_usage(user)
    row = next(item for item in store.list_attempts_page(user)["items"] if item["attempt_id"] == attempt_id)
    assert row["status"] == "unknown"
    assert row["reservation_reconciliation_required"] is True
    assert row["reconciliation_eligibility"]["eligible"] is True
    assert budget["unpriced_unknown_attempts"] == 1
    assert Decimal(budget["reserved"]) == quote.amount
    with pytest.raises(ApplicationFailure) as blocked:
        import asyncio
        asyncio.run(ModelOperations(store, gateway).generate(user, _budget_request("after-expiry")))
    assert blocked.value.code == "MODEL_BUDGET_UNRECONCILED"
    assert outbound == []


@pytest.mark.asyncio
async def test_unexpected_reported_alias_cost_is_recorded_and_blocks_strict_sends(tmp_path):
    outbound = []
    effective = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def resolve_price(config, model, _at):
        rates = {
            "fixture": Decimal("0.01"),
            "fixture-expensive-alias": Decimal("1000000"),
        }
        rate = rates.get(model)
        if rate is None:
            return None
        return PriceVersion(
            provider_id=config.provider_id, model_id=model, currency="USD",
            source_url=f"https://prices.example/{model}", effective_from=effective,
            input_per_million=rate, cached_input_per_million=rate, output_per_million=rate,
        )

    def handle(request):
        outbound.append(request.url.host)
        return httpx.Response(200, json={
            "id": "alias-overrun", "model": "fixture-expensive-alias",
            "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11,
                "prompt_tokens_details": {"cached_tokens": 0},
            },
        })

    store, user = OperationsStore(tmp_path / "alias-overrun.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_resolver=resolve_price,
    )
    request = _budget_request("alias-overrun-request")
    quote = gateway.reservation_estimate(store.config(provider), request)
    assert quote.amount is not None
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": format(quote.amount * 2, "f"), "currency": "USD",
    })
    operations = ModelOperations(store, gateway)

    result = await operations.generate(user, request)

    assert result.normalized_output == "answer"
    row = store.list_attempts_page(user)["items"][0]
    assert row["status"] == "completed"
    assert row["reservation_state"] == "unknown"
    assert row["reservation_reconciliation_required"] is True
    assert row["reservation_overrun"]["reason"] == "estimated_cost_exceeded_reservation"
    assert row["reconciliation_eligibility"]["eligible"] is True
    assert Decimal(row["reservation_overrun"]["estimated_amount"]) > quote.amount
    budget = store.budget_usage(user)
    assert budget["unpriced_unknown_attempts"] == 1
    assert budget["remaining"] == "0"
    with pytest.raises(ApplicationFailure) as blocked:
        await operations.generate(user, _budget_request("after-alias-overrun"))
    assert blocked.value.code == "MODEL_BUDGET_UNRECONCILED"
    assert outbound == ["cloud.example"]

@pytest.mark.asyncio
async def test_historical_unlimited_spend_counts_after_strict_mode_is_enabled(tmp_path):
    outbound = []

    def handle(request):
        outbound.append(request.url.host)
        return httpx.Response(200, json={
            "id": f"metered-{len(outbound)}", "model": "fixture",
            "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11,
                "prompt_tokens_details": {"cached_tokens": 0},
            },
        })

    store, user = OperationsStore(tmp_path / "historical-spend.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    price = _fixture_price(provider["provider_id"])
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_versions={(provider["provider_id"], "fixture"): price},
    )
    _configure_cloud_route(store, user, provider)
    operations = ModelOperations(store, gateway)
    first_result = await operations.generate(user, _budget_request("unlimited-history"))
    row = store.list_attempts_page(user)["items"][0]
    assert row["reservation_state"] == "settled"

    store.save_settings(user, {"budget": {
        "mode": "strict", "amount": str(first_result.cost.amount), "currency": "USD",
    }})
    assert Decimal(store.budget_usage(user)["spent"]) == first_result.cost.amount
    with pytest.raises(ApplicationFailure) as blocked:
        await operations.generate(user, _budget_request("after-budget-enabled"))

    assert blocked.value.code == "MODEL_BUDGET_EXCEEDED"
    assert outbound == ["cloud.example"]


@pytest.mark.asyncio
async def test_unpriced_unknown_unlimited_attempt_blocks_later_strict_spend(tmp_path):
    outbound = []

    async def handle(request):
        outbound.append(request.url.host)
        raise httpx.ReadTimeout("response was lost after send", request=request)

    store, user = OperationsStore(tmp_path / "historical-unknown.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    gateway = ModelGateway(transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)})
    _configure_cloud_route(store, user, provider)
    operations = ModelOperations(store, gateway)
    with pytest.raises(ProviderError):
        await operations.generate(user, _budget_request("unlimited-unknown"))

    row = store.list_attempts_page(user)["items"][0]
    assert row["reservation_state"] == "unknown"
    assert store.budget_usage(user)["unpriced_unknown_attempts"] == 1
    store.save_settings(user, {"budget": {"mode": "strict", "amount": "100", "currency": "USD"}})
    with pytest.raises(ApplicationFailure) as blocked:
        await operations.generate(user, _budget_request("strict-after-unknown"))

    assert blocked.value.code == "MODEL_BUDGET_UNRECONCILED"
    assert len(outbound) == 1


@pytest.mark.asyncio
async def test_late_provider_receipt_does_not_overwrite_manual_reconciliation(tmp_path):
    async def handle(request):
        raise httpx.ReadTimeout("response was lost after send", request=request)

    store, user = OperationsStore(tmp_path / "late-provider-receipt.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    price = _fixture_price(provider["provider_id"])
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_versions={(provider["provider_id"], "fixture"): price},
    )
    request = _budget_request("late-receipt")
    quote = gateway.reservation_estimate(store.config(provider), request)
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": format(quote.amount * 2, "f"), "currency": "USD",
    })
    with pytest.raises(ProviderError):
        await ModelOperations(store, gateway).generate(user, request)
    pending = store.list_attempts_page(user)["items"][0]
    assert pending["reconciliation_eligibility"]["eligible"] is True
    reconciled = store.reconcile_attempt(user, pending["attempt_id"], billed=False)
    assert reconciled["reservation_state"] == "released"
    assert Decimal(store.budget_usage(user)["reserved"]) == 0

    receipt_time = utc_now()
    late = AttemptRecord(
        attempt_number=1, started_at=receipt_time, ended_at=receipt_time, elapsed_seconds=0.01,
        outcome="response_received", status_code=200, provider_request_id="late-confirmed-id",
        retryable=False, possibly_billed=True,
        usage=ProviderUsage(input_tokens=4, output_tokens=2, total_tokens=6),
        attempt_id=pending["attempt_id"], reported_model="fixture",
        cost=CostRecord(state=CostState.REPORTED, amount=Decimal("0.04"), currency="USD"),
    )
    config = store.config(provider)
    updated = store.record_attempt(user, config, request, late)
    duplicate = store.record_attempt(user, config, request, late)

    assert updated["status"] == "completed"
    assert updated["reservation_state"] == "released"
    assert updated["reconciliation"]["result"] == "not_billed"
    assert updated["cost"]["amount"] == "0"
    assert updated["late_provider_receipt"]["cost"]["amount"] == "0.04"
    assert updated["late_provider_receipt_conflict"] is True
    assert duplicate["cost"]["amount"] == "0"
    assert Decimal(store.budget_usage(user)["spent"] or "0") == 0
    with store.connect() as db:
        count = db.execute(
            "SELECT COUNT(*) FROM model_attempt_events WHERE tenant=? AND principal=? AND attempt_id=? AND event_type='late_provider_receipt'",
            (*store.identity(user), pending["attempt_id"]),
        ).fetchone()[0]
    assert count == 1
    reopened = OperationsStore(store.path)
    persisted = next(item for item in reopened.list_attempts_page(user)["items"] if item["attempt_id"] == pending["attempt_id"])
    assert persisted["reservation_state"] == "released"
    assert Decimal(reopened.budget_usage(user)["spent"]) == 0
    assert Decimal(reopened.budget_usage(user)["reserved"]) == 0
    with pytest.raises(Conflict, match="已经核销"):
        reopened.reconcile_attempt(user, pending["attempt_id"], billed=False)


@pytest.mark.asyncio
async def test_billed_reconciliation_with_currency_mismatch_retains_original_hold(tmp_path):
    async def handle(request):
        raise httpx.ReadTimeout("response was lost after send", request=request)

    store, user = OperationsStore(tmp_path / "mismatch-fee.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    price = _fixture_price(provider["provider_id"])
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_versions={(provider["provider_id"], "fixture"): price},
    )
    quote = gateway.reservation_estimate(store.config(provider), _budget_request("quote"))
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": format(quote.amount, "f"), "currency": "USD",
    })
    with pytest.raises(ProviderError):
        await ModelOperations(store, gateway).generate(user, _budget_request("currency-mismatch"))
    row = store.list_attempts_page(user)["items"][0]

    mismatched = store.reconcile_attempt(user, row["attempt_id"], billed=True, amount="0.50", currency="EUR")
    assert mismatched["reservation_state"] == "unknown"
    assert mismatched["reconciliation_required"] is True
    assert Decimal(store.budget_usage(user)["reserved"]) == quote.amount

    settled = store.reconcile_attempt(user, row["attempt_id"], billed=True, amount="0.04", currency="USD")
    assert settled["reservation_state"] == "settled"
    assert Decimal(store.budget_usage(user)["spent"]) == Decimal("0.04")
    assert Decimal(store.budget_usage(user)["reserved"]) == 0


@pytest.mark.asyncio
async def test_replayed_stable_request_id_keeps_both_physical_attempts(tmp_path):
    sent = []

    def handle(request):
        sent.append(request.url.host)
        return httpx.Response(200, json={
            "id": f"replay-{len(sent)}", "model": "fixture",
            "choices": [{"message": {"content": f"answer-{len(sent)}"}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11,
                "prompt_tokens_details": {"cached_tokens": 0},
            },
        })

    store, user = OperationsStore(tmp_path / "replayed-call.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    price = _fixture_price(provider["provider_id"])
    _configure_cloud_route(store, user, provider)
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_versions={(provider["provider_id"], "fixture"): price},
    )
    operations = ModelOperations(store, gateway)
    first = await operations.generate(user, _budget_request("stable-logical-request"))
    second = await operations.generate(user, _budget_request("stable-logical-request"))

    assert first.normalized_output != second.normalized_output
    rows = store.list_attempts_page(user)["items"]
    assert len(rows) == 2
    assert {row["request_id"] for row in rows} == {"stable-logical-request"}
    assert {row["attempt_number"] for row in rows} == {1}
    assert len({row["attempt_id"] for row in rows}) == 2
    assert len(sent) == 2

@pytest.mark.asyncio
async def test_concurrent_reconciliation_updates_budget_aggregate_once(tmp_path):
    async def handle(request):
        raise httpx.ReadTimeout("response was lost after send", request=request)

    store, user = OperationsStore(tmp_path / "parallel-reconciliation.db"), scope()
    provider = store.save_provider(user, provider_document("https://cloud.example/v1") | {"max_retries": 0})
    gateway = ModelGateway(
        transports={ProviderKind.OPENAI_COMPATIBLE: httpx.MockTransport(handle)},
        price_versions={(provider["provider_id"], "fixture"): _fixture_price(provider["provider_id"])},
    )
    request = _budget_request("parallel-reconciliation")
    quote = gateway.reservation_estimate(store.config(provider), request)
    _configure_cloud_route(store, user, provider, budget={
        "mode": "strict", "amount": format(quote.amount, "f"), "currency": "USD",
    })
    with pytest.raises(ProviderError):
        await ModelOperations(store, gateway).generate(user, request)
    attempt_id = store.list_attempts_page(user)["items"][0]["attempt_id"]

    start = Event()

    def reconcile_once():
        assert start.wait(timeout=5)
        try:
            return store.reconcile_attempt(user, attempt_id, billed=False)
        except Conflict as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(reconcile_once) for _ in range(2)]
        start.set()
        outcomes = [future.result(timeout=5) for future in futures]

    assert sum(not isinstance(outcome, Conflict) for outcome in outcomes) == 1
    assert sum(isinstance(outcome, Conflict) for outcome in outcomes) == 1
    row = store.list_attempts_page(user)["items"][0]
    assert row["reservation_state"] == "released"
    assert row["reconciliation"]["result"] == "not_billed"
    budget = store.budget_usage(user)
    assert Decimal(budget["spent"]) == 0
    assert Decimal(budget["reserved"]) == 0
    with store.connect() as db:
        event_count = db.execute(
            "SELECT COUNT(*) FROM model_attempt_events WHERE attempt_id=? AND event_type='reconciled'",
            (attempt_id,),
        ).fetchone()[0]
    assert event_count == 1
    reopened = OperationsStore(store.path)
    assert Decimal(reopened.budget_usage(user)["reserved"]) == 0
