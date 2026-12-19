import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from tutoros import data_transfer as transfer
from tutoros.api.updates import stage_lock
from tutoros.api.workspace import Local
from tutoros.database import connection
from tutoros.portable_update import write_state
from tutoros.runtime_database import WORKTREE, portable_directory, workspace_library

router = APIRouter(prefix="/system/data", tags=["system"])


@router.get("/export")
def export(ws: Local):
    temp = TemporaryDirectory(prefix="TutorOS-export-")
    file = Path(temp.name) / "TutorOS-data.zip"
    try:
        transfer.export_data(ws.database, workspace_library(ws.database), file)
        return FileResponse(file, filename="TutorOS-data.zip", media_type="application/zip",
                            background=BackgroundTask(temp.cleanup))
    except BaseException:
        temp.cleanup()
        raise


class Confirm(BaseModel):
    token: str = Field(pattern=r"^[0-9a-f]{32}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/inspect")
async def inspect(request: Request, ws: Local):
    token = uuid4().hex
    file = ws.database.parent / ("restore-" + token + ".zip")
    try:
        total = 0
        with file.open("xb") as dst:
            async for block in request.stream():
                total += len(block)
                if total > transfer.MAX_BYTES:
                    raise HTTPException(413, "迁移包超过 2 GB。")
                dst.write(block)
        with TemporaryDirectory(prefix="TutorOS-inspect-") as temp:
            info = await run_in_threadpool(transfer.unpack, file, Path(temp))
        return {"token": token, "sha256": await run_in_threadpool(transfer.digest, file), **info}
    except BaseException:
        file.unlink(missing_ok=True)
        raise


@router.post("/restore", status_code=202)
def confirm(body: Confirm, ws: Local):
    root = portable_directory()
    if not root or os.environ.get("TUTOROS_UPDATE_SUPERVISED") != "1":
        raise HTTPException(409, "请在隔离的 v3 便携包中确认恢复。")
    folder = ws.database.parent
    with stage_lock:
        if (folder / "pending_update.json").exists() or (folder / "pending_restore.json").exists():
            raise HTTPException(409, "已有更新或恢复等待重启。")
        with connection(ws.database) as conn:
            if conn.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
                raise HTTPException(409, "请等待当前任务结束后再恢复。")
        file = folder / ("restore-" + body.token + ".zip")
        if not file.is_file() or transfer.digest(file) != body.sha256:
            raise HTTPException(409, "迁移包已变化，请重新检查。")
        write_state(folder / "pending_restore.json", body.model_dump())
    return {"status": "restarting"}
