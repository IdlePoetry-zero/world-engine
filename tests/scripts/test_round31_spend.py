"""Tests for the two-currency, per-send cloud playtest guard. Zero network."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path
from uuid import uuid4

import httpx
import pytest


path = Path(__file__).resolve().parents[2] / "scripts" / "round31_spend.py"
spec = importlib.util.spec_from_file_location("round31_spend", path)
spend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(spend)


@pytest.mark.parametrize("cap,admitted", [(20, 8), (40, 17)])
def test_currency_cap_is_atomic_and_does_not_reset(tmp_path, monkeypatch, cap, admitted):
    monkeypatch.setitem(spend.CAPS, "CNY", cap * 1_000_000_000)
    path = tmp_path / "cost.db"
    spend.Ledger(path, "setup")

    def attempt(_):
        ledger = spend.Ledger(path, "a")
        spend.ATTEMPT.set((uuid4(), uuid4(), 1, "npc_decision"))
        try:
            return ledger.reserve("deepseek-flash", 3072)
        except ValueError:
            return None

    with ThreadPoolExecutor(8) as pool:
        held = list(filter(None, pool.map(attempt, range(20))))
    ledger = spend.Ledger(path, "b")
    assert len(held) == admitted
    spend.ATTEMPT.set((uuid4(), uuid4(), 1, "npc_decision"))
    key = ledger.reserve("gpt-6-luna", 3072)
    ledger.finish(key, "gpt-6-luna", 3072, 4, 200, {"usage": None})
    assert not attempt(1)
    assert sorted(ledger.summary()["by_currency"]) == [
        ("CNY", "pending", admitted, admitted * 2_224_576_000), ("USD", "unknown", 1, 277_304_000),
    ]


@pytest.mark.asyncio
async def test_guard_never_sends_to_an_unexpected_endpoint_and_bills_retry_separately(tmp_path):
    ledger = spend.Ledger(tmp_path / "c.db", "first")
    wire = []
    def receive(request):
        wire.append(request)
        return httpx.Response(200, json={
            "model": "gpt-6-luna",
            "usage": {"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
        })
    inner = httpx.MockTransport(receive)
    async with httpx.AsyncClient(transport=spend.Guard(ledger, inner, "gpt-6-luna")) as client:
        body = {"messages": [{"role": "user", "content": "test"}], "stream": False,
                "model": "gpt-6-luna", "max_completion_tokens": 150}
        for number in (1, 2):
            spend.ATTEMPT.set((uuid4(), "one", number, "npc_decision"))
            await client.post("https://api.openai.com/v1/chat/completions", json=body)
        with pytest.raises(httpx.RequestError):
            await client.post("https://example.org/v1/chat/completions", json=body)
    assert len(wire) == 2
    assert ledger.summary()["by_currency"] == [("USD", "received", 2, 55_000)]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,state,hold", [
    (httpx.ConnectTimeout, "not_connected", 0),
    (httpx.ReadTimeout, "unknown", 277_304_000),
    (httpx.WriteError, "unknown", 277_304_000),
])
async def test_transport_failure_phase_controls_hold(tmp_path, failure, state, hold):
    ledger = spend.Ledger(tmp_path / "c.db", "line")
    def fail(request):
        raise failure("injected timeout", request=request)
    inner = httpx.MockTransport(fail)
    async with httpx.AsyncClient(transport=spend.Guard(ledger, inner, "gpt-6-luna")) as client:
        spend.ATTEMPT.set((uuid4(), "one", 1, "npc_decision"))
        with pytest.raises(failure):
            await client.post("https://api.openai.com/v1/chat/completions", json={
                "messages": [{"role": "user", "content": "test"}], "stream": False,
                "model": "gpt-6-luna", "max_completion_tokens": 3072,
            })
    assert ledger.summary()["by_currency"] == [("USD", state, 1, hold)]


def test_existing_receipts_and_interrupted_holds_never_shrink_after_tariff_revision(tmp_path):
    ledger = spend.Ledger(tmp_path / "cost.db", "continued")
    with ledger.connect() as db:
        db.executemany(
            """INSERT INTO sends (attempt,state,model,currency,held,prompt,cached,output)
               VALUES (?,?,'gpt-6-luna','USD',?,?,?,?)""",
            [("old", "pending", 222304000, None, None, None),
             ("uncached", "received", 100000, 1000, 0, 0),
             ("cached", "received", 100000, 1000, 999, 0)],
        )
    assert sorted(ledger.summary()["by_currency"]) == [
        ("USD", "pending", 1, 277304000), ("USD", "received", 2, 225000),
    ]
    spend.ATTEMPT.set((uuid4(), uuid4(), 1, "npc_decision"))
    key = ledger.reserve("gpt-6-luna", 3072)
    ledger.finish(key, "gpt-6-luna", 3072, 4, 200, {"model": "gpt-6-luna", "usage": {
        "prompt_tokens": 1000, "completion_tokens": 0, "total_tokens": 1000,
        "prompt_tokens_details": {"cached_tokens": 500},
    }})
    assert sorted(ledger.summary()["by_currency"])[1][-1] == 225000 + 67500


@pytest.mark.parametrize("model,ccy,old,total,remaining", [
    ("deepseek-flash", "CNY", 20, 40, 8),
    ("gpt-6-luna", "USD", 5, 10, 18),
])
def test_extended_limit_includes_existing_usage_across_restarts(tmp_path, model, ccy, old, total, remaining):
    path = tmp_path / "continued.db"
    ledger = spend.Ledger(path, "initial")
    assert spend.CAPS[ccy] == total * 1_000_000_000
    with ledger.connect() as db:
        db.execute(
            """INSERT INTO sends (attempt,state,model,currency,held)
               VALUES ('old','pending',?,?,?)""", (model, ccy, old * 1_000_000_000),
        )
    for _ in range(remaining):
        ledger = spend.Ledger(path, "resumed")
        spend.ATTEMPT.set((uuid4(), uuid4(), 1, "npc_decision"))
        assert ledger.reserve(model, 3072)
    with pytest.raises(ValueError):
        spend.ATTEMPT.set((uuid4(), uuid4(), 1, "npc_decision"))
        spend.Ledger(path, "different line").reserve(model, 3072)
    assert ledger.summary()["by_currency"][0][2] == remaining + 1
