import asyncio
import json
import logging
import random
import time
from abc import ABC, abstractmethod

from .models import JobItemResult


class JobHandler(ABC):
    async def execute_item(self, job_id, seq_no, payload):
        return await self.execute(payload)

    @abstractmethod
    async def execute(self, payload: dict) -> JobItemResult:
        """Execute one item. External side effects must tolerate crash replay."""


class JobHandlerRegistry:
    def __init__(self):
        self.handlers = {}

    def register(self, name: str, handler: JobHandler):
        self.handlers[name] = handler

    def get(self, name):
        return self.handlers[name]


class JobExecutionError(Exception):
    def __init__(self, code, message, *, retryable=False, raw_response=None):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.raw_response = raw_response
        self.usage = None

    @classmethod
    def classify(cls, exc):
        if isinstance(exc, cls):
            return exc
        if isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__:
            return cls("TIMEOUT", str(exc), retryable=True)
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        if isinstance(status, int):
            return cls(f"HTTP_{status}", str(exc), retryable=status == 429 or 500 <= status < 600,
                       raw_response=response.text)
        if isinstance(exc, json.JSONDecodeError):
            return cls("INVALID_JSON", str(exc), raw_response=exc.doc)
        return cls("HANDLER_ERROR", str(exc))


class AsyncJobRunner:
    def __init__(self, store, registry, event_bus, *, global_concurrency=20, retry_base_seconds=1.0):
        if global_concurrency < 1:
            raise ValueError("全局并发必须大于零")
        self.store, self.registry, self.event_bus = store, registry, event_bus
        self.global_concurrency = global_concurrency
        self.capacity = asyncio.Semaphore(global_concurrency)
        self.retry_base_seconds = retry_base_seconds
        self.queue = asyncio.Queue()
        self.queued = set()
        self.jobs = {}
        self.services = []
        self.stopping = False

    def enqueue(self, job):
        if not self.stopping and job not in self.queued and job not in self.jobs:
            self.queued.add(job)
            self.queue.put_nowait(job)

    async def recover_on_startup(self):
        active = await self.store.recover_stale_running_items()
        for job in active:
            self.enqueue(job)
        return active

    async def start(self):
        await self.recover_on_startup()
        self.services = [asyncio.create_task(self._dispatch()), asyncio.create_task(self._scan())]

    async def _scan(self):
        while True:
            await asyncio.sleep(1)
            for job in await self.store.active_job_ids():
                self.enqueue(job)

    async def _dispatch(self):
        while True:
            job = await self.queue.get()
            self.queued.discard(job)
            task = asyncio.create_task(self._run_job(job))
            self.jobs[job] = task
            task.add_done_callback(lambda finished, key=job: self._done(key, finished))

    def _done(self, job, task):
        self.jobs.pop(job, None)
        if not task.cancelled() and (exc := task.exception()):
            logging.error("任务调度失败 %s", job, exc_info=exc)

    async def _run_job(self, job):
        snapshot = await self.store.get_job_snapshot(job)
        limit = asyncio.Semaphore(snapshot.max_concurrency)
        async with asyncio.TaskGroup() as group:
            for _ in range(min(snapshot.max_concurrency, self.global_concurrency)):
                group.create_task(self._work(job, snapshot.job_type, limit))
        final = await self.store.try_finalize_job(job)
        if final:
            self.event_bus.publish(job, "job_finished", final.model_dump(mode="json"))

    async def _work(self, job, kind, limit):
        while not self.stopping:
            async with limit, self.capacity:
                if self.stopping:
                    return
                rows = await self.store.claim_ready_items(job)
                if not rows:
                    return
                self.event_bus.publish(job, "item_started", {"seq_no": rows[0]["seq_no"]})
                await self._execute(job, kind, rows[0])

    async def _execute(self, job, kind, row):
        seq, payload, retries = row
        try:
            handler = self.registry.get(kind)
            data = json.loads(payload)
            if hasattr(handler, "execute_item"):
                output = await handler.execute_item(job, seq, data)
            else:
                output = await handler.execute(data)
            result = JobItemResult.model_validate(output)
            json.dumps(result.result_json, allow_nan=False)
        except Exception as exc:
            error = JobExecutionError.classify(exc)
            if error.code == "CANCEL_REQUESTED":
                await self.store.mark_item_cancelled(job, seq, usage=error.usage)
                event = "item_cancelled"
            elif error.retryable and retries < 3:
                delay = self.retry_base_seconds * 2**retries * random.uniform(1, 1.25)
                await self.store.schedule_item_retry(job, seq, time.time() + delay, usage=error.usage)
                self.event_bus.publish(job, "item_retry", {"seq_no": seq})
                event = "item_retried"
            else:
                await self.store.mark_item_failed(job, seq, error.code, str(error), error.raw_response, usage=error.usage)
                event = "item_failed"
        else:
            await self.store.mark_item_completed(job, seq, result)
            event = "item_completed"
        self.event_bus.publish(job, event, {"seq_no": seq})

    async def shutdown(self, grace_period=15.0):
        self.stopping = True
        for task in self.services:
            task.cancel()
        await asyncio.gather(*self.services, return_exceptions=True)
        running = list(self.jobs.values())
        if running:
            _, pending = await asyncio.wait(running, timeout=grace_period)
            for task in pending:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
        self.event_bus.close_all()
