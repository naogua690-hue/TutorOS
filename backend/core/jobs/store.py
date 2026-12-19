import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4
from weakref import WeakValueDictionary

import aiosqlite

from .models import CreateBatchJobRequest, JobItemResult, JobSnapshot


class AsyncSQLiteStore:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.lock = asyncio.Lock()
        self._publication_locks = WeakValueDictionary()
        self.writer = self.reader = None
        proc = Path("/proc/version")
        if str(db_path).startswith("/mnt/") and proc.exists() and "microsoft" in proc.read_text().lower():
            logging.critical("WSL2 下请将任务数据库放在 Linux 文件系统中，当前挂载盘可能影响 WAL 锁。")

    async def _connect(self):
        db = await aiosqlite.connect(self.db_path, isolation_level=None)
        try:
            db.row_factory = aiosqlite.Row
            for setting in ("busy_timeout=5000", "journal_mode=WAL", "synchronous=NORMAL", "foreign_keys=ON"):
                await db.execute_fetchall(f"PRAGMA {setting}")
            return db
        except BaseException:
            await db.close()
            raise

    async def init_schema(self):
        self.writer = await self._connect()
        try:
            sql = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
            existing = await self.writer.execute_fetchall("PRAGMA table_info(token_usage_logs)")
            if existing and "model" not in {row["name"] for row in existing}:
                from tutoros.database import backup_database
                await asyncio.to_thread(backup_database, self.db_path, prefix="before-batch-usage-model")
            async with self.write_tx() as db:
                for statement in sql.split(";"):
                    if statement.strip():
                        await db.execute(statement)
                columns = await db.execute_fetchall("PRAGMA table_info(token_usage_logs)")
                if "model" not in {row["name"] for row in columns}:
                    await db.execute("ALTER TABLE token_usage_logs ADD COLUMN model TEXT")
            self.reader = await self._connect()
            await self.reader.execute("PRAGMA query_only=ON")
        except BaseException:
            await self.close()
            raise

    async def close(self):
        for db in (self.reader, self.writer):
            if db is not None:
                await db.close()
        self.reader = self.writer = None

    @asynccontextmanager
    async def write_tx(self):
        async with self.lock:
            try:
                await self.writer.execute("BEGIN IMMEDIATE")
                yield self.writer
                await self.writer.commit()
            except BaseException:
                await self.writer.rollback()
                raise

    async def create_job_with_items(self, request: CreateBatchJobRequest):
        job = uuid4().hex
        rows = [(job, it.seq_no, json.dumps(it.payload, ensure_ascii=False)) for it in request.items]
        async with self.write_tx() as db:
            await db.execute("INSERT INTO batch_jobs(job_id,job_type,max_concurrency,total_items) VALUES(?,?,?,?)",
                             (job, request.job_type, request.max_concurrency, len(rows)))
            await db.executemany("INSERT INTO job_items(job_id,seq_no,payload_json) VALUES(?,?,?)", rows)
        return await self.get_job_snapshot(job)

    async def get_job_snapshot(self, job, *, include_items=False):
        sql = "SELECT * FROM batch_jobs WHERE job_id=?"
        if include_items:
            sql = """SELECT b.*, (SELECT json_group_array(json_object(
                'seq_no',seq_no,'title',json_extract(payload_json,'$.exam_title'),'status',status,
                'retry_count',retry_count,'error_message',error_message,'result_json',json(result_json)))
                FROM (SELECT * FROM job_items WHERE job_id=b.job_id ORDER BY seq_no)) AS details
                FROM batch_jobs b WHERE b.job_id=?"""
        rows = await self.reader.execute_fetchall(sql, (job,))
        if not rows:
            raise KeyError(job)
        data = dict(rows[0])
        if include_items:
            data["items"] = json.loads(data.pop("details"))
        return JobSnapshot(**data)

    async def claim_ready_items(self, job, limit=1):
        async with self.write_tx() as db:
            rows = await db.execute_fetchall("""
                UPDATE job_items SET status='RUNNING', next_retry_at=NULL
                WHERE job_id=? AND seq_no IN (
                    SELECT i.seq_no FROM job_items i JOIN batch_jobs b USING(job_id)
                    WHERE i.job_id=? AND i.status='PENDING' AND b.cancel_requested=0
                    AND (next_retry_at IS NULL OR next_retry_at<=?) ORDER BY seq_no LIMIT ?
                ) RETURNING seq_no,payload_json,retry_count""", (job, job, time.time(), limit))
            if rows:
                await db.execute("UPDATE batch_jobs SET status='RUNNING' WHERE job_id=?", (job,))
        return rows

    async def mark_item_completed(self, job, seq, result: JobItemResult):
        payload = json.dumps(result.result_json, ensure_ascii=False, allow_nan=False)
        usage = result.usage
        async with self.write_tx() as db:
            changed = await db.execute("""UPDATE job_items SET status='COMPLETED', result_json=?
                WHERE job_id=? AND seq_no=? AND status='RUNNING'""", (payload, job, seq))
            if changed.rowcount:
                await db.execute("UPDATE batch_jobs SET completed_items=completed_items+1 WHERE job_id=?", (job,))
                await self._record_usage(db, job, seq, usage)

    async def _record_usage(self, db, job, seq, usage):
        if usage is None:
            return
        prior = await db.execute_fetchall("SELECT total_tokens FROM token_usage_logs WHERE job_id=? AND seq_no=?",
                                          (job, seq))
        await db.execute("""INSERT INTO token_usage_logs(job_id,seq_no,prompt_tokens,completion_tokens,total_tokens,model)
            VALUES(?,?,?,?,?,?) ON CONFLICT(job_id,seq_no) DO UPDATE SET prompt_tokens=excluded.prompt_tokens,
            completion_tokens=excluded.completion_tokens,total_tokens=excluded.total_tokens,model=excluded.model""",
                         (job, seq, usage.prompt_tokens, usage.completion_tokens, usage.total_tokens, usage.model))
        delta = usage.total_tokens - (prior[0][0] if prior else 0)
        await db.execute("UPDATE batch_jobs SET total_tokens=total_tokens+? WHERE job_id=?", (delta, job))

    async def schedule_item_retry(self, job, seq, next_retry_at, usage=None):
        async with self.write_tx() as db:
            await self._record_usage(db, job, seq, usage)
            await db.execute("""UPDATE job_items SET status='PENDING', retry_count=retry_count+1,
                next_retry_at=? WHERE job_id=? AND seq_no=? AND status='RUNNING'""", (next_retry_at, job, seq))
            await self._cancel_pending_if_requested(db, job)

    async def mark_item_failed(self, job, seq, code, message, raw_response=None, usage=None):
        async with self.write_tx() as db:
            await self._record_usage(db, job, seq, usage)
            changed = await db.execute("""UPDATE job_items SET status='FAILED',error_code=?,error_message=?,
                raw_response=? WHERE job_id=? AND seq_no=? AND status='RUNNING'""",
                                       (code, message, raw_response, job, seq))
            if changed.rowcount:
                await db.execute("UPDATE batch_jobs SET failed_items=failed_items+1 WHERE job_id=?", (job,))

    async def mark_item_cancelled(self, job, seq, usage=None):
        async with self.write_tx() as db:
            await self._record_usage(db, job, seq, usage)
            changed = await db.execute("""UPDATE job_items SET status='CANCELLED', next_retry_at=NULL
                WHERE job_id=? AND seq_no=? AND status IN ('PENDING','RUNNING')""", (job, seq))
            if changed.rowcount:
                await db.execute("UPDATE batch_jobs SET cancelled_items=cancelled_items+1 WHERE job_id=?", (job,))

    async def _cancel_pending_if_requested(self, db, job):
        changed = await db.execute("""UPDATE job_items SET status='CANCELLED', next_retry_at=NULL
            WHERE job_id=? AND status='PENDING' AND EXISTS
            (SELECT 1 FROM batch_jobs WHERE job_id=? AND cancel_requested=1)""", (job, job))
        if changed.rowcount:
            await db.execute("UPDATE batch_jobs SET cancelled_items=cancelled_items+? WHERE job_id=?",
                             (changed.rowcount, job))

    def publication_lock(self, job):
        # Only the last file publication and cancellation compete. Rendering holds no lock.
        return self._publication_locks.setdefault(job, asyncio.Lock())

    async def request_cancel(self, job):
        async with self.publication_lock(job), self.write_tx() as db:
            await db.execute("""UPDATE batch_jobs SET cancel_requested=1 WHERE job_id=?
                AND status IN ('PENDING','RUNNING')""", (job,))
            await self._cancel_pending_if_requested(db, job)

    async def try_finalize_job(self, job):
        async with self.write_tx() as db:
            rows = await db.execute_fetchall("""UPDATE batch_jobs SET status=CASE WHEN cancel_requested=1
                THEN 'CANCELLED' ELSE 'COMPLETED' END WHERE job_id=? AND status IN ('PENDING','RUNNING')
                AND total_items=completed_items+failed_items+cancelled_items RETURNING *""", (job,))
        return JobSnapshot(**dict(rows[0])) if rows else None

    async def active_job_ids(self):
        return [row[0] for row in await self.reader.execute_fetchall(
            "SELECT job_id FROM batch_jobs WHERE status IN ('PENDING','RUNNING')")]

    async def recover_stale_running_items(self):
        async with self.write_tx() as db:
            await db.execute("""UPDATE job_items SET status='PENDING', crash_recoveries=crash_recoveries+1
                WHERE status='RUNNING'""")
            active = await db.execute_fetchall("SELECT job_id,cancel_requested FROM batch_jobs WHERE status IN ('PENDING','RUNNING')")
            for job, cancel in active:
                if cancel:
                    await self._cancel_pending_if_requested(db, job)
        return [row[0] for row in active]

    async def retry_failed_items(self, job):
        async with self.write_tx() as db:
            changed = await db.execute("""UPDATE job_items SET status='PENDING',retry_count=0,
                next_retry_at=NULL,error_code=NULL,error_message=NULL,raw_response=NULL
                WHERE job_id=? AND status='FAILED'""", (job,))
            if changed.rowcount:
                await db.execute("""UPDATE batch_jobs SET status='PENDING', cancel_requested=0,
                    failed_items=failed_items-? WHERE job_id=?""", (changed.rowcount, job))
        return await self.get_job_snapshot(job)
