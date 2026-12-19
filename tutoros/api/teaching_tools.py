"""Thin HTTP adapters for teaching records, dated reports and English knowledge tools."""

from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, PositiveInt

from tutoros import (
    after_class,
    exam_review,
    knowledge,
    questions,
    sessions,
    stage_reports,
)
from tutoros import (
    student_intake,
    students,
    subject_diagrams,
    subject_library,
    teaching_methods,
)
from tutoros.api.prep import download
from tutoros.api.workspace import Local
from tutoros.database import connection
from tutoros.library_jobs import _client
from tutoros.module_export import export_module_docs
from tutoros.students import timestamp
from tutoros.teaching import RecordConflictError

router = APIRouter()


class Intake(BaseModel):
    raw_text: str


class IntakeConfirmation(Intake):
    rows: list[dict[str, str]]
    token: str
    allow_same_name: bool = False


class IntakePreview(Intake):
    use_ai: bool = False
    course: str | None = None


@router.post("/intake/preview")
def intake(body: IntakePreview, ws: Local):
    rows = student_intake.preview_students(ws.database, body.raw_text, use_ai=body.use_ai)
    if body.course:
        student_intake.match_course(ws.database, body.course, body.raw_text, rows)
    return rows


@router.post("/intake/confirm")
def save_intake(body: IntakeConfirmation, ws: Local):
    return {"ids": student_intake.confirm_students(ws.database, **body.model_dump())}


class Period(BaseModel):
    start: str
    end: str


class ReportEdit(BaseModel):
    text: str
    expected_revision: PositiveInt
    confirm: bool = False


@router.get("/students/{student}/stage-reports")
def report_list(student: int, subject_id: str, ws: Local):
    return stage_reports.list_stage_reports(ws.database, student, subject_id=subject_id)


@router.post("/students/{student}/stage-reports")
def period_report(student: int, subject_id: str, body: Period, ws: Local):
    return stage_reports.generate_stage_report(
        ws.database, student, body.start, body.end, subject_id=subject_id
    )


@router.put("/students/{student}/stage-reports/{ident}")
def edit_report(student: int, ident: int, subject_id: str, body: ReportEdit, ws: Local):
    stage_reports.save_stage_report(
        ws.database, student, ident, subject_id=subject_id, **body.model_dump()
    )
    return {"saved": True}


@router.get("/students/{student}/stage-report-word")
def report_word(
    student: int, subject_id: str, start: str, end: str, revision: int, ws: Local
):
    r = stage_reports.get_stage_report(
        ws.database, student, start, end, subject_id=subject_id
    )
    if not r or r["revision"] != revision or not r["source_active"]:
        raise RecordConflictError("报告或关联记录已变化，请重新核对。")
    name = students.get_student(ws.database, student)["name"]
    return download(stage_reports.stage_report_word(r, name), f"stage-{r['id']}.docx")


class Exam(BaseModel):
    recognized: list[dict] | None = None
    scan_id: PositiveInt | None = None
    title: str
    exam_date: str
    score: str = ""
    wrong: str = ""
    points: list[str] = Field(default_factory=list)
    paper_id: PositiveInt | None = None
    review_id: PositiveInt | None = None
    expected_revision: PositiveInt | None = None


@router.get("/students/{student}/exam-reviews")
def exams(student: int, ws: Local, subject_id: str = "english"):
    available = exam_review.review_papers(ws.database, student, subject_id=subject_id)
    with connection(ws.database) as conn:
        questions = {ident:[dict(r) for r in conn.execute("""SELECT no, json_extract(snapshot,'$.stem') AS stem
            FROM paper_questions WHERE paper_id=? ORDER BY no""",(ident,))] for ident in available}
    return {
        "reviews": exam_review.list_reviews(ws.database, student, subject_id=subject_id),
        "papers": [{"id": ident, "title": title,"questions":questions[ident]} for ident, title in available.items()],
    }


@router.post("/students/{student}/exam-reviews")
def save_exam(student: int, body: Exam, ws: Local, subject_id: str = "english"):
    return {
        "id": exam_review.save_exam_review(ws.database, student, subject_id=subject_id, **body.model_dump())
    }


@router.put("/students/{student}/exam-reviews/{ident}/feedback")
def exam_feedback(student: int, ident: int, body: ReportEdit, ws: Local, subject_id: str = "english"):
    exam_review.save_feedback(
        ws.database, student, ident, body.text, expected_revision=body.expected_revision, subject_id=subject_id
    )
    return {"saved": True}


def score_session(db, ident, student, subject):
    session = sessions.get_session(db, ident, subject_id=subject)
    if student not in session["student_ids"] or session["archived"]:
        raise ValueError("请选择该学生的有效课次。")
    return session


@router.get("/sessions/{ident}/score-sheet")
def score_sheet(ident: int, student_id: int, subject_id: str, ws: Local):
    session = score_session(ws.database, ident, student_id, subject_id)
    sheets = []
    for paper in after_class.available_papers(ws.database, session):
        if paper["paper_student_id"] in (None, student_id):
            numbers = after_class.paper_numbers(ws.database, paper["id"], subject_id=subject_id)
            if numbers or subject_id == "english":
                sheets.append({"id": paper["id"], "numbers": numbers})
    return sheets


class Scores(BaseModel):
    subject_id: str
    student_id: PositiveInt
    paper_id: PositiveInt
    scores: dict[int, Literal["0", "1"]]
    expected_revision: PositiveInt


@router.post("/sessions/{ident}/scores")
def score(ident: int, body: Scores, ws: Local):
    with connection(ws.database) as conn:
        conn.execute("BEGIN IMMEDIATE")
        session = sessions.read_session(conn, ident)
        if (
            session["archived"]
            or session["lesson_archived"]
            or session["subject_id"] != body.subject_id
            or body.student_id not in session["student_ids"]
            or session["revision"] != body.expected_revision
        ):
            raise RecordConflictError("课次已变化，请重新核对。")
        if (
            set(after_class._scored_questions(conn, body.paper_id, body.subject_id)) != set(body.scores)
            or not body.scores
        ):
            raise ValueError("请逐题核对本卷全部客观题。")
        if conn.execute(
            "SELECT 1 FROM attempts WHERE session_id=? AND student_id=? AND paper_id=? LIMIT 1",
            (ident, body.student_id, body.paper_id),
        ).fetchone():
            raise RecordConflictError("本课已登记过这份作答。")
        alias = next(
            k
            for k, v in after_class.aliases_for(session).items()
            if v == body.student_id
        )
        after_class._store_attempts(
            ws.database,
            conn,
            session,
            {alias: body.student_id},
            {alias: body.paper_id},
            {alias: [n for n, v in body.scores.items() if v == "0"]},
            timestamp(),
        )
        conn.execute(
            "UPDATE sessions SET revision=revision+1, updated_at=? WHERE id=?",
            (timestamp(), ident),
        )
    return {"count": len(body.scores)}


@router.get("/english/modules")
def modules(ws: Local):
    return knowledge.list_modules()


@router.get("/english/modules/{module}/card")
def card(module: str, ws: Local):
    return {
        "card": knowledge.get_card(ws.database, module),
        "history": knowledge.card_history(ws.database, module),
    }


class CardEdit(BaseModel):
    body: dict
    expected_revision: PositiveInt | None = None
    confirm: bool = False


@router.put("/english/modules/{module}/card")
def save_card(module: str, body: CardEdit, ws: Local):
    old = knowledge.get_card(ws.database, module)
    ident = knowledge.save_card(
        ws.database,
        module,
        body.body,
        status="confirmed" if body.confirm else "draft",
        source="ai_edited" if old and old["source"] != "teacher" else "teacher",
        expected_revision=body.expected_revision,
    )
    return {"revision": ident}


@router.post("/english/modules/{module}/draft")
def draft(module: str, ws: Local):
    old = knowledge.get_card(ws.database, module)
    body, audit = knowledge.draft_card(
        _client(ws.database),
        module,
        notes=questions.notes_for_module(ws.database, module),
    )
    return {
        "revision": knowledge.save_card(
            ws.database,
            module,
            body,
            status="draft",
            source="ai_draft",
            review=audit,
            expected_revision=old["revision"] if old else None,
        )
    }


class ModulePaper(BaseModel):
    per_point: int = Field(6, ge=1, le=15)
    session_id: PositiveInt | None = None


@router.post("/english/modules/{module}/training")
def training(module: str, body: ModulePaper, ws: Local, edition: Literal['student', 'teacher'] | None = None):
    if body.session_id is not None:
        sessions.get_session(ws.database, body.session_id, subject_id="english")
    if edition:
        audience = "combined" if edition == "teacher" else edition
        files, report = export_module_docs(ws.database, module, audiences=(audience,), **body.model_dump())
        return download(files[audience], f"P{report['paper_id']}-{edition}.docx")
    files, report = export_module_docs(ws.database, module, **body.model_dump())
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        for audience, data in files.items():
            from tutoros.word_edition import render_saved_word
            archive.writestr(f"P{report['paper_id']}-{audience}.docx", render_saved_word(data))
    return Response(stream.getvalue(), media_type="application/zip")


@router.get("/english/methods")
def methods(ws: Local, keyword: str = ""):
    return teaching_methods.list_methods(ws.database, query=keyword)


class Method(BaseModel):
    expected_revision: PositiveInt
    status: str
    reason: str
    body: dict | None = None


@router.put("/english/methods/{ident}")
def edit_method(ident: str, body: Method, ws: Local):
    return {
        "revision": teaching_methods.save_method(
            ws.database, ident, **body.model_dump()
        )
    }


class Figure(BaseModel):
    spec: dict
    title: str
    point: str = ""


@router.post("/library/{subject_id}/draw")
def draw(subject_id: str, body: Figure, ws: Local):
    ident = subject_library.save_asset(
        ws.database,
        subject_id,
        title=body.title,
        origin="声明式本机绘图",
        point=body.point,
        image=subject_diagrams.render(body.spec),
    )
    return {"asset_id": ident}


class Bind(BaseModel):
    asset_id: str | None = None
    expected_revision: PositiveInt


@router.put("/library/{subject_id}/questions/{ident}/asset")
def bind(subject_id: str, ident: int, body: Bind, ws: Local):
    q = questions.get_question(ws.database, ident, subject_id=subject_id)
    if not q or q["revision"] != body.expected_revision:
        raise RecordConflictError("题目已变化，请刷新后核对。")
    title = (
        subject_library.get_asset(ws.database, subject_id, body.asset_id)["title"]
        if body.asset_id
        else ""
    )
    return {
        "revision": subject_library.bind_asset(
            ws.database, subject_id, q, body.asset_id, title
        )
    }


def stored_exam(db, student, ident,subject_id="english"):
    row = next(
        (e for e in exam_review.list_reviews(db, student,subject_id=subject_id) if e["id"] == ident), None
    )
    if not row:
        raise HTTPException(404, "没有找到该学生的考试复盘。")
    return row


@router.post("/students/{student}/exam-reviews/{ident}/variant-paper")
async def variant_paper(student:int, ident:int, request:Request, ws:Local, subject_id:str="english"):
    from tutoros.paper_assignment import variant_spec
    from backend.core.jobs.exams import BatchExamRequest, generate
    row = stored_exam(ws.database, student, ident, subject_id)
    spec = variant_spec(ws.database, row, subject_id, student)
    return await generate(BatchExamRequest(papers=[spec]), request)


@router.post("/students/{student}/exam-reviews/{ident}/variants")
def make_variants(student:int,ident:int,ws:Local,subject_id:str="english"):
    from collections import Counter
    import json
    from math import ceil
    from backend.app.schemas.paper_engine import PaperBlueprint, PaperExport
    from backend.app.services.cpsat_solver import CPSATPaperSolver
    from backend.app.services.paper_export import render
    from tutoros.library_jobs import _client
    from tutoros.qgen import GEN_TYPES, generate_for_point
    from tutoros.subject_adapters import point_labels
    from urllib.parse import quote
    row = stored_exam(ws.database,student,ident,subject_id)
    facts = row["facts"]
    if not facts.get("wrong") or not facts.get("points"):
        raise ValueError("请先关联错题并核对考点。")
    with connection(ws.database) as conn:
        originals = conn.execute("""SELECT pq.no, pq.question_id, pq.snapshot, q.qtype
            FROM paper_questions pq LEFT JOIN questions q ON q.id=pq.question_id
            WHERE pq.paper_id=?""", (facts.get("paper_id"),)).fetchall()
        excluded = {r["question_id"] for r in originals}
        excluded.update(r[0] for r in conn.execute("SELECT question_id FROM student_question_history WHERE student_id=? AND used_on>=date('now','-90 days')",(student,)))
    originals = {r["no"]: {**json.loads(r["snapshot"] or "{}"),
                            "bank_type": r["qtype"]} for r in originals}
    points = facts["points"]
    quotas, targets, point_plan = Counter(), Counter(), {}
    for number in facts["wrong"][:10]:
        source = originals.get(number, {})
        kind = source.get("qtype") or source.get("bank_type") or "choice"
        eligible = [point for point in source.get("points", ()) if point in points]
        point = min(eligible or points, key=targets.__getitem__)
        quotas[kind] += 1
        targets[point] += 1
        point_plan.setdefault(kind, []).append(point)
    blueprint = PaperBlueprint(subject_id=subject_id, student_id=student, point_ids=points, include_ai_ready=True,
                               exclude_question_ids=sorted(excluded - {None}), quotas=dict(quotas),
                               kp_targets=dict(targets), difficulty_tolerance=1.0)
    solver = CPSATPaperSolver(ws.database)
    selected = solver.assemble(blueprint)
    gaps = Counter({metric.kp_id: ceil(metric.target - metric.actual) for metric in selected.report.kp_radar
                    if metric.actual < metric.target})
    gen_types = GEN_TYPES if subject_id == "english" else (*GEN_TYPES, "solution")
    client = None
    for kind, planned in point_plan.items():
        if kind not in gen_types:
            continue
        missing = max(selected.remaining.get(kind, 0), sum((Counter(planned) & gaps).values()))
        if missing:
            # Prefer points lacking coverage while retaining the source question type.
            needs = sorted(planned, key=lambda point: gaps.get(point, 0), reverse=True)[:missing]
            labels = point_labels(ws.database, subject_id)
            client = client or _client(ws.database)
            generate_for_point(ws.database, client, "", count=len(needs), qtypes=(kind,), subject_id=subject_id,
                               point_plan=[(point, labels.get(point, point)) for point in needs],
                               topic="同考点变式练习，采用新情境，避免与既有题重复。", max_repairs=0)
            for point in needs:
                gaps[point] = max(0, gaps.get(point, 0) - 1)
    if client is not None:
        selected = solver.assemble(blueprint)
    if not selected.question_ids:
        raise ValueError("当前考点暂无合格变式题。")
    title = row["title"]+"变式练习"
    _,data = render(ws.database,PaperExport(subject_id=subject_id,student_id=student,question_ids=selected.question_ids,title=title[:120],format="docx",edition="student"))
    from fastapi import Response
    return Response(data,media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",headers={"Content-Disposition":"attachment; filename*=UTF-8''"+quote(title+".docx")})


@router.get("/students/{student}/exam-reviews/{ident}/notebook")
def review_notebook(student: int, ident: int, ws: Local,subject_id:str="english"):
    import json
    from tutoros import subjects
    from tutoros_typst.ast import schema as s

    row = stored_exam(ws.database, student, ident, subject_id)
    facts = row["facts"]
    recognized = {item["no"]: item for item in facts.get("recognized", [])}
    with connection(ws.database) as conn:
        snapshots = {r["no"]: json.loads(r["snapshot"]) for r in conn.execute(
            "SELECT no,snapshot FROM paper_questions WHERE paper_id=? AND snapshot IS NOT NULL",
            (facts.get("paper_id"),)) if r["snapshot"]}
    questions = []
    for no in facts["wrong"]:
        q = snapshots.get(no, {})
        lines = [q.get("passage_body"), q.get("stem") or "请对照原卷复盘此题。"]
        lines.extend(f"{chr(65 + i)}. {v}" for i, v in enumerate(q.get("options", [])))
        questions.append(s.QuestionBlock(number=str(no),
            stem=[s.TextRun(text="\n".join(filter(None, lines)))],
            teacher_meta=s.TeacherMeta(
                answer=[s.TextRun(text=v) for v in q.get("answers", [])],
                explanation=[s.TextRun(text=q["explanation"])] if q.get("explanation") else [],
                knowledge_tags=q.get("points", [])),
            error_book_meta=s.ErrorBookMeta(student_wrong_answer=recognized.get(no, {}).get("answer"))))
    if not questions:
        raise HTTPException(422, "本次复盘尚未记录错题。")
    return s.UniversalRenderAST(document_id=f"review-{ident}",
        header=s.DocumentHeader(title=row["title"], subject=next((s["name"] for s in subjects.list_subjects(ws.database) if s["id"]==subject_id),"英语")),
        sections=[s.SectionBlock(number="", title="已确认错题", children=questions)])


@router.get("/students/{student}/exam-reviews/{ident}/followup")
def exam_followup(student: int, ident: int, ws: Local):
    from tutoros import exam_scan

    row = stored_exam(ws.database, student, ident)
    signature = exam_scan.review_key(row)
    return {
        key: [
            {k: r[k] for k in ("id", "status", "error", "result")}
            for r in exam_scan.exam_jobs(
                ws.database, kind, student, ident, sig, current=current
            )
        ]
        for key, kind, sig, current in [
            ("scans", "exam_scan", None, False),
            ("studies", "exam_study", signature, True),
            ("papers", "free_prep", signature, True),
        ]
    }


@router.post("/students/{student}/exam-reviews/{ident}/scan", status_code=202)
async def scan_exam(
    student: int,
    ident: int,
    request: Request,
    ws: Local,
    top: int = 0,
    bottom: int = 100,
):
    from tutoros import exam_scan
    from tutoros.api.catalog import limited_body
    from tutoros.api.prep import require_worker
    from starlette.concurrency import run_in_threadpool
    from zipfile import ZipFile, BadZipFile

    require_worker(ws.database)
    stored_exam(ws.database, student, ident)
    raw = await limited_body(request, 72 * 1024 * 1024 + 8192)

    def prepare():
        if not raw.startswith(b"PK"):
            page = exam_scan.prepare_page(raw, (top, bottom))
            return exam_scan.queue_scan(ws.database, student, ident, [page])
        try:
            with ZipFile(BytesIO(raw)) as z:
                entries = z.infolist()
                if not 1 <= len(entries) <= exam_scan.MAX_PAGES or any(
                    e.file_size > 12 * 1024**2 for e in entries
                ):
                    raise ValueError("每次可识别 1–6 张图片，每张最多 12 MB。")
                pages = [
                    exam_scan.prepare_page(z.read(e), (top, bottom)) for e in entries
                ]
        except BadZipFile:
            raise ValueError("答卷图片包无法读取。") from None
        return exam_scan.queue_scan(ws.database, student, ident, pages)

    return {"job_id": await run_in_threadpool(prepare)}


class StudyRequest(BaseModel):
    study_id: int | None = None
    points: list[str] = Field(default_factory=list)


@router.post("/students/{student}/exam-reviews/{ident}/study", status_code=202)
def study(student: int, ident: int, body: StudyRequest, ws: Local):
    from tutoros import exam_scan
    from tutoros.api.prep import require_worker

    require_worker(ws.database)
    row = stored_exam(ws.database, student, ident)
    if body.study_id is None:
        return {"job_id": exam_scan.queue_study(ws.database, row)}
    studies = exam_scan.exam_jobs(
        ws.database,
        "exam_study",
        student,
        ident,
        exam_scan.review_key(row),
        current=True,
    )
    found = next((r for r in studies if r["id"] == body.study_id), None)
    if not found:
        raise HTTPException(409, "请打开最新的考试分析。")
    return {"job_id": exam_scan.queue_practice(ws.database, row, found, body.points)}
