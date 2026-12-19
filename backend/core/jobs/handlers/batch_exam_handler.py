import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError, URLError
from uuid import uuid4

from pydantic import Field, ValidationError

from tutoros.ai_task import AITaskError
from backend.app.schemas.paper_engine import PaperInput
from tutoros.database import connection
from tutoros.free_documents import standalone_files
from tutoros.free_prep import free_prep_job
from tutoros.jobs import enqueue
from tutoros.library_jobs import _client
from tutoros.students import timestamp

from ..models import JobItemResult, TokenUsage
from ..runner import JobExecutionError, JobHandler


class ExamInput(PaperInput):
    subject_id: str = Field(default="english", min_length=1, max_length=64)
    exam_title: str = Field(min_length=1, max_length=160)
    scope: str = ""
    difficulty: str = ""
    review_model: str | None = None
    output_dir: Path | None = None
    preview_first: bool = True
    paper_mode: Literal["full", "custom"] = "full"
    pack_ref: list[str] | None = None


def generation_error(exc):
    cause = exc
    while cause is not None:
        if isinstance(cause, HTTPError):
            return JobExecutionError(f"HTTP_{cause.code}", str(exc),
                                     retryable=cause.code == 429 or 500 <= cause.code < 600)
        if isinstance(cause, (TimeoutError, URLError, ConnectionError)):
            return JobExecutionError("NETWORK", str(exc), retryable=True)
        if isinstance(cause, json.JSONDecodeError):
            return JobExecutionError("INVALID_JSON", str(cause), raw_response=cause.doc)
        if isinstance(cause, AITaskError):
            return JobExecutionError("INVALID_OUTPUT", str(cause), raw_response=cause.last_text)
        cause = cause.__cause__ or cause.__context__
    if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):
        return JobExecutionError("INVALID_INPUT", str(exc), raw_response=str(exc))
    return JobExecutionError.classify(exc)


def ledger_usage(params):
    rows = [r for r in params["_exam_requests"] if r.get("outcome") not in ("failed", "unknown")
            or any(r.get(k) is not None for k in ("prompt_tokens", "completion_tokens", "total_tokens"))]
    known = [r for r in rows if r.get("prompt_tokens") is not None and r.get("completion_tokens") is not None]
    models = dict.fromkeys(r.get("served_model") or r["model"] for r in rows)
    return TokenUsage(complete=len(rows) == len(known), model=", ".join(models) or None,
                      prompt_tokens=sum(r["prompt_tokens"] for r in known),
                      completion_tokens=sum(r["completion_tokens"] for r in known),
                      total_tokens=sum(r["total_tokens"] if r.get("total_tokens") is not None else
                                       (r.get("prompt_tokens") or 0) + (r.get("completion_tokens") or 0) for r in rows))


class BatchExamHandler(JobHandler):
    job_type = "batch_exam_generate"

    def __init__(self, database, store):
        self.database = Path(database)
        self.store = store
        self.export_sem = asyncio.Semaphore(2)

    async def execute_item(self, job_id, seq_no, payload):
        item_id = f"{job_id}-{seq_no}"
        try:
            return await self.execute(payload, item_id=item_id, job_id=job_id)
        except Exception as exc:
            error = generation_error(exc) if not isinstance(exc, JobExecutionError) else exc
            rows = await self.store.reader.execute_fetchall("SELECT params FROM jobs WHERE dedupe_key=?",
                                                           ("batch-exam:" + item_id,))
            if rows:
                usage = ledger_usage(json.loads(rows[0][0]))
                if usage.model is not None:
                    error.usage = usage
            raise error

    async def _check_cancel(self, job_id):
        if job_id and (await self.store.get_job_snapshot(job_id)).cancel_requested:
            raise JobExecutionError("CANCEL_REQUESTED", "批次已取消，停止导出。")

    async def execute(self, payload, *, item_id=None, job_id=None):
        try:
            spec = ExamInput.model_validate(payload)
        except ValidationError as exc:
            raise JobExecutionError("INVALID_INPUT", "请核对试卷参数。",
                                    raw_response=exc.json(include_input=False)) from exc
        # Explicit output_dir is the archived direct-to-files API; all interactive jobs own a paper.
        if spec.output_dir and "preview_first" not in spec.model_fields_set:
            spec.preview_first = False
        item_id = item_id or uuid4().hex
        directory = spec.output_dir or self.database.parent / "batch-exams"
        if not spec.preview_first:
            if not directory.is_absolute() or ".." in directory.parts or "\x00" in str(directory):
                raise JobExecutionError("INVALID_INPUT", "请填写不含上级回退段的绝对目录。", raw_response=str(directory))
            try:
                await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
            except (OSError, ValueError) as exc:
                raise JobExecutionError("INVALID_INPUT", "输出目录无效或无法创建。", raw_response=str(directory)) from exc
        try:
            material, usage = await asyncio.to_thread(self._generate, spec, item_id, job_id)
        except JobExecutionError:
            raise
        except Exception as exc:
            raise generation_error(exc) from exc
        if spec.preview_first:
            with connection(self.database) as db:
                paper = db.execute("SELECT id FROM jobs WHERE dedupe_key=?", ("batch-exam:" + item_id,)).fetchone()[0]
            return JobItemResult(result_json={"paper_id": paper, "exam_title": spec.exam_title,
                                             "paper_mode": spec.paper_mode, "subject_id": spec.subject_id,
                                             "draft_status": material.get("draft_status"), "usage_complete": usage.complete}, usage=usage)
        try:
            async with self.export_sem:
                await self._check_cancel(job_id)
                editions, count = await asyncio.to_thread(self._render, material)
                async with self.store.publication_lock(job_id or item_id):
                    await self._check_cancel(job_id)
                    paths = await asyncio.to_thread(self._publish, directory, item_id, material, editions, count)
        except ValueError as exc:
            # A rejected paper needs a new draft on manual retry. I/O failures reuse the saved draft.
            await asyncio.to_thread(self._invalidate_draft, item_id, str(exc))
            raise JobExecutionError("EXPORT_CONTENT", str(exc)) from exc
        paths["usage_complete"] = usage.complete
        return JobItemResult(result_json=paths, usage=usage)

    def _invalidate_draft(self, item_id, message):
        with connection(self.database) as db:
            db.execute("UPDATE jobs SET status='failed',error=? WHERE dedupe_key=?",
                       (message, "batch-exam:" + item_id))

    def _generate(self, spec, item_id, job_id):
        def check_before_request():
            with connection(self.database) as db:
                if db.execute("SELECT cancel_requested FROM batch_jobs WHERE job_id=?", (job_id,)).fetchone()[0]:
                    raise JobExecutionError("CANCEL_REQUESTED", "批次已取消，停止后续模型调用。")

        if spec.preview_first:
            from tutoros.api.prep import paper_params
            from tutoros.paper_generation import PaperClient
            body = PaperInput.model_validate(spec.model_dump(include=set(PaperInput.model_fields)))
            params = paper_params(body, self.database)
            params.update(exam_title=spec.exam_title, scope=spec.scope, difficulty=spec.difficulty)
            if spec.pack_ref is not None:
                params["pack_ref"] = list(spec.pack_ref)
            client = PaperClient(self.database, params, check_before_request if job_id else None)
        else:
            # Legacy file output only. No web form selects this mode.
            client = _client(self.database)
            client.minimum_request_timeout = 120
            if job_id:
                client.before_request = check_before_request
            settings = client.settings
            client.settings = replace(settings,
                                      model=(spec.model or "").strip() or settings.model,
                                      review_model=(spec.review_model or "").strip() or settings.review_model)
            params = spec.model_dump(include=set(PaperInput.model_fields), exclude_none=True)
            params["brief"] = "\n".join(filter(None, ["请生成独立作答的试卷。", spec.brief, spec.scope, spec.difficulty]))
            params.update(enable_blind_review=False, exam_title=spec.exam_title, scope=spec.scope, difficulty=spec.difficulty)
            if "paper_mode" in spec.model_fields_set:
                params["paper_mode"] = spec.paper_mode
            elif spec.subject_id == "english":
                from tutoros.free_short import short_practice_spec
                from tutoros.spec_exam import infer_paper_mode

                if short_practice_spec(spec.brief) is not None:
                    params.pop("paper_mode", None)
                else:
                    params["paper_mode"] = infer_paper_mode("\n".join(filter(None, [spec.exam_title, spec.scope, spec.brief])))
            elif spec.math_format:
                params.pop("paper_mode", None)
            else:
                from tutoros.spec_exam import infer_paper_mode

                params["paper_mode"] = infer_paper_mode("\n".join(filter(None, [spec.exam_title, spec.scope, spec.brief])))
        paper = enqueue(self.database, "free_prep", params, dedupe_key="batch-exam:" + item_id, once=True, inline=True)
        with connection(self.database) as db:
            row = db.execute("SELECT params,pack_ref,result,status FROM jobs WHERE id=?", (paper,)).fetchone()
            params = json.loads(row["params"])
            if row["status"] == "done":
                return json.loads(row["result"])["material"], ledger_usage(params)
            if spec.preview_first and job_id:
                params["_batch_item"] = [job_id, int(item_id.rsplit("-", 1)[-1])]
            if spec.preview_first and row["result"]:
                params["_checkpoint"] = json.loads(row["result"]).get("material")
            params.update(_worker_job_id=paper, pack_ref=json.loads(row["pack_ref"]) if row["pack_ref"] else None)
            db.execute("UPDATE jobs SET status='running', error='' WHERE id=?", (paper,))
        try:
            def progress(message):
                if job_id:
                    check_before_request()
                with connection(self.database) as db:
                    db.execute("UPDATE jobs SET progress=?,heartbeat_at=? WHERE id=?", (message, timestamp(), paper))

            result = free_prep_job(self.database, params, progress, client=client)
            material = result["material"]
            if not spec.preview_first:
                material["title"] = result["summary"] = spec.exam_title
            if not spec.preview_first and material.get("release_errors"):
                raise ValueError("试卷仍有阻断问题：" + str(material["release_errors"]))
            with connection(self.database) as db:
                params = json.loads(db.execute("SELECT params FROM jobs WHERE id=?", (paper,)).fetchone()[0])
                usage = ledger_usage(params)
                db.execute("UPDATE jobs SET result=?,status='done',finished_at=? WHERE id=?",
                           (json.dumps(result, ensure_ascii=False), timestamp(), paper))
            return material, usage
        except Exception as exc:
            with connection(self.database) as db:
                status = "cancelled" if isinstance(exc, JobExecutionError) and exc.code == "CANCEL_REQUESTED" else "failed"
                if spec.preview_first:
                    from tutoros.paper_generation import restore_checkpoint
                    if restored := restore_checkpoint(db, paper, str(exc)):
                        if status != "cancelled":
                            params = json.loads(db.execute("SELECT params FROM jobs WHERE id=?", (paper,)).fetchone()[0])
                            return restored, ledger_usage(params)
                        status = "done"
                db.execute("UPDATE jobs SET status=?,error=?,finished_at=? WHERE id=?",
                           (status, str(exc), timestamp(), paper))
            raise

    def _render(self, material):
        editions = standalone_files(self.database, material, audiences=("student", "teacher"))
        count = len(material["math_items"]) if "math_items" in material else sum(
            len(b.get("questions", ())) + len(b.get("entries", ())) + int(
                bool(b.get("instruction")) and b.get("type") not in ("题库", "讲解", "词测"))
            for c in material["chapters"] for b in c["blocks"])
        if not count:
            raise ValueError("试卷中没有可作答的题目。")
        return editions, count

    def _publish(self, directory, item_id, material, editions, count):
        temps = {role: directory / f".tmp_{item_id}_{role}.docx" for role in editions}
        finals = {role: directory / f"paper-{item_id}-{role}.docx" for role in editions}
        published = []
        try:
            for role, data in editions.items():
                from tutoros.word_edition import render_saved_word
                temps[role].write_bytes(render_saved_word(data))
            for role, path in finals.items():
                os.replace(temps[role], path)
                published.append(path)
        except OSError:
            for path in published:
                path.unlink(missing_ok=True)
            raise
        finally:
            for temp in temps.values():
                temp.unlink(missing_ok=True)
        return {"exam_title": material["title"], "question_count": count,
                **{f"{role}_docx_path": str(p) for role, p in finals.items()}}
