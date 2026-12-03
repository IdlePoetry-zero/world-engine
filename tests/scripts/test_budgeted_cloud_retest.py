from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import httpx
import pytest

from scripts.budgeted_cloud_retest import (
    BudgetLedger,
    BudgetRejected,
    BudgetedDeepSeekTransport,
    CONTEXT_TOKENS,
    DEFAULT_CAP_MICRO_YUAN,
    INPUT_RATE_MICRO_YUAN_PER_TOKEN,
    MAX_REQUEST_BODY_BYTES,
    MAX_OUTPUT_TOKENS,
    OUTPUT_RATE_MICRO_YUAN_PER_TOKEN,
    RejectAllTransport,
)
from world_engine.adapters.models import (
    ChatMessage,
    EnvironmentSecretResolver,
    GenerationProfile,
    ModelGateway,
    ModelRequest,
    ProviderConfig,
    ProviderKind,
    RoleTask,
    SpeedProfile,
)


class QueueTransport(httpx.AsyncBaseTransport):
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return httpx.Response(200, json=outcome, request=request)

    async def aclose(self) -> None:
        return None


def _request(*, max_tokens=64, model="deepseek-flash", stream=False, messages=None, url=None):
    return httpx.Request(
        "POST", url or "https://api.deepseek.com/chat/completions",
        json={
            "model": model,
            "messages": messages or [{"role": "user", "content": "hello"}],
            "stream": stream,
            "max_tokens": max_tokens,
        },
    )


@pytest.mark.asyncio
async def test_valid_report_settles_at_peak_miss_rate_and_releases_reserve(tmp_path: Path):
    ledger = BudgetLedger(tmp_path / "spend.sqlite3")
    upstream = QueueTransport([{"usage": {"prompt_tokens": 123, "completion_tokens": 10, "total_tokens": 133}}])
    guard = BudgetedDeepSeekTransport(ledger, upstream)

    response = await guard.handle_async_request(_request(max_tokens=4096))

    assert response.status_code == 200
    summary = ledger.summary()
    expected = 123 * INPUT_RATE_MICRO_YUAN_PER_TOKEN + 10 * OUTPUT_RATE_MICRO_YUAN_PER_TOKEN
    assert summary["committed_micro_yuan"] == expected
    assert summary["settled_calls"] == 1
    assert summary["remaining_micro_yuan"] == DEFAULT_CAP_MICRO_YUAN - expected


@pytest.mark.asyncio
async def test_real_gateway_adapter_path_uses_guarded_transport(tmp_path: Path):
    ledger = BudgetLedger(tmp_path / "spend.sqlite3")
    upstream = QueueTransport([{
        "id": "offline-fake",
        "model": "deepseek-flash",
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "bounded"}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
    }])
    guard = BudgetedDeepSeekTransport(ledger, upstream)
    gateway = ModelGateway(
        secret_resolver=EnvironmentSecretResolver(
            {"TEST_DEEPSEEK_KEY"}, environ={"TEST_DEEPSEEK_KEY": "offline-test-secret"},
        ),
        transports={ProviderKind.DEEPSEEK: guard},
    )
    config = ProviderConfig(
        provider_id="deepseek-test", kind=ProviderKind.DEEPSEEK,
        base_url="https://api.deepseek.com", default_model="deepseek-flash",
        secret_ref="env:TEST_DEEPSEEK_KEY", max_retries=0,
    )
    request = ModelRequest(
        role_task=RoleTask.GM_ANSWER,
        messages=(ChatMessage("user", "test prompt"),),
        profile=GenerationProfile(speed=SpeedProfile.FAST, max_output_tokens=64),
    )

    result = await gateway.generate(config, request)

    assert result.normalized_output == "bounded"
    assert len(upstream.requests) == 1
    assert json.loads(upstream.requests[0].content)["max_tokens"] == 64
    assert ledger.summary()["settled_calls"] == 1


@pytest.mark.asyncio
async def test_gateway_retry_creates_a_new_atomic_reservation_for_each_http_attempt(tmp_path: Path):
    ledger = BudgetLedger(tmp_path / "spend.sqlite3")
    upstream = QueueTransport([
        httpx.ConnectError("offline fake transport"),
        {
            "id": "offline-fake-retry",
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "retried"}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 4, "total_tokens": 24},
        },
    ])
    gateway = ModelGateway(
        secret_resolver=EnvironmentSecretResolver(
            {"TEST_DEEPSEEK_KEY"}, environ={"TEST_DEEPSEEK_KEY": "offline-test-secret"},
        ),
        transports={ProviderKind.DEEPSEEK: BudgetedDeepSeekTransport(ledger, upstream)},
        sleeper=lambda _seconds: None,
    )
    config = ProviderConfig(
        provider_id="deepseek-test", kind=ProviderKind.DEEPSEEK,
        base_url="https://api.deepseek.com", default_model="deepseek-flash",
        secret_ref="env:TEST_DEEPSEEK_KEY", max_retries=1,
    )
    request = ModelRequest(
        role_task=RoleTask.GM_ANSWER,
        messages=(ChatMessage("user", "test retry"),),
        profile=GenerationProfile(speed=SpeedProfile.FAST, max_output_tokens=64),
    )

    result = await gateway.generate(config, request)

    summary = ledger.summary()
    first_reserve = CONTEXT_TOKENS * INPUT_RATE_MICRO_YUAN_PER_TOKEN + 64 * OUTPUT_RATE_MICRO_YUAN_PER_TOKEN
    second_actual = 20 * INPUT_RATE_MICRO_YUAN_PER_TOKEN + 4 * OUTPUT_RATE_MICRO_YUAN_PER_TOKEN
    assert result.normalized_output == "retried"
    assert len(upstream.requests) == 2
    assert summary["uncertain_calls"] == 1
    assert summary["settled_calls"] == 1
    assert summary["committed_micro_yuan"] == first_reserve + second_actual


@pytest.mark.asyncio
async def test_retry_attempts_each_reserve_and_uncertain_first_attempt_stays_charged(tmp_path: Path):
    ledger = BudgetLedger(tmp_path / "spend.sqlite3")
    upstream = QueueTransport([
        httpx.ConnectError("offline fake transport"),
        {"usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}},
    ])
    guard = BudgetedDeepSeekTransport(ledger, upstream)

    with pytest.raises(httpx.ConnectError):
        await guard.handle_async_request(_request(max_tokens=64))
    await guard.handle_async_request(_request(max_tokens=64))

    summary = ledger.summary()
    first_reserve = CONTEXT_TOKENS * INPUT_RATE_MICRO_YUAN_PER_TOKEN + 64 * OUTPUT_RATE_MICRO_YUAN_PER_TOKEN
    second_actual = 1 * INPUT_RATE_MICRO_YUAN_PER_TOKEN + 1 * OUTPUT_RATE_MICRO_YUAN_PER_TOKEN
    assert len(upstream.requests) == 2
    assert summary["uncertain_calls"] == 1
    assert summary["settled_calls"] == 1
    assert summary["committed_micro_yuan"] == first_reserve + second_actual


@pytest.mark.asyncio
async def test_missing_or_out_of_bound_usage_keeps_full_reservation(tmp_path: Path):
    ledger = BudgetLedger(tmp_path / "spend.sqlite3")
    upstream = QueueTransport([{"choices": []}])
    guard = BudgetedDeepSeekTransport(ledger, upstream)
    max_tokens = 1024
    reserve = CONTEXT_TOKENS * INPUT_RATE_MICRO_YUAN_PER_TOKEN + max_tokens * OUTPUT_RATE_MICRO_YUAN_PER_TOKEN

    await guard.handle_async_request(_request(max_tokens=max_tokens))

    summary = ledger.summary()
    assert summary["uncertain_calls"] == 1
    assert summary["committed_micro_yuan"] == reserve


@pytest.mark.asyncio
@pytest.mark.parametrize("request_case", [
    _request(url="https://example.com/chat/completions"),
    _request(model="deepseek-v4"),
    _request(stream=True),
    _request(messages=[{"role": "user", "content": [{"type": "image_url"}]}]),
    _request(max_tokens=None),
])
async def test_unbounded_or_unsupported_requests_never_reach_transport(tmp_path: Path, request_case):
    ledger = BudgetLedger(tmp_path / "spend.sqlite3")
    upstream = QueueTransport([])
    guard = BudgetedDeepSeekTransport(ledger, upstream)

    with pytest.raises(BudgetRejected):
        await guard.handle_async_request(request_case)

    assert upstream.requests == []
    assert ledger.summary()["committed_micro_yuan"] == 0
    assert ledger.summary()["rejected_calls"] == 1


@pytest.mark.asyncio
async def test_oversized_prompt_is_rejected_before_network_transmission(tmp_path: Path):
    ledger = BudgetLedger(tmp_path / "spend.sqlite3")
    upstream = QueueTransport([])
    guard = BudgetedDeepSeekTransport(ledger, upstream)
    request = httpx.Request(
        "POST", "https://api.deepseek.com/chat/completions",
        json={"model": "deepseek-flash", "messages": [{"role": "user", "content": "x" * MAX_REQUEST_BODY_BYTES}],
              "stream": False, "max_tokens": 64},
    )

    with pytest.raises(BudgetRejected):
        await guard.handle_async_request(request)

    assert upstream.requests == []
    assert ledger.summary()["committed_micro_yuan"] == 0


def test_full_context_plus_output_ceiling_that_exceeds_grant_is_denied(tmp_path: Path):
    ledger = BudgetLedger(tmp_path / "spend.sqlite3")
    full_output_reserve = (
        CONTEXT_TOKENS * INPUT_RATE_MICRO_YUAN_PER_TOKEN
        + MAX_OUTPUT_TOKENS * OUTPUT_RATE_MICRO_YUAN_PER_TOKEN
    )

    with pytest.raises(BudgetRejected):
        ledger.reserve(MAX_OUTPUT_TOKENS)

    assert full_output_reserve > DEFAULT_CAP_MICRO_YUAN
    assert ledger.summary()["committed_micro_yuan"] == 0
    assert ledger.summary()["rejected_calls"] == 1


def test_concurrent_reservations_are_atomic_and_persist_across_reopen(tmp_path: Path):
    path = tmp_path / "spend.sqlite3"
    ledger = BudgetLedger(path)

    def reserve_one(_):
        try:
            ledger.reserve(64)
            return True
        except BudgetRejected:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = list(pool.map(reserve_one, range(8)))

    assert sum(accepted) == 2
    reopened = BudgetLedger(path)
    expected = 2 * (CONTEXT_TOKENS * INPUT_RATE_MICRO_YUAN_PER_TOKEN + 64 * OUTPUT_RATE_MICRO_YUAN_PER_TOKEN)
    assert reopened.summary()["committed_micro_yuan"] == expected
    assert reopened.summary()["pending_calls"] == 2


def test_existing_ledger_grant_cannot_be_changed_or_reset(tmp_path: Path):
    path = tmp_path / "spend.sqlite3"
    BudgetLedger(path)

    with pytest.raises(RuntimeError, match="fixed grant"):
        BudgetLedger(path, cap_micro_yuan=DEFAULT_CAP_MICRO_YUAN + 1)


def test_persisted_rejections_are_auditable_but_do_not_poison_a_later_process(tmp_path: Path):
    path = tmp_path / "spend.sqlite3"
    first_process = BudgetLedger(path)
    first_process.record_rejection("test_denied")
    assert first_process.was_rejected_in_this_process()

    next_process = BudgetLedger(path)
    assert next_process.has_rejections()
    assert not next_process.was_rejected_in_this_process()


@pytest.mark.asyncio
async def test_non_deepseek_provider_is_rejected_and_recorded_without_network(tmp_path: Path):
    ledger = BudgetLedger(tmp_path / "spend.sqlite3")
    guard = RejectAllTransport(ledger)
    request = httpx.Request("POST", "https://example.com/api", content=b"{}")

    with pytest.raises(BudgetRejected):
        await guard.handle_async_request(request)

    assert ledger.was_rejected_in_this_process()
    assert ledger.summary()["committed_micro_yuan"] == 0


def test_v4_budget_is_independent_across_versions_and_shared_across_retests(tmp_path):
    v3 = BudgetLedger(tmp_path / "v3.db", cap_micro_yuan=20_000_000, v3_comparison=True)
    v3.reserve(512, model="deepseek-flash")
    path = tmp_path / "v4.db"
    v4 = BudgetLedger(path, cap_micro_yuan=20_000_000, scope_name="living_world_v4")
    assert v4.summary()["remaining_micro_yuan"] == 20_000_000
    v4.reserve(512, model="deepseek-flash")
    reopened = BudgetLedger(path, cap_micro_yuan=20_000_000, scope_name="living_world_v4")
    assert reopened.summary() == v4.summary()
    with pytest.raises(RuntimeError):
        BudgetLedger(path, cap_micro_yuan=20_000_000, v3_comparison=True)


@pytest.mark.asyncio
async def test_v3_flash_and_pro_share_one_persistent_twenty_yuan_cap(tmp_path):
    path = tmp_path / "v3.sqlite3"
    ledger = BudgetLedger(path, cap_micro_yuan=20_000_000, v3_comparison=True)
    upstream = QueueTransport([{"usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}] * 2)
    for model in ("deepseek-flash", "deepseek-v4-pro"):
        await BudgetedDeepSeekTransport(ledger, upstream).handle_async_request(_request(model=model))
    reopened = BudgetLedger(path, cap_micro_yuan=20_000_000, v3_comparison=True)
    assert reopened.summary()["committed_micro_yuan"] == 20 * (9 + 2) + 10 * (27 + 8)
    reopened.reserve(2048)
    reopened.reserve(2048)
    with pytest.raises(BudgetRejected):
        ledger.reserve(2048)
    assert ledger.summary()["committed_micro_yuan"] <= 20_000_000
