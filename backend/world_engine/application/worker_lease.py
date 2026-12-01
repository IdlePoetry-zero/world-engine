"""Keep the writer lease while a model is deliberating outside the database."""

import asyncio
import traceback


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


def safe_failure_trace(error):
    # Provider error messages, locals and lines of source can contain private data.
    frames = traceback.extract_tb(error.__traceback__)
    return " -> ".join(f"{frame.name}:{frame.lineno}" for frame in frames)
