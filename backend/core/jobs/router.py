import asyncio
import json
from contextlib import asynccontextmanager

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from . import exams
from .handlers.batch_exam_handler import BatchExamHandler
from .event_bus import InMemoryEventBus
from .models import CreateBatchJobRequest, JobSnapshot, JobStatus
from .runner import AsyncJobRunner, JobHandlerRegistry
from .store import AsyncSQLiteStore


router = APIRouter(prefix="/api/jobs")


@asynccontextmanager
async def job_service(app, database):
    store = AsyncSQLiteStore(database)
    bus = InMemoryEventBus()
    app.state.job_handlers.register(BatchExamHandler.job_type, BatchExamHandler(database, store))
    runner = AsyncJobRunner(store, app.state.job_handlers, bus)
    await store.init_schema()
    try:
        app.state.job_runner = runner
        await runner.start()
        try:
            yield
        finally:
            await runner.shutdown()
    finally:
        await store.close()


def install(app):
    app.state.job_handlers = JobHandlerRegistry()
    app.include_router(router)
    app.include_router(exams.router)


async def snapshot(runner, job_id):
    try:
        return await runner.store.get_job_snapshot(job_id, include_items=True)
    except KeyError:
        raise HTTPException(404, "任务不存在") from None


@router.post("", status_code=202, response_model=JobSnapshot)
async def create(body: CreateBatchJobRequest, request: Request):
    runner = request.app.state.job_runner
    if body.job_type not in runner.registry.handlers:
        raise HTTPException(422, "任务处理器未注册")
    job = await runner.store.create_job_with_items(body)
    runner.enqueue(job.job_id)
    return job


@router.get("/{job_id}", response_model=JobSnapshot)
async def get(job_id: str, request: Request):
    return await snapshot(request.app.state.job_runner, job_id)


@router.post("/{job_id}/cancel", response_model=JobSnapshot)
async def cancel(job_id: str, request: Request):
    runner = request.app.state.job_runner
    await runner.store.request_cancel(job_id)
    job = await snapshot(runner, job_id)
    runner.enqueue(job_id)
    return job


@router.post("/{job_id}/retry-failed", response_model=JobSnapshot)
async def retry(job_id: str, request: Request):
    runner = request.app.state.job_runner
    await snapshot(runner, job_id)
    job = await runner.store.retry_failed_items(job_id)
    runner.enqueue(job_id)
    return job


@router.get("/{job_id}/events")
async def events(job_id: str, request: Request, include_started: bool = False):
    runner = request.app.state.job_runner
    await snapshot(runner, job_id)

    async def stream():
        queue = runner.event_bus.subscribe(job_id)
        try:
            current = await snapshot(runner, job_id)
            yield f"event: snapshot\ndata: {current.model_dump_json()}\n\n"
            if current.status in (JobStatus.COMPLETED, JobStatus.CANCELLED, JobStatus.FAILED):
                return
            while not await request.is_disconnected():
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                if frame is None:
                    return
                if frame.event_type == "item_started" and not include_started:
                    continue
                if frame.event_type == "job_finished":
                    final = await snapshot(runner, job_id)
                    if final.status in (JobStatus.PENDING, JobStatus.RUNNING):
                        continue
                    frame = frame.model_copy(update={"data": final.model_dump(mode="json")})
                yield f"event: {frame.event_type}\ndata: {json.dumps(frame.data, ensure_ascii=False)}\n\n"
                if frame.event_type == "job_finished":
                    return
        finally:
            runner.event_bus.unsubscribe(job_id, queue)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
