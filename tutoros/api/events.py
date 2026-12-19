"""Expose durable worker snapshots without holding a SQLite connection across yields."""
import asyncio
from datetime import datetime, timezone
import json
from time import monotonic

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from tutoros.api.workspace import Local
from tutoros.job_progress import read_from, stage_for
from fastapi.responses import Response
from tutoros.database import connection

router = APIRouter(prefix="/jobs", tags=["jobs"])
TERMINAL = {"done", "failed", "cancelled"}


def snapshot(database, job_id, *, include_card_receipts=False):
    with connection(database) as conn:
        row = conn.execute("""SELECT id,kind,status,progress,error,created_at,started_at,finished_at,
            CASE WHEN ? AND kind IN ('subject_pack','subject_pack_slice') AND json_valid(result)
                 THEN json_extract(result,'$.card_receipts') END AS receipts
            FROM jobs WHERE id=?""", (include_card_receipts, job_id)).fetchone()
    if row is None:
        raise HTTPException(404, "没有找到这项任务。")
    data = dict(row)
    receipts = data.pop("receipts")
    if receipts is not None:
        data["card_receipts"] = json.loads(receipts)
    return data


def elapsed_ms(start, end):
    return max(0, round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000))


def step_data(step, *, end=None, observed_at=None):
    offset, entry = step
    start = entry["time"]
    measured_at = end or observed_at or datetime.now(timezone.utc).isoformat()
    return {"step_id": offset, "stage": entry["stage"], "progress": entry["progress"],
            "step_started_at": start, "step_finished_at": end, "step_elapsed_ms": elapsed_ms(start, measured_at)}


def latest_step(database, job_id, *, through=None):
    offset = 0
    latest = None
    while True:
        entries = read_from(database, job_id, offset)
        for item in entries:
            offset = item[0]
            if through is not None and offset > through:
                return latest
            latest = item
        if len(entries) < 128 or (through is not None and offset >= through):
            return latest


def event_data(row):
    start = datetime.fromisoformat(row["started_at"] or row["created_at"])
    end = datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else datetime.now(timezone.utc)
    stage = row["status"]
    if stage == "running":
        stage = stage_for(row["progress"] or "")
    return {**row, "stage": stage, "elapsed_seconds": max(0, round((end - start).total_seconds(), 3))}


@router.get("/{job_id}")
def status(job_id: int, ws: Local):
    row = snapshot(ws.database, job_id, include_card_receipts=True)
    step = latest_step(ws.database, job_id)
    return {**event_data(row), "latest_step": step_data(step, end=row["finished_at"]) if step else None}


@router.post("/{job_id}/cancel")
def cancel_work(job_id:int,ws:Local):
    from tutoros.jobs import cancel
    return {"cancelled":cancel(ws.database,job_id)}


@router.get("/{job_id}/events")
async def events(job_id: int, ws: Local, request: Request):
    initial = await run_in_threadpool(snapshot, ws.database, job_id)

    cursor = request.headers.get("last-event-id", "")
    if cursor == "end" and initial["status"] in TERMINAL:
        return Response(status_code=204)
    async def stream():
        offset = int(cursor) if cursor.isascii() and cursor.isdecimal() and len(cursor) <= 16 else 0
        row = initial
        step = await run_in_threadpool(latest_step, ws.database, job_id, through=offset) if offset else None
        previous = None
        last_send = monotonic()
        # A late subscriber can recover the enqueue time for work the worker actually claimed.
        if not cursor and row["started_at"] and row["kind"] in ("free_prep", "free_slot_swap"):
            queued = {**row, "status":"queued", "stage":"queued", "elapsed_seconds":0, "started_at":None,
                      "finished_at":None, "progress":"", "error":""}
            yield "id: queued\nevent: progress\ndata: " + json.dumps(queued, ensure_ascii=False) + "\n\n"
        while True:
            entries = await run_in_threadpool(read_from, ws.database, job_id, offset)
            if entries and not row["started_at"]:
                row = await run_in_threadpool(snapshot, ws.database, job_id)
            for offset, entry in entries:
                data = event_data({**row, "status": "running", "finished_at": entry["time"], "error": ""})
                if step:
                    data["completed_step"] = step_data(step, end=entry["time"])
                step = (offset, entry)
                data.update(step_data(step, observed_at=entry["time"]), finished_at=None)
                yield f"id: {offset}\nevent: progress\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"
                last_send = monotonic()
            if len(entries) == 128:
                continue
            if row != previous and (not offset or row["status"] in TERMINAL):
                prefix = "id: end\n" if row["status"] in TERMINAL else ""
                data = event_data(row)
                if prefix and step:
                    data["completed_step"] = step_data(step, end=row["finished_at"])
                yield prefix + "event: progress\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"
                previous = row
                last_send = monotonic()
            if row["status"] in TERMINAL or await request.is_disconnected():
                return
            if monotonic() - last_send >= 12:
                yield ": heartbeat\n\n"
                last_send = monotonic()
            await asyncio.sleep(.35)
            row = await run_in_threadpool(snapshot, ws.database, job_id)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
