"""Keep the writer lease while a model is deliberating outside the database."""

import asyncio
import traceback
import time


def verified_worker_reader(repository):
    """Select the private checked projection for a read-only built-in host.

    Only a concrete repository with an explicit borrowing contract opts in.
    The host serializes the prompt locally and never hands the graph to a
    provider. External capability callbacks still require a detached copy.
    """
    if callable(vars(type(repository)).get("borrow_simulation_input")):
        return repository.borrow_simulation_input
    return repository.read_world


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
    """Resolve a bounded read-only decision batch while renewing its writer lease.

    The decision deadline is measured at each decision's completion, not when
    the renewal thread returns. A slow lease renewal therefore cannot make a
    late model result look timely.
    """

    ordered = tuple(decisions)
    if not ordered:
        return lease, ()
    if not 1 <= concurrency <= 4 or not 1 <= len(ordered) <= 4:
        raise ValueError("Parallel decision batches are bounded to four requests.")
    if not 1 <= deadline_seconds <= 180:
        raise ValueError("Parallel decision batch deadline must be between 1 and 180 seconds.")

    semaphore = asyncio.Semaphore(concurrency)
    deadline = time.monotonic() + deadline_seconds
    outcomes = {}

    async def bounded(index, decision):
        async with semaphore:
            if time.monotonic() >= deadline:
                raise TimeoutError("Prefetched living NPC decision exceeded its wall-time budget.")
            try:
                result = await resolve(lease, decision)
            except Exception as error:
                finished_at = time.monotonic()
                outcomes[index] = (finished_at, error, True)
                if finished_at > deadline:
                    raise TimeoutError("Prefetched living NPC decision exceeded its wall-time budget.") from None
                raise
            finished_at = time.monotonic()
            outcomes[index] = (finished_at, result, False)
            if finished_at > deadline:
                raise TimeoutError("Prefetched living NPC decision exceeded its wall-time budget.")
            return result

    tasks = [asyncio.create_task(bounded(index, decision)) for index, decision in enumerate(ordered)]

    async def gather_results():
        return await asyncio.gather(*tasks, return_exceptions=True)

    gather_task = asyncio.create_task(gather_results())

    def task_outcome(index, task, timed_out):
        completed = outcomes.get(index)
        if completed is not None:
            finished_at, value, is_error = completed
            if finished_at > deadline:
                return TimeoutError("Prefetched living NPC decision exceeded its wall-time budget.")
            return value
        if timed_out:
            return TimeoutError("Prefetched living NPC decision exceeded its wall-time budget.")
        try:
            return task.result()
        except BaseException as error:
            return error

    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = tuple(index not in outcomes or outcomes[index][0] > deadline
                                  for index in range(len(tasks)))
                for task, pending in zip(tasks, timed_out, strict=True):
                    if pending and not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                return lease, tuple(
                    task_outcome(index, task, pending)
                    for index, (task, pending) in enumerate(zip(tasks, timed_out, strict=True))
                )
            done, _ = await asyncio.wait({gather_task}, timeout=min(seconds / 3, remaining))
            if done:
                # Unwrap model values and retain provider exceptions as values,
                # matching asyncio.gather(return_exceptions=True)'s contract.
                return lease, tuple(
                    task_outcome(index, task, False) for index, task in enumerate(tasks)
                )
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
