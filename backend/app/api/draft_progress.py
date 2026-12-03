"""Optional NDJSON progress for interactive draft requests."""
import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from ..services.draft_agents import MAX_REVIEW_ITERATIONS, Progress, ignore_progress


MEDIA_TYPE = "application/x-ndjson"
logger = logging.getLogger("uvicorn.error")


async def draft_response(request: Request, work: Callable[[Progress], Awaitable[dict]]):
    if MEDIA_TYPE not in {part.split(";")[0].strip() for part in request.headers.get("accept", "").split(",")}:
        return await work(ignore_progress)

    async def events():
        queue: asyncio.Queue[dict] = asyncio.Queue()

        def progress(stage: str, iteration: int | None):
            queue.put_nowait({"type": "progress", "stage": stage, "iteration": iteration,
                              "max_iterations": MAX_REVIEW_ITERATIONS})

        async def produce():
            try:
                queue.put_nowait({"type": "result", "data": await work(progress)})
            except HTTPException as exc:
                queue.put_nowait({"type": "error", "status": exc.status_code, "detail": exc.detail})
            except Exception:
                logger.exception("Draft stream failed")
                queue.put_nowait({"type": "error", "status": 500, "detail": "Не удалось подготовить черновик"})

        task = asyncio.create_task(produce())
        try:
            while True:
                event = await queue.get()
                yield json.dumps(event, ensure_ascii=False) + "\n"
                if event["type"] != "progress":
                    break
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return StreamingResponse(events(), media_type=MEDIA_TYPE,
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
