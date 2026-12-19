from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, PositiveInt

from tutoros import learning, lessons, students, teaching
from tutoros.api.workspace import Local
from tutoros.subjects import students_for_subject

router = APIRouter(tags=["students"])


class StudentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: students.StudentProfile
    subject_profiles: list[students.SubjectProfile] | None = None
    quick_summary: str | None = None


class StudentUpdate(StudentInput):
    expected_revision: PositiveInt


class ArchiveInput(BaseModel):
    archived: bool
    expected_revision: PositiveInt


@router.get("/students")
def directory(ws: Local, keyword: str = "", grade: str = "", subject_id: str | None = None):
    rows = students.list_students(ws.database, keyword, grade)
    return students_for_subject(ws.database, rows, subject_id) if subject_id else rows


@router.post("/students", status_code=201)
def create(body: StudentInput, ws: Local):
    ident = students.create_student(ws.database, body.profile, body.subject_profiles, quick_summary=body.quick_summary)
    return students.get_student(ws.database, ident)


@router.get("/students/{student_id}")
def detail(student_id: int, ws: Local):
    return students.get_student(ws.database, student_id)


@router.put("/students/{student_id}")
def update(student_id: int, body: StudentUpdate, ws: Local):
    students.update_student(ws.database, student_id, body.profile, body.subject_profiles,
                            quick_summary=body.quick_summary, expected_revision=body.expected_revision)
    return students.get_student(ws.database, student_id)


@router.get("/students/{student_id}/lessons")
def timeline(student_id: int, ws: Local, subject_id: str | None = None, include_archived: bool = False):
    return lessons.list_lessons(ws.database, student_id, subject_id=subject_id,
                               include_archived=include_archived, with_personal=True)


@router.get("/students/{student_id}/learning")
def evidence(student_id: int, ws: Local, subject_id: str = "english"):
    return learning.overview(ws.database, student_id, subject_id=subject_id)


@router.put("/lessons/{lesson_id}/archived")
def archive(lesson_id: int, body: ArchiveInput, ws: Local):
    teaching.set_archived(ws.database, "lesson", lesson_id, body.archived, body.expected_revision)
    return {"archived": body.archived}


class DeleteConfirmation(BaseModel):
    confirmed_name: str
    expected_revision: PositiveInt


@router.post("/students/{student_id}/delete")
def delete(student_id:int,body:DeleteConfirmation,ws:Local):
    students.delete_student(ws.database,student_id,confirmed_name=body.confirmed_name,expected_revision=body.expected_revision)
    return {"deleted":True}


@router.get("/profile-fields")
def profile_fields(stage:str,subject:str,ws:Local):
    from tutoros.catalog import foundation_modules, STAGES
    if stage not in STAGES:
        raise ValueError("请选择初中或高中。")
    return dict(foundation_modules(stage,subject))
