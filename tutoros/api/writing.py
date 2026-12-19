"""In-process Zhejiang writing routes. Only opaque student IDs enter writing.db."""
import asyncio
import json
import os
import sqlite3
from collections import Counter
from contextvars import ContextVar
from dataclasses import replace
from contextlib import closing
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field
from writing_engine.schemas import EvaluationResult, SubmissionAccepted
from writing_engine.config import EngineConfig, LLMConfig
from writing_engine.engine import CoreWritingEngine
from writing_engine.repository import WritingRepository
from writing_engine.anchor_service import ReferenceAnchorService
from writing_engine.llm_gateway import GatewayError
from writing_engine.router import create_writing_router
from writing_engine.schemas import EvaluateRequest

from tutoros.llm import load_settings, models_for_request
from tutoros.runtime_database import WORKTREE

TRACK = "zhejiang_highschool"


def model_config(database):
    settings = load_settings(WORKTREE, database)
    if settings:
        return LLMConfig(model=models_for_request(settings, "writing_evaluation"), api_key=settings.api_key,
                         base_url=settings.base_url, timeout=settings.timeout, max_tokens=settings.max_tokens)
    config = LLMConfig.from_env()
    if not os.getenv('WRITING_LLM_MODEL') and os.getenv('OPENAI_MODEL'):
        config = replace(config, model=os.environ['OPENAI_MODEL'])
    # OpenAI-compatible local servers often ignore the SDK's required bearer token.
    if not config.api_key and urlsplit(config.base_url or "").hostname in {"localhost", "127.0.0.1", "::1"}:
        config = replace(config, api_key="local")
    return config


class TeacherSubmission(EvaluateRequest):
    student_id: Annotated[str, Field(min_length=1, max_length=100)] | None = None


class RequestModelConfig:
    """The SDK reads model settings from the current submission, including its background worker."""
    def __init__(self):
        self.current = ContextVar("writing_model_config", default=LLMConfig())

    def __getattr__(self, key):
        return getattr(self.current.get(), key)


from writing_engine.llm_gateway import LLMGateway


class WritingGateway(LLMGateway):
    def __init__(self,config):
        super().__init__(config)
        self.rubric=ContextVar("writing_rubric",default="")
        self.control=ContextVar("writing_control",default=None)

    async def complete_json(self,schema,**options):
        control=self.control.get()
        if control and control.is_set():
            raise asyncio.CancelledError
        if schema.__name__=="ScoringResponse" and self.rubric.get():
            options["system"] += "\n"+self.rubric.get()
        result=await super().complete_json(schema,**options)
        if control and control.is_set():
            raise asyncio.CancelledError
        return result


def install(app, database):
    path = database.with_name("writing.db")
    if path.resolve() == database.resolve() or path.is_symlink() or (path.exists() and path.stat().st_nlink > 1):
        raise ValueError("写作数据库必须是独立文件。")
    config = RequestModelConfig()
    gateway=WritingGateway(config)
    controls={}
    engine = create_writing_router(path, config, default_track=TRACK)
    repo=WritingRepository(path)
    evaluator=CoreWritingEngine(EngineConfig(db_path=path,llm_config=config,default_track=TRACK),
        gateway=gateway,repository=repo,anchor_service=ReferenceAnchorService(repo,gateway))
    submission_route = next(route for route in engine.routes if route.path == '/api/v1/writing/evaluate')
    engine.routes.remove(submission_route)
    app.include_router(engine)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS teacher_writing_students (
                submission_id TEXT PRIMARY KEY REFERENCES writing_submissions(id), student_id TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS teacher_writing_student ON teacher_writing_students(student_id);
        """)
    routes = APIRouter(prefix="/api/v1/writing")
    async def execute(ident):
        request=await asyncio.to_thread(repo.claim,ident)
        if request is None:
            return None
        async def extracting(usage):
            await asyncio.to_thread(repo.start_extraction,ident,usage)
        try:
            result=await evaluator.evaluate(request,ident,on_extracting=extracting)
            return await asyncio.to_thread(repo.finish,result)
        except GatewayError as exc:
            await asyncio.to_thread(repo.fail,ident,str(exc),exc.usage)
        except asyncio.CancelledError:
            await asyncio.to_thread(repo.fail,ident,"教师已取消本次批改。")
            raise
        except Exception:
            await asyncio.to_thread(repo.fail,ident,"批改未完成，请查看模型设置。")
        return None

    @routes.post("/evaluate", response_model=EvaluationResult, responses={202: {"model": SubmissionAccepted}})
    async def evaluate(body: TeacherSubmission, background_tasks: BackgroundTasks, sync: bool = False):
        config.current.set(model_config(database))
        request = EvaluateRequest.model_validate(body.model_dump(exclude={"student_id"}))
        from tutoros.subject_rules import RuleCompiler,read_rules
        from tutoros.free_prep import _redactions
        from tutoros.prep import replace_text
        rubric=RuleCompiler.compile(read_rules(database,"english"),"",[],task="writing_rubric")
        gateway.rubric.set(replace_text(rubric,_redactions(database)))
        resolved=evaluator.resolve_request(request)
        accepted=await asyncio.to_thread(repo.create_submission,resolved)
        submission_id=accepted.id
        if body.student_id is not None:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("INSERT INTO teacher_writing_students VALUES (?,?)", (submission_id, body.student_id))
        event=asyncio.Event()
        controls[submission_id]=event
        async def process():
            token=gateway.control.set(event)
            try:
                if not event.is_set():
                    return await execute(submission_id)
            except asyncio.CancelledError:
                if not event.is_set():
                    raise
            finally:
                controls.pop(submission_id,None)
                gateway.control.reset(token)
        if sync:
            result=await process()
            if result is None:
                failed=await asyncio.to_thread(repo.get_submission,submission_id)
                raise HTTPException(502,detail={"id":submission_id,"error":failed.error})
            return result
        background_tasks.add_task(process)
        return JSONResponse(accepted.model_dump(),status_code=202)

    @routes.post("/submissions/{ident}/cancel")
    async def cancel(ident:str):
        message="教师已取消本次批改。"
        with closing(sqlite3.connect(path)) as db,db:
            changed=db.execute("""UPDATE writing_submissions SET status='failed',error=?,error_message=?,
                updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE id=? AND status IN ('pending','scoring','extracting')""",(message,message,ident)).rowcount
            if changed:
                db.execute("UPDATE evaluation_runs SET finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE submission_id=?",(ident,))
        if changed and ident in controls:
            controls[ident].set()
        return {"cancelled":bool(changed)}

    @routes.get("/anchors/{anchor_id}")
    def anchor(anchor_id: str):
        with closing(sqlite3.connect(path)) as db:
            row = db.execute("SELECT essay,target_level FROM reference_anchors WHERE id=? AND track=?",
                             (anchor_id, TRACK)).fetchone()
        if not row:
            raise HTTPException(404, "未找到本次评分的锚点范文。")
        return {"id": anchor_id, "essay": row[0], "target_level": row[1]}

    @routes.get("/students/{student_id}/grammar-radar")
    def radar(student_id: str):
        from writing_engine.errant_analyzer import LABELS
        counts = Counter()
        trend = []
        with closing(sqlite3.connect(path)) as db:
            rows = db.execute("""SELECT s.id,r.finished_at,r.errant_summary_json FROM teacher_writing_students b
                JOIN writing_submissions s ON s.id=b.submission_id
                JOIN evaluation_runs r ON r.submission_id=s.id
                WHERE b.student_id=? AND s.track=? AND s.status='done' ORDER BY r.finished_at,s.id""",
                              (student_id, TRACK))
            for ident, finished, raw in rows:
                summary = json.loads(raw or "{}")
                tags = summary.get("tag_counts", {})
                partial = summary.get("degraded", True)
                counts.update(tags)
                trend.append({"submission_id": ident, "finished_at": finished, "degraded": partial,
                              "errors": None if partial else sum(tags.values())})
        return {"student_id": student_id, "submissions": len(trend),
                "top": [{"tag": tag, "label": LABELS.get(tag, tag), "count": count}
                        for tag, count in counts.most_common(8)], "recent": trend[-10:]}

    app.include_router(routes)
