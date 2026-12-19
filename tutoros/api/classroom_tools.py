"""Classroom observations and confirmed after-class records."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, PositiveInt

from tutoros import after_class, classroom, jobs, sessions
from tutoros.api.prep import require_worker
from tutoros.api.workspace import Local

router = APIRouter()


def session(db, sid, student=None, *, subject_id="english"):
    row = sessions.get_session(db, sid, subject_id=subject_id)
    if student is not None and student not in row["student_ids"]:
        raise HTTPException(404, "该学生未参加本次课。")
    return row


@router.get("/english/sessions/{sid}/capture")
def capture(sid: int, ws: Local):
    row = session(ws.database, sid)
    aliases = after_class.aliases_for(row)
    return {
        "pending": after_class.pending_capture(ws.database, sid),
        "blank": after_class.blank_note(aliases),
        "aliases": aliases,
    }


class Raw(BaseModel):
    text: str
    expected_revision: PositiveInt
    organize: bool = False


@router.post("/english/sessions/{sid}/capture")
def save_capture(sid: int, body: Raw, ws: Local):
    session(ws.database, sid)
    ident = after_class.store_capture(
        ws.database, sid, body.text, expected_revision=body.expected_revision
    )
    if body.organize:
        require_worker(ws.database)
        return {
            "id": ident,
            "job_id": jobs.enqueue(
                ws.database,
                "lesson_note_parse",
                {"capture_id": ident},
                dedupe_key=f"lesson-note:{ident}",
            ),
        }
    return {"id": ident}


@router.post("/english/sessions/{sid}/capture/{ident}/confirm")
def confirm(sid: int, ident: int, body: dict, ws: Local):
    current = capture(sid, ws)["pending"]
    if not current or current["id"] != ident:
        raise HTTPException(409, "课后速记已变化，请重新打开。")
    return {"lesson_id": after_class.confirm_capture(ws.database, ident, body)}


@router.get("/english/sessions/{sid}/retests/{student}")
@router.get("/sessions/{sid}/retests/{student}")
def retests(sid: int, student: int, ws: Local, paper_id: int | None = None, subject_id: str = "english"):
    row = session(ws.database, sid, student, subject_id=subject_id)
    view = classroom.teaching_view(ws.database, row, student, paper_id=paper_id)
    return {
        **view,
        "version": classroom.selection_version(view["observations"], view["paper_id"]),
        "followups": classroom.followups_for(ws.database, row, student),
    }


class RetestSelection(BaseModel):
    paper_id: PositiveInt
    numbers: list[PositiveInt]
    version: list[tuple[int, int]]


@router.put("/english/sessions/{sid}/retests/{student}")
@router.put("/sessions/{sid}/retests/{student}")
def select(sid: int, student: int, body: RetestSelection, ws: Local, subject_id: str = "english"):
    session(ws.database, sid, student, subject_id=subject_id)
    return classroom.save_retest_selection(
        ws.database,
        sid,
        student,
        body.paper_id,
        body.numbers,
        expected_version=tuple(body.version),
    )


class Result(BaseModel):
    question_id: PositiveInt
    expected_version: int
    passed: bool


@router.put("/english/sessions/{sid}/retests/{student}/{source}")
@router.put("/sessions/{sid}/retests/{student}/{source}")
def result(sid: int, student: int, source: int, body: Result, ws: Local, subject_id: str = "english"):
    session(ws.database, sid, student, subject_id=subject_id)
    classroom.record_retest(ws.database, sid, student, source, **body.model_dump())
    return {"saved": True}
