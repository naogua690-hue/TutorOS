"""Optional v3 worker progress journal. Legacy workers keep their existing SQLite progress text."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os

_active = ContextVar("tutoros_active_job_events", default=None)
_running = ContextVar("tutoros_running_job", default=None)


def current_job_id():
    current = _running.get()
    return current[1] if current else None


def journal_path(db, job):
    return db.parent / (db.name + ".progress") / f"{job}.jsonl"


@contextmanager
def active(db, job):
    path = journal_path(db, job)
    token = _active.set(path)
    current = _running.set((db,job))
    try:
        yield
    finally:
        _active.reset(token)
        _running.reset(current)


preview_control=ContextVar("teacher_preview_cancel",default=None)


class PreviewCancelled(Exception):
    pass


def check_cancelled():
    flag=preview_control.get()
    if flag is not None and flag.is_set():
        raise PreviewCancelled("已取消本次处理。")
    current = _running.get()
    if current is not None:
        from tutoros.database import connection
        db,ident = current
        with connection(db) as conn:
            row=conn.execute("SELECT status FROM jobs WHERE id=?", (ident,)).fetchone()
        if row and row[0]=="cancelled":
            raise ValueError("教师已取消任务。")


def record(stage, message):
    path = _active.get()
    if path is None:
        return
    event = {"stage": stage, "progress": message, "time": datetime.now(timezone.utc).isoformat()}
    try:
        path.parent.mkdir(exist_ok=True)
        with path.open("ab") as stream:
            stream.write(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n")
    except OSError:
        # SQLite remains the authoritative job status if the optional journal cannot be written.
        pass


def save_card_receipt(conn, receipt):
    """Called inside the same transaction as the unit's card and history inserts."""
    current = _running.get()
    if current is None:
        return
    _, job = current
    receipt = {**receipt, "time": datetime.now(timezone.utc).isoformat()}
    conn.execute("""UPDATE jobs SET result=json_insert(coalesce(nullif(result,''),'{}'),
        '$.card_receipts',json('[]'),'$.card_receipts[#]',json(?)) WHERE id=?""",
        (json.dumps(receipt), job))


def stage_for(message):
    if message.startswith(("正在出题", "正在补齐缺题", "正在按教学要求编排章节")):
        return "drafting"
    if message.startswith(("数学独立盲解", "正在审阅", "正在核对整卷客观题答案")):
        return "blind_reviewing"
    return "running"


def read_from(db, job, offset):
    try:
        with journal_path(db, job).open("rb") as stream:
            if offset > stream.seek(0, os.SEEK_END):
                offset = 0
            stream.seek(offset)
            result = []
            for _ in range(128):
                raw = stream.readline()
                if not raw.endswith(b"\n"):
                    break
                offset = stream.tell()
                try:
                    result.append((offset, json.loads(raw)))
                except (ValueError, UnicodeError):
                    continue
            return result
    except FileNotFoundError:
        return []
