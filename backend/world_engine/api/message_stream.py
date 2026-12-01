import asyncio
import json

from fastapi.responses import StreamingResponse

from world_engine.application.narrative_stream import stream_progress
from .serialization import wire


def frame(event, value):
    return f"event: {event}\ndata: {json.dumps(value, ensure_ascii=False)}\n\n"


def stream_message(request, service, scope, body):
    async def events():
        received = 0

        def progress(count):
            nonlocal received
            received = count

        token = stream_progress.set(progress)
        try:
            task = asyncio.create_task(service.send(scope, body))
        finally:
            stream_progress.reset(token)
        try:
            yield frame("started", {"request_id": str(body.request_id)})
            last = None
            while not task.done():
                await asyncio.wait({task}, timeout=0.25)
                if not task.done() and received != last:
                    last = received
                    yield frame("progress", {"received_characters": received})
            result = wire(task.result())
            # Prose is safe to release once send has validated references and persisted the result.
            content = result.get("content")
            if isinstance(content, str) and content:
                yield frame("receipt", {key: result[key] for key in
                    ("message_id", "command_id", "world_effect", "state_version") if key in result})
                for paragraph in content.splitlines(keepends=True):
                    yield frame("narrative", {"text": paragraph})
            yield frame("result", result)
        except Exception as error:
            for cls in type(error).__mro__:
                handler = request.app.exception_handlers.get(cls)
                if handler is not None:
                    response = await handler(request, error)
                    yield frame("error", {"status": response.status_code, **json.loads(response.body)})
                    break
            else:
                yield frame("error", {"status": 500, "error": {"code": "REQUEST_FAILED", "message": "请求未完成，请检查世界历史。"}})
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
