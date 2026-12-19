from threading import Lock
import os

from tutoros import __version__
from fastapi import APIRouter, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from tutoros import portable_update as update
from tutoros.api import cloud
from tutoros.api.catalog import limited_body
from tutoros.api.workspace import Local
from tutoros.database import connection
from tutoros.runtime_database import portable_directory

router = APIRouter(prefix="/system/update", tags=["system"])
stage_lock = Lock()


def apply(ws, data, digest, version, minimum):
    root = portable_directory()
    if root is None or os.environ.get("TUTOROS_UPDATE_SUPERVISED") != "1":
        raise HTTPException(409, "请使用带自动回滚的 v3 便携启动器更新。")
    with stage_lock:
        if (root / "data/pending_restore.json").exists():
            raise HTTPException(409, "等待数据恢复完成后再更新。")
        with connection(ws.database) as conn:
            if conn.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
                raise HTTPException(409, "请等待后台任务结束后再更新。")
        update.stage(root, data, digest, version, minimum)
    return {"version": version, "status": "restarting"}


@router.post("/online", status_code=202)
def online(ws: Local):
    release = cloud.release(ws)
    if release.requires_full_package:
        raise HTTPException(409, "此版本需要下载完整便携包。")
    return apply(ws, cloud.fetch(release.patch_url, update.MAX_PATCH), release.patch_sha256,
                 release.version, release.min_runtime_version)


@router.post("/local", status_code=202)
async def local(request: Request, ws: Local, version: str, min_runtime_version: str,
                sha256: str = Query(pattern=r"^[0-9a-fA-F]{64}$")):
    data = await limited_body(request, update.MAX_PATCH)
    return await run_in_threadpool(apply, ws, data, sha256, version, min_runtime_version)


@router.get("")
def status(request: Request, ws: Local):
    import json
    root = portable_directory()
    receipt = ws.database.parent / "last-update.json"
    return {"version": update.current_version(root) if root else __version__,
            "supervised": bool(root and os.environ.get("TUTOROS_UPDATE_SUPERVISED") == "1"),
            "available": getattr(request.app.state, "latest_version", None),
            "last_update": json.loads(receipt.read_bytes()) if receipt.is_file() else None}
