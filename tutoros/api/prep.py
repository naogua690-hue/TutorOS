from hashlib import sha256
from io import BytesIO
import json
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, PositiveInt

from backend.app.schemas.paper_engine import PaperInput, PaperUnit
from tutoros.api.workspace import Local
from tutoros.database import connection
from tutoros.free_documents import standalone_files
from tutoros.free_prep import free_prep_version
from tutoros.free_slot_swap import queue_swap, version_digest
from tutoros.jobs import enqueue, worker_alive

router = APIRouter(prefix="/prep", tags=["prep"])
Edition = Literal["student", "teacher", "teacher_quick"]


class SwapInput(BaseModel):
    subject_id: str
    version: str
    slot_id: str = Field(min_length=1)
    reason_hint: str | None = None
    session_id: PositiveInt | None = None


def require_worker(db):
    if not worker_alive(db):
        raise HTTPException(503, "后台任务尚未就绪，请从桌面启动器打开 TutorOS。")


def current(db, job_id, subject_id, *, allow_partial=False):
    with connection(db) as conn:
        row = free_prep_version(conn, job_id, subject_id=subject_id)
    if not row:
        raise HTTPException(404, "没有找到这份备课。")
    partial = allow_partial and row["status"] == "running" and _has_paper(row)
    if (row["status"] != "done" and not partial) or row["replacement_id"]:
        raise HTTPException(409, "请等待任务完成或打开最新版本。")
    return row


def _has_paper(row):
    return "paper" in (json.loads(row["result"] or "{}").get("material") or {})


def prep_paths(db, subject_id):
    from tutoros.subject_adapters import assessment, MathAssessment, EnglishAssessment
    adapter = assessment(db, subject_id)
    if isinstance(adapter, EnglishAssessment):
        return ["general", "unit"]
    if isinstance(adapter, MathAssessment) and adapter.presets:
        return ["general", "manual"]
    return ["manual"] if isinstance(adapter, MathAssessment) else ["general", "manual"]


@router.get("/paths")
def paths(subject_id: str, ws: Local):
    return prep_paths(ws.database, subject_id)


@router.post("/spec-preview")
def spec_preview(body: PaperInput, ws: Local):
    """A purely local preview. Ambiguous edits are resolved once, on actual submission."""
    from tutoros.paper_spec import resolve_spec
    from tutoros.free_prep import _redactions
    try:
        spec = resolve_spec(ws.database, None, body.model_dump(exclude_none=True), _redactions(ws.database))
    except ValueError as exc:
        return {"note": str(exc)}
    return {"count":sum(s["count"] for s in spec["sections"]), "total":spec["total"],
            "sections":[dict(title=s["title"],count=s["count"],score=sum(slot["score"] for slot in s["slots"])
                        if s.get("slots") else round(s["count"]*s["score_each"],2)) for s in spec["sections"]]}


@router.post("/papers", status_code=202)
def create(body: PaperInput, ws: Local):
    params = paper_params(body, ws.database)
    require_worker(ws.database)
    digest = sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
    return {"job_id": enqueue(ws.database, "free_prep", params, dedupe_key="web:paper:" + digest)}


def paper_params(body: PaperInput, db_path):
    if body.paper_mode or body.sections or body.math_format:
        from backend.app.services.subject_specs import SUBJECTS, _card
        from tutoros.subjects import ensure_subject
        if body.subject_id in SUBJECTS:
            with connection(db_path) as conn:
                if not conn.execute("SELECT 1 FROM subjects WHERE id=?", (body.subject_id,)).fetchone():
                    ensure_subject(conn, _card(body.subject_id)["meta"]["name"], subject_id=body.subject_id,
                                   enable_english=body.subject_id == "english")
    elif "general" not in prep_paths(db_path, body.subject_id):
        raise HTTPException(422, "本学科暂未启用自动生成，可保存手工课堂提纲。")
    params = body.model_dump(exclude_none=True)
    if body.paper_mode or body.sections is not None or body.math_format:
        params.update(unified_paper=True, preview_first=True, enable_blind_review=False)
    if body.unit and (not body.unit.title.strip() or not (body.unit.book or body.unit.module)):
        raise ValueError("请选择有效的教材单元或模块。")
    if body.session_id:
        with connection(db_path) as conn:
            row = conn.execute("""SELECT s.subject_id,s.revision,s.status,s.archived,coalesce(p.revision,0) AS prep
                FROM sessions s LEFT JOIN session_preps p ON p.session_id=s.id WHERE s.id=?""",
                (body.session_id,)).fetchone()
            people = [entry[0] for entry in conn.execute(
                "SELECT student_id FROM session_students WHERE session_id=? ORDER BY student_id", (body.session_id,))]
        if not row or (row["subject_id"] or "english") != body.subject_id or row["archived"] or row["status"] not in ("planned", "prepared"):
            raise ValueError("请选择本学科待授课的课次。")
        if body.students and not set(body.students) <= set(people):
            raise ValueError("所选学生不在这个课次中。")
        params["students"] = body.students or people
        params.update(session_revision=row["revision"], prep_revision=row["prep"])
    return params


@router.get("/papers")
def papers(subject_id: str, ws: Local, limit: Annotated[int, Query(ge=1, le=200)] = 50,
           offset: Annotated[int, Query(ge=0)] = 0):
    """只读历史目录，保留已作废稿和旧版本。"""
    with connection(ws.database) as conn:
        rows = conn.execute("""
            SELECT id AS job_id, json_extract(params, '$.archived_at') IS NOT NULL AS archived,
                   json_extract(params, '$.revises_job_id') AS parent_id
            FROM jobs WHERE kind='free_prep' AND status='done' AND coalesce(subject_id,'english')=?
            ORDER BY id DESC LIMIT ? OFFSET ?
        """, (subject_id, limit, offset))
        return [dict(row) for row in rows]


@router.get("/papers/{job_id}")
def preview(job_id: int, subject_id: str, ws: Local, history: bool = False):
    if history:
        with connection(ws.database) as conn:
            row = free_prep_version(conn, job_id, subject_id=subject_id, include_archived=True)
        if not row or row["status"] != "done":
            raise HTTPException(404, "没有找到这份已完成的历史稿。")
    else:
        row = current(ws.database, job_id, subject_id, allow_partial=True)
    return {"job_id": job_id, "version": version_digest(row["result"]), "result": json.loads(row["result"])}


@router.post("/papers/{job_id}/swap", status_code=202)
def swap(job_id: int, body: SwapInput, ws: Local):
    row = current(ws.database, job_id, body.subject_id)
    if body.version != version_digest(row["result"]):
        raise HTTPException(409, "稿件已更新，请重新打开再换题。")
    require_worker(ws.database)
    ident = queue_swap(ws.database, job_id, body.slot_id, row["result"],
                       session_id=body.session_id, reason_hint=body.reason_hint)
    return {"job_id": ident}


def download(data, filename):
    from tutoros.word_edition import render_saved_word
    return word_response(render_saved_word(data),filename)


def word_response(data,filename):
    from urllib.parse import quote
    stream = BytesIO(data)
    fallback = filename if filename.isascii() else "paper.docx"
    disposition = f'attachment; filename="{fallback}"'
    if not filename.isascii():
        disposition += "; filename*=UTF-8''" + quote(filename, safe="")
    return StreamingResponse(iter(lambda: stream.read(65536), b""), media_type=
                             "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                             headers={"Content-Disposition": disposition,
                                      "Content-Length": str(len(data))})


class PaperLayout(BaseModel):
    version: str
    order: list[str]
    scores: dict[str, Annotated[float, Field(ge=0, allow_inf_nan=False)]]


def layout_material(conn, row, body):
    from tutoros.free_revision import _revision_items
    from tutoros.paper_layout import adjusted
    if version_digest(row["result"]) != body.version:
        raise HTTPException(409, "稿件已更新，请重新打开再调整。")
    material = json.loads(row["result"])["material"]
    if "paper" in material:
        from tutoros.paper_document import questions
        by_id = None if "math_items" in material else {q["id"]: q for q in questions(material)}
        scores = {**material.get("print_layout", {}).get("scores", {}), **body.scores}
        adjusted(material, body.order, scores, by_id)
        material["print_layout"] = {"order": body.order, "scores": scores}
        return material
    if "math_items" in material:
        return adjusted(material, body.order, body.scores)
    scores = {**material.get("print_layout", {}).get("scores", {}), **body.scores}
    adjusted(material, body.order, scores, _revision_items(conn, material, row["subject_id"] or "english"))
    material["print_layout"] = {"order":body.order, "scores":scores}
    return material


@router.post("/papers/{job_id}/layout")
def save_layout(job_id:int, subject_id:str, body:PaperLayout, ws:Local):
    from tutoros.students import timestamp
    dedupe = "web:layout:" + sha256(json.dumps([job_id,subject_id,body.model_dump()],sort_keys=True).encode()).hexdigest()
    with connection(ws.database) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = free_prep_version(conn,job_id,subject_id=subject_id)
        if not row or row["status"]!="done":
            raise HTTPException(404,"没有找到当前稿件。")
        prior = conn.execute("SELECT id FROM jobs WHERE dedupe_key=? AND json_extract(params,'$.archived_at') IS NULL",(dedupe,)).fetchone()
        if prior:
            return {"job_id":prior[0]}
        if row["replacement_id"]:
            raise HTTPException(409,"本稿已有新版，请重新打开。")
        material = layout_material(conn,row,body)
        data, params = json.loads(row["result"]), json.loads(row["params"])
        data["material"] = material
        params.update(revises_job_id=job_id,revision_action="layout",_exam_requests=[])
        for key in ("_worker_job_id","swap_job_id"):
            params.pop(key,None)
        if sid := params.get("session_id"):
            sr = conn.execute("SELECT s.revision, coalesce(p.revision,0),s.archived,s.status FROM sessions s LEFT JOIN session_preps p ON p.session_id=s.id WHERE s.id=?",(sid,)).fetchone()
            if not sr or sr[2] or sr[3] not in ("planned","prepared"):
                raise HTTPException(409,"当前课次已变化，请刷新。")
            params.update(session_revision=sr[0],prep_revision=sr[1])
            data.pop("confirmed_at",None)
        now = timestamp()
        ident = conn.execute("""INSERT INTO jobs(kind,status,params,result,dedupe_key,created_at,finished_at,subject_id,pack_ref)
            VALUES ('free_prep','done',?,?,?,?,?,?,?)""",(json.dumps(params,ensure_ascii=False),json.dumps(data,ensure_ascii=False),dedupe,now,now,subject_id,row["pack_ref"])).lastrowid
    return {"job_id":ident}


@router.post("/papers/{job_id}/word/{audience}")
def word_with_layout(job_id:int, audience:Edition, subject_id:str, body:PaperLayout, ws:Local,
                     person:int|None=None, revision:int|None=None):
    row = current(ws.database,job_id,subject_id)
    with connection(ws.database) as conn:
        material = layout_material(conn,row,body)
    return render_word(ws,job_id,audience,subject_id,row,person,revision,material)


@router.get("/papers/{job_id}/word/{audience}")
def word(job_id: int, audience: Edition, subject_id: str, ws: Local,
         person: int | None = None, revision: int | None = None):
    row = current(ws.database, job_id, subject_id, allow_partial=True)
    return render_word(ws,job_id,audience,subject_id,row,person,revision)


def render_word(ws,job_id,audience,subject_id,row,person,revision,override=None):
    material = override or json.loads(row["result"])["material"]
    if "math_items" in material:
        from tutoros.math_documents import require_math_export_ready

        if "paper" not in material:
            require_math_export_ready(ws.database, material)
        name = ""
        if person is not None and material.get("paper_kind") == "general":
            if person not in json.loads(row["params"]).get("students", []):
                raise ValueError("这份卷稿未关联该学生。")
            with connection(ws.database) as conn:
                student = conn.execute("SELECT name FROM students WHERE id=?", (person,)).fetchone()
            name = student[0] if student else ""
        data = standalone_files(ws.database, material, audiences=(audience,), name=name)[audience]
    elif "paper" in material or (subject_id == "english" and json.loads(row["params"]).get("preview_first")):
        data = standalone_files(ws.database, material, audiences=(audience,))[audience]
    else:
        from tutoros.saved_material import saved_prep_download
        data = saved_prep_download(ws.database, "job", job_id, audience, person=person, revision=revision, layout_material=override, expected_result=row["result"])
    if "paper" in material:
        from tutoros.print_document import filename
        return download(data, filename(material["resolved_spec"].get("subject_name", ""), material["title"], audience, "docx"))
    from docx import Document
    document = Document(BytesIO(data))
    for section in document.sections:
        if not section.header.is_linked_to_previous:
            section.header.paragraphs[0].add_run(f"　稿号 #{job_id}")
    stamped = BytesIO()
    document.save(stamped)
    return download(stamped.getvalue(), f"paper-{job_id}-{audience}.docx")


class IssuePaper(BaseModel):
    version: str
    student_id: PositiveInt


@router.post("/papers/{job_id}/issue")
def issue_paper(job_id: int, subject_id: str, body: IssuePaper, ws: Local):
    from tutoros.paper_assignment import issue
    row = current(ws.database, job_id, subject_id)
    if not _has_paper(row):
        raise ValueError("请在原课次中登记旧版试卷。")
    return {"paper_id": issue(ws.database, row, subject_id, body.student_id, body.version)}


class DraftChange(BaseModel):
    version: str
    subject_id: str | None = None
    chapter: int = Field(default=0, ge=0)
    slot: int = Field(default=0, ge=0)
    action: Literal["edit", "delete", "stock", "regenerate", "review", "fill", "title"] = "edit"
    title: str | None = Field(default=None, max_length=160)
    score: float | None = Field(default=None, gt=0, le=1000, allow_inf_nan=False)
    stock_swap: bool = False
    stem: str | None = None
    options: list[str] | None = None
    answers: list[str] | None = None
    explanation: str | None = None


@router.get("/papers/{job_id}/draft")
def paper_draft(job_id: int, ws: Local, subject_id: str = "english"):
    from tutoros.free_revision import _revision_items
    from tutoros.paper_draft import draft_view
    with connection(ws.database) as conn:
        while True:
            row = free_prep_version(conn, job_id, subject_id=subject_id)
            if not row or row["status"] not in ("done", "running"):
                raise HTTPException(404, "未找到本学科的草稿。")
            if not row["replacement_id"]:
                break
            job_id = row["replacement_id"]
        if _has_paper(row):
            return draft_view(ws.database, row)
        if row["status"] == "running":
            raise HTTPException(409, "第一批题目正在生成。")
        if subject_id != "english" or not json.loads(row["params"]).get("preview_first"):
            raise HTTPException(404, "未找到可编辑的草稿。")
        material = json.loads(row["result"])["material"]
        items = _revision_items(conn, material)
        sections = []
        for chapter in material["chapters"]:
            block = chapter["blocks"][0]
            questions = []
            for ref in block["questions"]:
                q = items[ref["id"]]
                source = ("本卷 AI 补题" if ref.get("paper_scope") else
                          {"printed":"印刷题", "teacher":"教师题", "ai_verified":"已验证 AI 题",
                           "unverified":"历史 AI 题 · 未核验"}.get(q["trust"], "库题"))
                if ref.get("manual_edit"):
                    source += " · 已手改"
                questions.append({**{k:q[k] for k in ("id","stem","options","answers","explanation",
                                                      "passage_id","passage_body")}, "source":source})
            sections.append({"title":block["title"], "direction":block.get("student_direction"),
                             "score":block.get("score_each"), "questions":questions})
    return {"job_id":job_id, "version":version_digest(row["result"]), "sections":sections}


@router.post("/papers/{job_id}/draft")
def change_draft(job_id: int, body: DraftChange, ws: Local, subject_id: str | None = None):
    from tutoros.free_revision import save_manual_revision
    from tutoros.paper_draft import deep_review, draft_view, revise
    if subject_id and body.subject_id and subject_id != body.subject_id:
        raise HTTPException(400, "请求的学科不一致。")
    subject_id = subject_id or body.subject_id or "english"
    row = current(ws.database, job_id, subject_id)
    if body.version != version_digest(row["result"]):
        raise HTTPException(409, "草稿已变化，请重新打开。")
    if _has_paper(row):
        if body.action == "review":
            view = draft_view(ws.database, row)
            view["review"] = deep_review(ws.database, row)
            return view
        action = "stock" if body.stock_swap and body.action == "edit" else body.action
        child = revise(ws.database, job_id, row["result"], subject_id, action, body.chapter, body.slot,
                       body.model_dump(exclude_none=True))
        return paper_draft(child, ws, subject_id)
    if subject_id != "english" or not json.loads(row["params"]).get("preview_first") or body.action not in ("edit", "stock"):
        raise HTTPException(400, "旧版草稿仅支持手动修改与题库换题。")
    chapters = json.loads(row["result"])["material"]["chapters"]
    if body.chapter >= len(chapters) or body.slot >= len(chapters[body.chapter]["blocks"][0]["questions"]):
        raise HTTPException(400, "题号已变化。")
    child = save_manual_revision(ws.database, job_id, expected_result=row["result"],
                                 chapter_index=body.chapter, block_index=0, slot=body.slot,
                                 values={**body.model_dump(exclude_none=True),
                                         "stock_swap": body.stock_swap or body.action == "stock"})
    return paper_draft(child, ws, subject_id)
