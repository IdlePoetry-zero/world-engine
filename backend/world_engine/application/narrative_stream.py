"""Per-request progress for private, validated model output."""
from contextvars import ContextVar
from collections.abc import Callable

from world_engine.adapters.models.contracts import StreamEventKind
from world_engine.adapters.models.errors import ProviderError, ProviderErrorCode


stream_progress: ContextVar[Callable[[int], None] | None] = ContextVar("stream_progress", default=None)


async def generate_with_progress(gateway, config, request, notify):
    received = 0
    try:
        async for event in gateway.stream(config, request):
            if event.kind == StreamEventKind.TEXT_DELTA and event.text:
                received += len(event.text)
                notify(received)
            elif event.kind == StreamEventKind.COMPLETED and event.result is not None:
                return event.result
    except ProviderError as exc:
        # Fallback only when capability checks refused the stream before transmission.
        if (exc.code is ProviderErrorCode.UNSUPPORTED_CAPABILITY and exc.call_trace is not None
                and not exc.call_trace.attempts):
            return await gateway.generate(config, request)
        raise
    raise ProviderError(ProviderErrorCode.TRUNCATED, "Model stream ended without a validated result")
