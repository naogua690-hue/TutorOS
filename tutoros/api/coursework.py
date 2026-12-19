"""Course planning and saved lesson packs, with teacher review before adoption."""

import json
from typing import Literal
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, PositiveInt

from tutoros import (
    autoprep,
    classroom,
    learning,
    prep,
    routes,
    sessions,
    syllabus,
    teaching,
    vocabulary,
)
from tutoros.api.prep import download
from tutoros.api.workspace import Local
from tutoros.database import connection
from tutoros.library_jobs import _client
from tutoros.prep_trash import clear_selected_preps
from tutoros.saved_material import saved_prep_download
from tutoros.session_prep import adopt_free_prep, confirmed_independent_preps, get_prep
from tutoros.subjects import require_membership, require_subject
from tutoros.teaching_methods import skill_prompt, stage_context

router = APIRouter()


@router.get("/english/books")
def books(ws: Local):
    return {b: syllabus.list_units(b) for b in syllabus.list_grade_books()}


@router.get("/english/vocabulary")
def vocabulary_record(book: str, unit: str, ws: Local):
    return vocabulary.load_unit_vocabulary(book, unit)


@router.get("/english/plans")
def plans(ws: Local, archived: bool = False):
    return [
        {k: p[k] for k in ("id", "target_date", "status", "archived", "revision")}
        for p in prep.list_lesson_plans(ws.database, include_archived=archived)
        if bool(p["archived"]) == archived
    ]


@router.get("/english/plans/{ident}")
def plan(ident: int, ws: Local):
    return prep.get_lesson_plan(ws.database, ident)


class NewPlan(BaseModel):
    student_ids: list[PositiveInt] = Field(min_length=1, max_length=2)
    target_date: str
    duration: int = Field(ge=30, le=360)
    mode: str = "standard"
    book: str
    unit: str
    words: list[str] = Field(default_factory=list)
    notes: str = ""
    token: str


@router.post("/english/plans")
def create_plan(body: NewPlan, ws: Local):
    with connection(ws.database) as conn:
        require_membership(conn, body.student_ids, "english")
    unit = next(
        (u for u in syllabus.list_units(body.book) if u["unit_code"] == body.unit), None
    )
    if unit is None:
        raise ValueError("请选择该册实际单元。")
    record = vocabulary.load_unit_vocabulary(body.book, body.unit)
    words = (
        vocabulary.select_vocabulary(record, body.words)
        if body.words and record
        else None
    )
    context = prep.build_prep_context(ws.database, body.student_ids)
    prompt = prep.generate_prep_prompt(
        context, body.book, unit, body.notes, body.duration, body.mode, vocabulary=words
    )
    prompt += skill_prompt(
        stage_context(ws.database, "draft", ("fill", "reading", "cloze"))
    )
    meta = json.dumps(
        {
            "book": body.book,
            "unit": unit,
            "notes": body.notes,
            "vocabulary": words,
            "guide_required": True,
        },
        ensure_ascii=False,
    )
    ident = prep.save_lesson_plan(
        ws.database,
        body.student_ids,
        body.target_date,
        duration_minutes=body.duration,
        teaching_mode=body.mode,
        syllabus_unit=meta,
        prompt_text=prompt,
        request_token=body.token,
    )
    return {"id": ident}


@router.post("/english/plans/{ident}/generate")
def generate_plan(ident: int, ws: Local):
    row = plan(ident, ws)
    if row["archived"]:
        raise ValueError("请先恢复备课包。")
    meta = (
        json.loads(row["syllabus_unit"]) if row["syllabus_unit"].startswith("{") else {}
    )
    words = vocabulary.vocabulary_from_metadata(row["syllabus_unit"])
    # Only already de-identified prompt content is used as the review reference.
    result = autoprep.run_auto_prep(
        _client(ws.database),
        row["prompt_text"],
        row["alias_map"],
        row["duration_minutes"],
        row["teaching_mode"],
        {"备课依据": row["prompt_text"]},
        vocabulary=words,
        require_guide=bool(meta.get("guide_required")),
    )
    return {
        "text": result.raw_json,
        "review": result.review.as_dict() if result.review else None,
    }


class PlanEdit(BaseModel):
    text: str
    expected_revision: PositiveInt
    status: Literal["ready", "completed"] = "ready"


@router.put("/english/plans/{ident}")
def save_plan(ident: int, body: PlanEdit, ws: Local):
    row = plan(ident, ws)
    restored = prep.parse_and_restore_plan(
        body.text,
        row["alias_map"],
        row["duration_minutes"],
        row["teaching_mode"],
        vocabulary=vocabulary.vocabulary_from_metadata(row["syllabus_unit"]),
        require_knowledge_guide=prep.requires_knowledge_guide(row["syllabus_unit"]),
    )
    prep.save_lesson_plan(
        ws.database,
        [p["student_id"] for p in row["participants"]],
        row["target_date"],
        syllabus_unit=row["syllabus_unit"],
        prompt_text=row["prompt_text"],
        duration_minutes=row["duration_minutes"],
        teaching_mode=row["teaching_mode"],
        source_lesson_id=row["source_lesson_id"],
        generation_model=row["generation_model"],
        custom_focus={p["student_id"]: p["custom_focus"] for p in row["participants"]},
        plan_body=restored,
        status=body.status,
        plan_id=ident,
        expected_revision=body.expected_revision,
    )
    return {"saved": True}


@router.get("/english/plans/{ident}/word/{audience}")
def plan_file(
    ident: int,
    audience: Literal["student", "teacher", "combined"],
    revision: int,
    ws: Local,
):
    return download(
        saved_prep_download(ws.database, "plan", ident, audience, revision=revision),
        f"plan-{ident}-{audience}.docx",
    )


@router.put("/english/plans/{ident}/archived")
def plan_archive(ident: int, archived: bool, revision: int, ws: Local):
    prep.set_plan_archived(ws.database, ident, archived, revision)
    return {"archived": archived}


@router.post("/english/plans/clear-trash")
def clear_plans(ids: list[PositiveInt], ws: Local):
    deleted, retained = clear_selected_preps(ws.database, [("plan", i) for i in ids])
    return {"deleted": deleted, "retained": retained}


@router.get("/students/{student}/route")
def route(student: int, ws: Local, subject_id: str = "english"):
    return {
        **routes.recommend(ws.database, student, subject_id=subject_id),
        "exams": routes.list_exams(ws.database, student, subject_id=subject_id),
    }


class RouteEdit(BaseModel):
    modules: list[str]
    expected_revision: int


@router.put("/students/{student}/route")
def edit_route(student: int, body: RouteEdit, ws: Local, subject_id: str = "english"):
    return {"revision": routes.save_route(ws.database, student, subject_id=subject_id, **body.model_dump())}


class ExamDate(BaseModel):
    title: str
    exam_date: str


@router.post("/students/{student}/exam-dates")
def exam_date(student: int, body: ExamDate, ws: Local, subject_id: str = "english"):
    routes.save_exam(ws.database, student, subject_id=subject_id, **body.model_dump())
    return {"saved": True}


@router.delete("/students/{student}/exam-dates/{ident}")
def remove_date(student: int, ident: int, ws: Local, subject_id: str = "english"):
    routes.remove_exam(ws.database, student, ident, subject_id=subject_id)
    return {"removed": True}


class LearningStatus(BaseModel):
    status: str
    expected_updated_at: str
    by: Literal["teacher", "suggestion"] = "teacher"


@router.put("/students/{student}/learning/{module}")
def update_learning(student: int, module: str, body: LearningStatus, ws: Local, subject_id: str = "english"):
    learning.set_status(ws.database, student, module, subject_id=subject_id, **body.model_dump())
    return {"saved": True}


@router.get("/students/{student}/learning/{module}/evidence")
def module_evidence(student: int, module: str, ws: Local, subject_id: str = "english"):
    return learning.list_evidence(ws.database, student, module, subject_id=subject_id)


@router.get("/sessions/{ident}/preparations")
def preparations(ident: int, subject_id: str, ws: Local):
    s = sessions.get_session(ws.database, ident, subject_id=subject_id)
    saved = get_prep(ws.database, ident)
    return {
        "revision": saved["revision"] if saved else 0,
        "blocks": saved["blocks"] if saved else {},
        "choices": confirmed_independent_preps(ws.database, s),
    }


class Adopt(BaseModel):
    subject_id: str
    job_id: PositiveInt
    session_revision: PositiveInt
    prep_revision: int


@router.post("/sessions/{ident}/adopt")
def adopt(ident: int, body: Adopt, ws: Local):
    sessions.get_session(ws.database, ident, subject_id=body.subject_id)
    adopt_free_prep(
        ws.database,
        ident,
        body.job_id,
        session_revision=body.session_revision,
        prep_revision=body.prep_revision,
        independent=True,
    )
    return {"saved": True}


class NotePrep(BaseModel):
    subject_id: str
    notes: str
    expected_revision: PositiveInt


@router.post("/sessions/{ident}/manual-preparation")
def manual_prep(ident: int, body: NotePrep, ws: Local):
    return {
        "revision": sessions.save_manual_preparation(
            ws.database, ident, **body.model_dump()
        )
    }


class Review(BaseModel):
    body: dict
    record_id: PositiveInt | None = None
    expected_revision: PositiveInt | None = None
    request_token: str | None = None


def subject_name(db, student, subject_id):
    with connection(db) as conn:
        require_membership(conn, [student], subject_id)
        return require_subject(conn, subject_id)["name"]


@router.get("/students/{student}/reviews/{kind}")
def reviews(
    student: int, kind: Literal["history", "analysis"], subject_id: str, ws: Local
):
    subject = subject_name(ws.database, student, subject_id)
    return {
        "fields": teaching.HISTORY_FIELDS
        if kind == "history"
        else teaching.ANALYSIS_FIELDS,
        "rows": teaching.list_reviews(ws.database, kind, student, subject, True),
    }


@router.post("/students/{student}/reviews/{kind}")
def save_review(
    student: int,
    kind: Literal["history", "analysis"],
    subject_id: str,
    body: Review,
    ws: Local,
):
    subject = subject_name(ws.database, student, subject_id)
    return {
        "id": teaching.save_review(
            ws.database, kind, student, subject, **body.model_dump()
        )
    }


@router.put("/students/{student}/reviews/{kind}/{ident}/archived")
def review_archive(
    student: int,
    kind: Literal["history", "analysis"],
    ident: int,
    subject_id: str,
    archived: bool,
    revision: int,
    ws: Local,
):
    if not any(
        r["id"] == ident for r in reviews(student, kind, subject_id, ws)["rows"]
    ):
        raise HTTPException(404, "没有找到这条记录。")
    teaching.set_archived(ws.database, kind, ident, archived, revision)
    return {"archived": archived}


class PlanChange(BaseModel):
    session_date: str
    duration_minutes: PositiveInt
    modules: list[tuple[str, str]]
    course_plan: dict | None = None
    expected_revision: PositiveInt
    prep_revision: int


@router.put("/english/sessions/{ident}/plan")
def plan_change(ident: int, body: PlanChange, ws: Local):
    sessions.get_session(ws.database, ident, subject_id="english")
    sessions.update_session_plan(ws.database, ident, **body.model_dump())
    return {"saved": True}


class BlockRequest(BaseModel):
    session_revision: PositiveInt
    prep_revision: int
    redo: Literal["guides", "practice", "personal", "notes"] | None = None
    notes: dict | None = None


@router.post("/english/sessions/{ident}/blocks")
def prepare_blocks(ident: int, body: BlockRequest, ws: Local):
    from tutoros.session_prep import save_prep

    sessions.get_session(ws.database, ident, subject_id="english")
    save_prep(ws.database, ident, **body.model_dump())
    return {"saved": True}


@router.post("/english/sessions/{ident}/generate", status_code=202)
def generate_for_session(ident: int, body: BlockRequest, ws: Local):
    from tutoros.api.prep import require_worker
    from tutoros.jobs import enqueue

    s = sessions.get_session(ws.database, ident, subject_id="english")
    p = get_prep(ws.database, ident)
    if (
        s["archived"]
        or s["status"] not in ("planned", "prepared")
        or s["revision"] != body.session_revision
        or (p["revision"] if p else 0) != body.prep_revision
    ):
        raise HTTPException(409, "课次或备课已变化，请重新打开。")
    require_worker(ws.database)
    params = {
        "entry": "session",
        "brief": (s["course_plan"] or {}).get("free_brief")
        or "按本课已选教学范围备课。",
        "anchor": sessions.course_anchor(s),
        "students": s["student_ids"],
        "session_id": ident,
        "subject_id": "english",
        "session_revision": s["revision"],
        "prep_revision": body.prep_revision,
    }
    return {
        "job_id": enqueue(
            ws.database,
            "free_prep",
            params,
            dedupe_key=f"web:session:{ident}:{s['revision']}:{body.prep_revision}",
        )
    }


@router.post("/english/sessions/{ident}/word/{audience}")
def session_word(
    ident: int,
    audience: Literal["student", "teacher", "teacher_quick"],
    student: int,
    revision: int,
    ws: Local,
):
    from tutoros.session_prep import prepare_word

    sessions.get_session(ws.database, ident, subject_id="english")
    files = prepare_word(
        ws.database,
        ident,
        prep_revision=revision,
        student_ids=[student],
        audiences=(audience,),
    )
    if student not in files:
        raise ValueError("该生暂无可导出题目。")
    paper, editions = files[student]
    return download(editions[audience], f"P{paper}-{audience}.docx")

class OutlineTopic(BaseModel):
    subject_id: str
    topic: str = Field(min_length=1, max_length=2000)


@router.post("/sessions/{ident}/outline-draft")
def outline_draft(ident: int, body: OutlineTopic, ws: Local):
    from tutoros.teaching_drafts import draft
    sessions.get_session(ws.database, ident, subject_id=body.subject_id)
    def decode(reply):
        keys = ("教学目标","重难点","课堂环节")
        if not isinstance(reply, dict) or not all(isinstance(reply.get(k),str) and reply[k].strip() for k in keys):
            raise ValueError("提纲缺少教学目标、重难点或课堂环节。")
        return {k:reply[k] for k in keys}
    return draft(ws.database,body.subject_id,"lesson_outline","返回教学目标、重难点、课堂环节三个中文字符串字段。",
                 body.topic,decode)
