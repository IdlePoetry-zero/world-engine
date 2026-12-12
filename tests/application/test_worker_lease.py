import asyncio

import pytest

from world_engine.application.worker_lease import resolve_under_lease, safe_failure_trace


async def test_slow_decision_commits_using_renewed_lease():
    ready = asyncio.Event()
    loop = asyncio.get_running_loop()

    async def resolve(lease, decision):
        await ready.wait()
        return decision

    def renew(lease, *, lease_seconds):
        loop.call_soon_threadsafe(ready.set)
        return lease + 1

    lease, answer = await resolve_under_lease(1, "answer", resolve, renew, seconds=0.03)
    assert lease >= 2 and answer == "answer"


async def test_lost_lease_cancels_slow_decision_and_log_omits_payload():
    cancelled = asyncio.Event()

    async def resolve(lease, decision):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    def renew(lease, *, lease_seconds):
        raise ValueError("private model payload")

    with pytest.raises(ValueError) as exc:
        await resolve_under_lease(1, None, resolve, renew, seconds=0.03)
    assert cancelled.is_set()
    trace = safe_failure_trace(exc.value)
    assert "renew:" in trace and "private model payload" not in trace


async def test_parallel_decision_deadline_uses_completion_time_after_slow_renewal():
    import time

    from world_engine.application.worker_lease import resolve_many_under_lease

    async def resolve(lease, decision):
        await asyncio.sleep(1.05)
        return decision

    def renew(lease, *, lease_seconds):
        time.sleep(0.2)
        return lease + 1

    lease, results = await resolve_many_under_lease(
        1, ("late-result",), resolve, renew, concurrency=1, seconds=3, deadline_seconds=1,
    )

    assert lease == 2
    assert len(results) == 1
    assert isinstance(results[0], TimeoutError)
