"""Keep the writer lease while a model is deliberating outside the database."""

import asyncio
import traceback
import time


async def resolve_under_lease(lease, decision, resolve, renew, *, seconds=120):
    task = asyncio.create_task(resolve(lease, decision))
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=seconds / 3)
            if done:
                return lease, task.result()
            lease = await asyncio.to_thread(renew, lease, lease_seconds=seconds)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def resolve_many_under_lease(
    lease, decisions, resolve, renew, *, concurrency=3, seconds=120, deadline_seconds=90,
    on_renew=None,
):
    """Resolve a bounded read-only decision batch while renewing its writer lease."""

    ordered = tuple(decisions)
    if not ordered:
        return lease, ()
    if not 1 <= concurrency <= 4 or not 1 <= len(ordered) <= 4:
        raise ValueError("Parallel decision batches are bounded to four requests.")
    if not 1 <= deadline_seconds <= 180:
        raise ValueError("Parallel decision batch deadline must be between 1 and 180 seconds.")

    semaphore = asyncio.Semaphore(concurrency)

    async def bounded(decision):
        async with semaphore:
            return await resolve(lease, decision)

    tasks = [asyncio.create_task(bounded(decision)) for decision in ordered]

    async def gather_results():
        return await asyncio.gather(*tasks, return_exceptions=True)

    def task_outcome(task, timed_out):
        if timed_out:
            return TimeoutError("Prefetched living NPC decision exceeded its wall-time budget.")
        try:
            return task.result()
        except BaseException as error:
            return error

    gather_task = asyncio.create_task(gather_results())
    deadline = time.monotonic() + deadline_seconds
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = tuple(not task.done() for task in tasks)
                for task, pending in zip(tasks, timed_out, strict=True):
                    if pending:
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                return lease, tuple(task_outcome(task, pending) for task, pending in zip(tasks, timed_out, strict=True))
            done, _ = await asyncio.wait({gather_task}, timeout=min(seconds / 3, remaining))
            if done:
                return lease, gather_task.result()
            lease = await asyncio.to_thread(renew, lease, lease_seconds=seconds)
            if on_renew is not None:
                on_renew(lease)
    finally:
        if not gather_task.done():
            gather_task.cancel()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(gather_task, *tasks, return_exceptions=True)


def safe_failure_trace(error):
    # Provider error messages, locals and lines of source can contain private data.
    frames = traceback.extract_tb(error.__traceback__)
    return " -> ".join(f"{frame.name}:{frame.lineno}" for frame in frames)
