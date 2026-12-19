"""持久化后台任务。领取和状态变化由 SQLite 串行化。"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
from typing import Callable

from tutoros import job_progress
from tutoros.ai_task import AITaskError
from tutoros.database import connection
from tutoros.llm import LLMError
from tutoros.students import ensure_job_students, timestamp
from tutoros.subjects import ENGLISH, ENGLISH_PACK, MATH, install_english, require_membership, require_subject

HANDLERS: dict[str, Callable] = {}
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = ROOT / "data" / "tutoros.db"


def _lock_path(db_path) -> Path:
    path = Path(db_path).resolve()
    if path == DEFAULT_DB_PATH.resolve():
        return ROOT / ".tmp" / "worker.lock"
    return path.with_name(path.name + ".worker.lock")


@contextmanager
def worker_lock(db_path, *, create=True):
    """返回是否拿到进程锁。退出或进程崩溃时由系统释放。"""
    path = _lock_path(db_path)
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock = path.open("a+b" if create else "r+b")
    except FileNotFoundError:
        if create:
            raise
        yield True  # 未创建锁文件，当前没有后台进程
        return
    with lock:
        if os.name == "nt":
            import msvcrt

            def change_lock(acquire):
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def change_lock(acquire):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN)
        try:
            change_lock(True)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            yield False
        else:
            try:
                yield True
            finally:
                change_lock(False)


def mark_worker_heartbeat(db_path) -> None:
    with connection(db_path) as conn:
        conn.execute("""INSERT INTO worker_state(id,pid,heartbeat_at) VALUES (1,?,?)
                        ON CONFLICT(id) DO UPDATE SET pid=excluded.pid,heartbeat_at=excluded.heartbeat_at""",
                     (os.getpid(), timestamp()))


def worker_alive(db_path, *, within=15) -> bool:
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=within)).isoformat(timespec="microseconds")
    with connection(db_path) as conn:
        state = conn.execute("SELECT heartbeat_at FROM worker_state WHERE id=1").fetchone()
        if state is None:
            return False
        fresh = state["heartbeat_at"] and state["heartbeat_at"] >= cutoff
        busy = not fresh and conn.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone()
    if not (fresh or busy):
        return False
    # 同步任务等待外部响应时可能不更新心跳。检查锁也能及时识别刚退出的进程。
    with worker_lock(db_path, create=False) as available:
        return not available


def register(kind):
    def decorator(handler):
        HANDLERS[kind] = handler
        return handler
    return decorator


def enqueue(db_path, kind, params, *, dedupe_key="", once=False, reuse_completed=False, inline=False) -> int:
    if kind == "free_prep":
        params = {key: value for key, value in params.items()
                  if key not in ("_exam_requests", "_worker_job_id", "_exam_grades", "_exam_limit")}
        params["_exam_requests"] = []
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_job_students(conn, params)
        subject_id = params.get("subject_id")
        reference = None
        if kind in {"free_prep", "free_slot_swap"}:
            subject_id, reference = _paper_context(conn, params)
        elif subject_id is not None:
            require_subject(conn, subject_id)
        if kind == "free_prep":
            from tutoros.free_exam import exam_grades, job_exam_spec

            params["_exam_grades"] = exam_grades(conn, params.get("students", ()))
            if params.get("unified_paper"):
                full = params.get("paper_mode") == "full" or params.get("math_format") == "full"
                params["_exam_limit"] = 15 if full else 5
            elif subject_id == MATH:
                from tutoros.math_exam import exam_format
                from tutoros.math_sources import source_options

                manifest = conn.execute("SELECT manifest FROM subject_packs WHERE id=? AND version=? AND manifest_sha256=?",
                                        reference).fetchone()
                format = exam_format(json.loads(manifest[0]).get("assessments", {}) if manifest else {},
                                     params.get("brief"), params.get("math_format"))
                if not format or not isinstance(params.get("brief"), str) or not params["brief"].strip():
                    raise ValueError("请启用数学卷型并填写组卷要求。")
                if params.get("revises_job_id") or params.get("revision_action"):
                    raise ValueError("数学修订请从当前卷面使用独立换题。")
                params.update(math_format=format, math_sources=source_options(params.get("math_sources")),
                              _exam_limit=15 if format == "full" else 5)
            elif subject_id == ENGLISH:
                full = params["paper_mode"] == "full" if params.get("preview_first") else job_exam_spec(conn, params)
                params["_exam_limit"] = 15 if full else 5
            else:
                import re
                from tutoros.subject_packs import active_pack
                selected = params.get("template")
                total = 0
                if selected:
                    pack = active_pack(db_path, subject_id, reference=reference) if reference else None
                    presets = pack.section("assessments", {}) if pack else {}
                    if selected not in presets:
                        raise ValueError("组卷模板已更新，请重新选择。")
                    total = sum(row["count"] * row["score"] for row in presets[selected].get("sections", []))
                full = total == 100 or (not selected and re.search(r"(?<!\d)100\s*分", params.get("brief", "")))
                params["_exam_limit"] = 15 if full else 5
            if (parent := params.get("revises_job_id")) and not params.get("revision_action"):
                root, root_params = original_paper(conn, parent)
                if _paper_limit(conn, root, root_params) != params["_exam_limit"]:
                    params.pop("revises_job_id")
        if dedupe_key:
            existing = conn.execute(
                """SELECT id FROM jobs WHERE dedupe_key=? AND
                    (subject_id IS ? OR (?='english' AND subject_id IS NULL)) AND (? OR status IN ('queued','running')
                   OR (? AND status='done' AND json_extract(params,'$.archived_at') IS NULL))
                   ORDER BY id DESC LIMIT 1""", (dedupe_key, subject_id, subject_id, once, reuse_completed),
            ).fetchone()
            if existing is not None:
                return existing["id"]
        return conn.execute(
            "INSERT INTO jobs(kind,status,params,dedupe_key,created_at,subject_id,pack_ref) VALUES (?,?,?,?,?,?,?)",
            (kind, "running" if inline else "queued", json.dumps(params, ensure_ascii=False), dedupe_key, timestamp(), subject_id,
             json.dumps(reference) if reference else None),
        ).lastrowid


def _paper_context(conn, params):
    subject = params.get("subject_id")
    pinned = None
    legacy_parent = False
    if parent_id := params.get("revises_job_id") or params.get("paper_id"):
        row = conn.execute("SELECT subject_id,pack_ref FROM jobs WHERE id=? AND kind='free_prep'", (parent_id,)).fetchone()
        if row is not None:
            inherited = row["subject_id"] or ENGLISH
            if subject not in (None, inherited):
                raise ValueError("修订稿不能跨学科。")
            subject = inherited
            pinned = json.loads(row["pack_ref"]) if row["pack_ref"] else None
            legacy_parent = pinned is None
    if sid := params.get("session_id"):
        row = conn.execute("SELECT subject_id FROM sessions WHERE id=?", (sid,)).fetchone()
        if row is not None:
            inherited = row["subject_id"] or ENGLISH
            if subject not in (None, inherited):
                raise ValueError("备课稿与课次的学科不一致。")
            subject = inherited
    subject = subject or ENGLISH
    if subject == ENGLISH:
        install_english(conn)
    if subject != ENGLISH or params.get("subject_id") is not None or params.get("session_id") is not None:
        require_membership(conn, params.get("students", ()), subject)
    if pinned is None:
        if isinstance(params.get("pack_ref"), (list, tuple)) and len(params["pack_ref"]) == 3:
            row = conn.execute("""SELECT id,version,manifest_sha256 FROM subject_packs
                                  WHERE subject_id=? AND id=? AND version=? AND manifest_sha256=?""",
                               (subject, *params["pack_ref"])).fetchone()
            if row is None:
                raise ValueError("找不到该批次锁定的学科包版本。")
            pinned = list(row)
        elif legacy_parent and subject == ENGLISH:
            pinned = list(conn.execute("""SELECT id,version,manifest_sha256 FROM subject_packs
                                           WHERE id=? AND version=?""", ENGLISH_PACK).fetchone())
        else:
            row = conn.execute("""SELECT p.id,p.version,p.manifest_sha256 FROM subjects s
                  JOIN subject_packs p ON (p.id,p.version)=(s.pack_id,s.pack_version) WHERE s.id=?""", (subject,)).fetchone()
            if row is None and subject in (ENGLISH, MATH) and not params.get("unified_paper"):
                raise ValueError("请先导入当前学科的技能包。")
            pinned = list(row) if row else None
    return subject, pinned


def original_paper(conn, job_id):
    while True:
        row = conn.execute("SELECT params FROM jobs WHERE id=? AND kind='free_prep'", (job_id,)).fetchone()
        if row is None:
            raise ValueError("找不到本卷原任务。")
        params = json.loads(row["params"])
        parent = params.get("revises_job_id")
        if parent is None:
            return job_id, params
        if type(parent) is not int or parent >= job_id:
            raise ValueError("备课修订来源无效。")
        job_id = parent


def _paper_limit(conn, root, params):
    from tutoros.free_exam import job_exam_spec

    if "_exam_limit" in params:
        return params["_exam_limit"]
    if params.get("paper_mode") == "full":
        return 15
    if params.get("paper_mode") == "custom":
        return 5
    saved = conn.execute("SELECT result FROM jobs WHERE id=?", (root,)).fetchone()[0]
    material = json.loads(saved).get("material") if saved else None
    if material is not None:
        return 15 if material.get("exam_spec") else 5
    return 15 if job_exam_spec(conn, params) else 5


class ExamBudget:
    """One persistent reservation per outbound call, shared across a paper's revisions."""

    def __init__(self, db_path, job_id):
        self.db_path = db_path
        self.job_id = job_id
        with connection(db_path) as conn:
            self.root, params = original_paper(conn, job_id)
            self.limit = _paper_limit(conn, self.root, params)
        self.used = self._used(params["_exam_requests"]) if "_exam_requests" in params else None

    @staticmethod
    def _used(requests):
        # Retain stable request numbers, including rejected requests with concurrent reservations.
        return sum(entry.get("outcome") != "flash_rejected" for entry in requests)

    def remaining(self):
        with connection(self.db_path) as conn:
            raw = conn.execute("SELECT json_extract(params,'$._exam_requests') FROM jobs WHERE id=?",
                               (self.root,)).fetchone()[0]
        return self.limit - self._used(json.loads(raw)) if raw is not None else 0

    def reserve(self, purpose, model):
        with connection(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT json_extract(params,'$._exam_requests') FROM jobs WHERE id=?", (self.root,)).fetchone()
            if row[0] is None:
                raise LLMError("旧卷缺少完整调用记录，请从原稿查看或另建新卷。")
            requests = json.loads(row[0])
            if self._used(requests) >= self.limit:
                raise LLMError(f"本卷已用完 {self.limit} 次模型请求额度，可查看已有内容。")
            entry = json.dumps({"job_id": self.job_id, "purpose": purpose, "model": model,
                                "time": timestamp(), "outcome": "unknown"}, ensure_ascii=False)
            conn.execute("UPDATE jobs SET params=json_insert(params,'$._exam_requests[#]',json(?)) WHERE id=?",
                         (entry, self.root))
        return {"root_job_id": self.root, "job_id": self.job_id, "request_number": len(requests) + 1}

    def finish(self, receipt, *, outcome, duration_ms, prompt_tokens=None, completion_tokens=None):
        path = f"$._exam_requests[{receipt['request_number'] - 1}]"
        with connection(self.db_path) as conn:
            conn.execute(
                """UPDATE jobs SET params=json_set(params, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) WHERE id=?""",
                (path + ".outcome", outcome, path + ".duration_ms", duration_ms,
                 path + ".prompt_tokens", prompt_tokens, path + ".completion_tokens", completion_tokens,
                 path + ".served_model", receipt.get("served_model"), path + ".total_tokens",
                 receipt.get("total_tokens"), self.root),
            )


def _job(row) -> dict:
    result = dict(row)
    result["params"] = json.loads(result["params"])
    result["result"] = json.loads(result["result"]) if result["result"] else {}
    return result


def claim_next(db_path) -> dict | None:
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
        if row is None:
            return None
        now = timestamp()
        conn.execute("UPDATE jobs SET status='running',started_at=?,heartbeat_at=? WHERE id=?", (now, now, row["id"]))
        return _job(conn.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())


def run_next(db_path) -> bool:
    job = claim_next(db_path)
    if job is None:
        return False

    def progress(text):
        job_progress.record(job_progress.stage_for(text), text)
        with connection(db_path) as conn:
            if conn.execute("SELECT status FROM jobs WHERE id=?", (job["id"],)).fetchone()[0] != "running":
                raise ValueError("教师已取消任务。")
            conn.execute("UPDATE jobs SET progress=?,heartbeat_at=? WHERE id=? AND status='running'",
                         (text, timestamp(), job["id"]))

    result, error = "", ""
    try:
        handler = HANDLERS.get(job["kind"])
        if handler is None:
            raise ValueError("当前版本不支持这个任务，请确认 TutorOS 版本后重新发起。")
        if job["kind"] in ("free_prep", "free_slot_swap"):
            job["params"]["_worker_job_id"] = job["id"]
            job["params"]["subject_id"] = job["subject_id"] or ENGLISH
            job["params"]["pack_ref"] = json.loads(job["pack_ref"]) if job["pack_ref"] else None
        with job_progress.active(Path(db_path), job["id"]):
            output = handler(db_path, job["params"], progress)
        if not isinstance(output, dict):
            raise TypeError("后台任务应返回字典")
        result = json.dumps(output, ensure_ascii=False)
        status = "done"
    except (LLMError, ValueError, AITaskError) as exc:
        status, error = "failed", str(exc)
    except Exception as exc:
        status, error = "failed", f"任务运行失败（{type(exc).__name__}）。请检查后重新发起。"
    with connection(db_path) as conn:
        if status == "failed" and job["kind"] == "free_prep" and job["params"].get("unified_paper"):
            from tutoros.paper_generation import restore_checkpoint
            if restore_checkpoint(conn, job["id"], error):
                return True
        if job["kind"] in ("subject_pack", "subject_pack_slice"):
            saved = conn.execute("SELECT result FROM jobs WHERE id=?", (job["id"],)).fetchone()[0]
            receipts = json.loads(saved or "{}").get("card_receipts")
            if receipts is not None:
                result = json.dumps({**json.loads(result or "{}"), "card_receipts": receipts}, ensure_ascii=False)
        conn.execute(
            "UPDATE jobs SET status=?,result=?,error=?,finished_at=? WHERE id=? AND status='running'",
            (status, result, error, timestamp(), job["id"]),
        )
    return True


def cancel(db_path, job_id) -> bool:
    with connection(db_path) as conn:
        if conn.execute("SELECT 1 FROM jobs WHERE id=? AND status='running' AND kind='free_prep'", (job_id,)).fetchone():
            from tutoros.paper_generation import restore_checkpoint
            if restore_checkpoint(conn, job_id, "已停止生成，先前内容已保留。"):
                return True
        return conn.execute("UPDATE jobs SET status='cancelled',finished_at=? WHERE id=? AND (status='queued' OR (status='running' AND kind IN ('subject_pack','subject_pack_slice','free_prep','free_slot_swap','exam_scan','exam_study','import_pdf','draft_card','fill_point','class_retest_variant','report_polish','lesson_note_parse','question_quality','math_fill_missing','language_review','paper_generation')))",
                            (timestamp(), job_id)).rowcount == 1


def list_jobs(db_path, *, active_only=False, limit=30) -> list[dict]:
    sql = "SELECT * FROM jobs"
    if active_only:
        sql += " WHERE status IN ('queued','running')"
    with connection(db_path) as conn:
        return [_job(row) for row in conn.execute(sql + " ORDER BY id DESC LIMIT ?", (limit,))]


def recover_stale(db_path) -> int:
    """仅由持有独占工作锁的进程调用；中断任务标失败，不自动重试。"""
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(timespec="microseconds")
    with connection(db_path) as conn:
        from tutoros.paper_generation import restore_checkpoint
        for row in conn.execute("""SELECT id FROM jobs WHERE kind='free_prep' AND status='running'
                AND dedupe_key NOT LIKE 'batch-exam:%' AND (heartbeat_at IS NULL OR heartbeat_at < ?)
                AND json_extract(params,'$.unified_paper')=1""", (cutoff,)).fetchall():
            restore_checkpoint(conn, row[0], "任务中断，已恢复上次保存的稿件。")
        return conn.execute(
            """UPDATE jobs SET status='failed',error='上次运行被中断，请重新发起',finished_at=?
               WHERE status='running' AND dedupe_key NOT LIKE 'batch-exam:%' AND (heartbeat_at IS NULL OR heartbeat_at < ?)""",
            (timestamp(), cutoff),
        ).rowcount
