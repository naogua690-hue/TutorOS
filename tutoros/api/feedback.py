from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field, PositiveInt

from tutoros import parent_feedback, reports
from tutoros.api.workspace import Local

router = APIRouter(prefix="/feedback", tags=["feedback"])


class Note(BaseModel):
    subject_id: str
    student_id: PositiveInt
    raw: str
    request_token: str = Field(min_length=1, max_length=128)
    session_id: PositiveInt | None = None
    recover_saved_note: bool = False


class Sample(BaseModel):
    subject_id: str
    text: str
    kind: Literal["lesson", "stage"] = "lesson"
    extra_names: str = ""


class Feedback(BaseModel):
    subject_id: str
    student_id: PositiveInt
    mode: Literal["lesson", "stage"]
    draft: str = ""
    session_id: PositiveInt | None = None


@router.post("/notes")
def note(body: Note, ws: Local):
    if body.session_id:
        report = parent_feedback.capture_session_note(ws.database, **body.model_dump(exclude={"recover_saved_note"}))
        return {"report": report, "warning": None}
    report, warning = parent_feedback.capture_parent_feedback(ws.database, **body.model_dump(exclude={"session_id"}))
    return {"report": report, "warning": warning}


@router.post("/generate")
def generate(body: Feedback, ws: Local):
    text = parent_feedback.expand_parent_feedback(ws.database, **body.model_dump())
    return {"text": text}


@router.get("/samples")
def samples(subject_id: str, ws: Local):
    return reports.list_voice_samples(ws.database, subject_id=subject_id)


@router.post("/samples", status_code=201)
def add_sample(body: Sample, ws: Local):
    return {"id": reports.add_voice_sample(ws.database, **body.model_dump())}
