"""Short-lived controls for model previews that do not create teaching records."""
from threading import Event, Lock
from time import monotonic
from uuid import uuid4

from fastapi import Request

from tutoros.job_progress import preview_control, PreviewCancelled


class Control(Event):
    def __init__(self):
        super().__init__()
        self.commit_lock=Lock()


def install(app):
    pending, running = {}, {}

    @app.exception_handler(PreviewCancelled)
    async def stopped(request,exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail":str(exc)},409)

    @app.post("/api/v1/preview-tasks")
    async def prepare():
        now=monotonic()
        for key,created in list(pending.items()):
            if now-created>60:
                pending.pop(key,None)
        key=uuid4().hex
        pending[key]=now
        return {"id":key}

    @app.post("/api/v1/preview-tasks/{key}/cancel")
    async def cancel(key:str):
        if key in pending:
            pending.pop(key)
            return {"cancelled":True}
        if key in running:
            with running[key].commit_lock:
                running[key].set()
            return {"cancelled":True}
        return {"cancelled":False}

    @app.middleware("http")
    async def model_preview(request:Request,call_next):
        key=request.headers.get("x-tutoros-preview")
        if not key:
            return await call_next(request)
        from fastapi.responses import JSONResponse
        if key not in pending:
            return JSONResponse({"detail":"本次预览已取消或过期。"},409)
        pending.pop(key)
        event=running[key]=Control()
        token=preview_control.set(event)
        try:
            response=await call_next(request)
            if event.is_set():
                return JSONResponse({"detail":"已取消本次处理。"},409)
            return response
        finally:
            preview_control.reset(token)
            running.pop(key,None)
