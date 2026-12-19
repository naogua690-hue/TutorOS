"""学生档案模型与 SQLite 存储；不依赖网页框架。"""

from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import json

from tutoros.database import connection, initialize_database

from tutoros.catalog import STAGES, foundation_modules, legacy_foundation_modules
from tutoros.quick_notes import SUMMARY_LIMIT
from tutoros.subjects import sync_student_subjects


@dataclass(frozen=True)
class StudentProfile:
    name: str
    grade: str
    subjects: str = ""
    textbook: str = ""
    current_scores: str = ""
    personality: str = ""
    learning_foundation: str = ""
    execution_ability: str = ""
    teaching_preferences: str = ""
    notes: str = ""
    school_stage: str = ""

    def validated(self, registered=()) -> "StudentProfile":
        values = asdict(self)
        for key, value in values.items():
            if not isinstance(value, str):
                raise ValueError("档案字段必须是文字。")
            values[key] = value.strip()
        if not values["name"]:
            raise ValueError("请填写学生姓名或称呼。")
        if not values["grade"]:
            raise ValueError("请填写年级。")
        if values["school_stage"]:
            stage = STAGES.get(values["school_stage"])
            if stage is None or values["grade"] not in stage["grades"]:
                raise ValueError("请选择与学段对应的年级。")
            subjects = values["subjects"].split("、")
            if not values["subjects"] or any(subject not in stage["subjects"] and subject not in registered for subject in subjects):
                raise ValueError("请至少选择一门该学段的授课学科。")
        limits = {"name": 80, "grade": 40, "subjects": 200, "textbook": 300}
        for key, value in values.items():
            limit = limits.get(key, 3000)
            if len(value) > limit:
                raise ValueError(f"字段 {FIELD_LABELS[key]} 最多允许 {limit} 个字符。")
        return StudentProfile(**values)


FIELD_LABELS = {
    "name": "姓名或称呼", "grade": "年级", "subjects": "授课科目",
    "textbook": "教材版本", "current_scores": "当前成绩描述",
    "personality": "性格特点", "learning_foundation": "学习基础",
    "execution_ability": "作业与执行能力", "teaching_preferences": "教学风格偏好",
    "notes": "其他备注", "school_stage": "学段",
}
PROFILE_COLUMNS = tuple(field.name for field in fields(StudentProfile))


class StudentNotFoundError(LookupError):
    """学生已经被删除或编号不存在。"""


class StudentConflictError(ValueError):
    """学生档案在开始编辑后发生了变化。"""


@dataclass(frozen=True)
class SubjectProfile:
    school_stage: str
    subject: str
    current_scores: str = ""
    learning_foundation: dict[str, str] = field(default_factory=dict)
    notes: str = ""

    def validated(self, registered=()) -> "SubjectProfile":
        if (self.school_stage not in STAGES
                or self.subject not in STAGES[self.school_stage]["subjects"] and self.subject not in registered):
            raise ValueError("学科不属于所选学段。")
        permitted = dict((*foundation_modules(self.school_stage, self.subject),
                          *legacy_foundation_modules(self.school_stage, self.subject)))
        if not isinstance(self.learning_foundation, dict):
            raise ValueError("分项学习基础必须按模块填写。")
        foundation = {}
        for key, value in self.learning_foundation.items():
            if key not in permitted:
                raise ValueError("学习基础包含不属于该学科的模块。")
            foundation[key] = validate_description(value)
        return SubjectProfile(self.school_stage, self.subject,
                              validate_description(self.current_scores), foundation,
                              validate_description(self.notes))


def validate_description(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("成绩和学习基础必须是文字。")
    if len(value.strip()) > 3000:
        raise ValueError("每项成绩、基础或说明最多允许 3000 个字符。")
    return value.strip()



def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def validate_subject_profiles(profiles: list[SubjectProfile] | None, registered=()) -> list[SubjectProfile]:
    validated = [profile.validated(registered) for profile in (profiles or [])]
    keys = [(profile.school_stage, profile.subject) for profile in validated]
    if len(set(keys)) != len(keys):
        raise ValueError("同一学生同一学段的学科档案不能重复。")
    return validated


def save_subject_profiles(conn: sqlite3.Connection, student_id: int, profiles: list[SubjectProfile]) -> None:
    for profile in profiles:
        conn.execute("""
            INSERT INTO student_subject_profiles
                (student_id, school_stage, subject, current_scores, learning_foundation, notes, subject_id)
            VALUES (?, ?, ?, ?, ?, ?, (SELECT id FROM subjects WHERE name=?))
            ON CONFLICT(student_id, school_stage, subject) DO UPDATE SET
                current_scores=excluded.current_scores,
                learning_foundation=excluded.learning_foundation, notes=excluded.notes,
                subject_id=coalesce(excluded.subject_id,student_subject_profiles.subject_id)
        """, (student_id, profile.school_stage, profile.subject, profile.current_scores,
              json.dumps(profile.learning_foundation, ensure_ascii=False), profile.notes, profile.subject))


def create_student(db_path: Path | str, profile: StudentProfile,
                   subject_profiles: list[SubjectProfile] | None = None, *, quick_summary: str | None = None) -> int:
    with connection(db_path) as conn:
        return insert_student(conn, profile, subject_profiles, quick_summary=quick_summary)


def insert_student(conn, profile, subject_profiles=None, *, quick_summary=None):
    registered = {r[0] for r in conn.execute("SELECT name FROM subjects")}
    values = asdict(profile.validated(registered))
    details = validate_subject_profiles(subject_profiles, registered)
    quick_summary = validate_summary(quick_summary)
    now = timestamp()
    columns = (*PROFILE_COLUMNS, "created_at", "updated_at")
    placeholders = ", ".join("?" for _ in columns)
    cursor = conn.execute(f"INSERT INTO students ({', '.join(columns)}) VALUES ({placeholders})",
                          (*values.values(), now, now))
    student_id = int(cursor.lastrowid)
    sync_student_subjects(conn, student_id, values["subjects"].split("、"))
    save_subject_profiles(conn, student_id, details)
    if quick_summary is not None:
        conn.execute("UPDATE students SET quick_summary=? WHERE id=?", (quick_summary, student_id))
    return student_id


def get_student(db_path: Path | str, student_id: int) -> dict:
    with connection(db_path) as conn:
        conn.execute("BEGIN")
        row = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
        subject_rows = conn.execute("SELECT * FROM student_subject_profiles WHERE student_id = ? ORDER BY school_stage, subject",
                                    (student_id,)).fetchall()
    if row is None:
        raise StudentNotFoundError("该学生档案已不存在，请刷新后重试。")
    result = dict(row)
    result["subject_profiles"] = []
    for detail in subject_rows:
        item = dict(detail)
        item.pop("student_id")
        item.pop("subject_id")
        item["learning_foundation"] = json.loads(item["learning_foundation"])
        result["subject_profiles"].append(item)
    return result


def list_students(db_path: Path | str, keyword: str = "", grade: str = "") -> list[dict]:
    clauses, params = [], []
    if keyword.strip():
        # LIKE 的通配符按普通字符查询，所有用户输入使用 SQL 参数。
        escaped = keyword.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append("(name LIKE ? ESCAPE '\\' OR subjects LIKE ? ESCAPE '\\' OR textbook LIKE ? ESCAPE '\\')")
        params.extend([f"%{escaped}%"] * 3)
    if grade:
        clauses.append("grade = ?")
        params.append(grade)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with connection(db_path) as conn:
        rows = conn.execute("SELECT * FROM students" + where + " ORDER BY id DESC", params).fetchall()
    return [dict(row) for row in rows]


def update_student(db_path: Path | str, student_id: int, profile: StudentProfile,
                   subject_profiles: list[SubjectProfile] | None = None, *, quick_summary: str | None = None,
                   expected_revision: int | None = None) -> None:
    quick_summary = validate_summary(quick_summary)
    assignments = ", ".join(f"{column} = ?" for column in PROFILE_COLUMNS)
    with connection(db_path) as conn:
        registered = {r[0] for r in conn.execute("SELECT name FROM subjects")}
        values = asdict(profile.validated(registered))
        details = validate_subject_profiles(subject_profiles, registered)
        cursor = conn.execute(
            f"""UPDATE students SET {assignments}, updated_at=?,revision=revision+1
                WHERE id=? AND (? IS NULL OR revision=?)""",
            (*values.values(), timestamp(), student_id, expected_revision, expected_revision),
        )
        if cursor.rowcount != 1:
            if not conn.execute("SELECT 1 FROM students WHERE id=?", (student_id,)).fetchone():
                raise StudentNotFoundError("该学生档案已不存在，请刷新后重试。")
            raise StudentConflictError("档案已在别处更新。当前表单已保留，请先核对最新档案。")
        # 只更新提交的分科资料；切换学段或取消选科不会隐式删除已保存的基础。
        sync_student_subjects(conn, student_id, values["subjects"].split("、"))
        save_subject_profiles(conn, student_id, details)
        if quick_summary is not None:
            conn.execute("UPDATE students SET quick_summary=? WHERE id=?", (quick_summary, student_id))


def validate_summary(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > SUMMARY_LIMIT:
        raise ValueError(f"学习情况速记必须是文字，最多 {SUMMARY_LIMIT} 个字符。")
    return value.strip()


def ensure_job_students(conn, params) -> None:
    """在任务入队的写事务内验证档案仍存在，避免与删除并发造成脱链。"""
    ids = list(params.get("students") or ())
    if params.get("student_id") is not None:
        ids.append(params["student_id"])
    if any(not conn.execute("SELECT 1 FROM students WHERE id=?", (sid,)).fetchone() for sid in ids):
        raise ValueError("任务关联的学生档案已不存在，请重新选择学生。")


def delete_student(db_path: Path | str, student_id: int, *, confirmed_name=None, expected_revision=None) -> None:
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if expected_revision is not None:
            row = conn.execute("SELECT name,revision FROM students WHERE id=?",(student_id,)).fetchone()
            if not row or row["revision"] != expected_revision or row["name"] != confirmed_name:
                raise StudentConflictError("学生档案或确认姓名已变化。请重新核对。")
        if conn.execute("""SELECT 1 FROM parent_feedback_submissions WHERE student_id=? AND state='pending'
                           LIMIT 1""", (student_id,)).fetchone():
            raise ValueError("该学生有正在处理的课堂速记，不能永久删除。")
        jobs = conn.execute("""SELECT id,kind,status FROM jobs
            WHERE status IN ('queued','running','done') AND json_valid(params) AND (
                CAST(json_extract(params,'$.student_id') AS TEXT)=? OR EXISTS (
                    SELECT 1 FROM json_each(params,'$.students')
                    WHERE type IN ('integer','text') AND CAST(value AS TEXT)=?))
            ORDER BY id""", (str(student_id), str(student_id))).fetchall()
        if jobs:
            states = {"queued": "排队", "running": "进行中", "done": "已完成"}
            kinds = {"free_prep": "备课", "exam_scan": "试卷识别", "exam_study": "考后分析"}
            tasks = "、".join(f"#{job['id']} {kinds.get(job['kind'], job['kind'])}（{states[job['status']]}）" for job in jobs)
            raise ValueError(f"该学生仍有关联任务，不能永久删除。{tasks}")
        for table in ("history_reviews", "analysis_reviews", "lesson_students", "lesson_plan_students",
                      "session_students", "student_modules", "evidence", "attempts", "reports", "exam_reviews", "stage_reports"):
            if conn.execute(f"SELECT 1 FROM {table} WHERE student_id = ? LIMIT 1", (student_id,)).fetchone():
                raise ValueError("该学生已有教学记录（含已作废记录），不能永久删除。请保留档案。")
        cursor = conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
        if cursor.rowcount != 1:
            raise StudentNotFoundError("该学生档案已不存在，请刷新后重试。")

