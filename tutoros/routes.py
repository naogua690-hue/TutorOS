"""学生路线、考试日期和可解释的下一课建议。"""
from datetime import date, timedelta
import json

from tutoros.database import connection
from tutoros.exam_review import EXAM_SCOPE_MARKER, exam_scope_prefix, recent_exam_modules
from tutoros.learning import STATUS_LABELS, learning_modules, overview
from tutoros.students import timestamp
from tutoros.subjects import ENGLISH, require_membership, require_subject
from tutoros.teaching import RecordConflictError, clean_text

EXAM_WINDOW_DAYS = 14
RECENT_DAYS = 30


def _require_student(conn, student_id):
    if not conn.execute("SELECT 1 FROM students WHERE id=?", (student_id,)).fetchone():
        raise ValueError("学生档案已不存在，请刷新后重试。")


def _saved_routes(row):
    # A student_routes row predates multi-subject routes. Read its original English list and revision.
    if row is None:
        return {}
    saved = json.loads(row["module_ids"])
    return {ENGLISH: {"modules": saved, "revision": row["revision"]}} if isinstance(saved, list) else saved


def get_route(db_path, student_id, *, subject_id=ENGLISH):
    modules = learning_modules(db_path, subject_id)
    with connection(db_path) as conn:
        _require_student(conn, student_id)
        if subject_id == ENGLISH:
            template = conn.execute("SELECT name,module_ids FROM routes WHERE id='foundation'").fetchone()
            name, default = template["name"], json.loads(template["module_ids"]) or list(modules)
        else:
            require_membership(conn, [student_id], subject_id)
            subject = require_subject(conn, subject_id)
            name, default = f"{subject['name']}学习路线", list(modules)
        row = conn.execute("SELECT * FROM student_routes WHERE student_id=?", (student_id,)).fetchone()
    saved = _saved_routes(row).get(subject_id)
    return {"name": name, **(saved or {"modules": default, "revision": 0})}


def save_route(db_path, student_id, modules, *, expected_revision, subject_id=ENGLISH):
    valid = learning_modules(db_path, subject_id)
    if not isinstance(modules, (list, tuple)) or any(not isinstance(mid, str) or mid not in valid for mid in modules):
        raise ValueError("路线包含无效模块，请重新选择。")
    if not modules or len(modules) != len(set(modules)):
        raise ValueError("路线至少保留一个模块，每个模块只能出现一次。")
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _require_student(conn, student_id)
        if subject_id != ENGLISH:
            require_membership(conn, [student_id], subject_id)
        row = conn.execute("SELECT revision,module_ids FROM student_routes WHERE student_id=?", (student_id,)).fetchone()
        saved = _saved_routes(row)
        current = saved.get(subject_id)
        if (current["revision"] if current else 0) != expected_revision:
            raise RecordConflictError("路线已在别处更新，请刷新后重试。")
        if current and current["modules"] == list(modules):
            return expected_revision
        saved[subject_id] = {"modules": list(modules), "revision": expected_revision + 1}
        english = saved.get(ENGLISH, {})
        payload = english["modules"] if saved.keys() == {ENGLISH} else saved
        conn.execute("""INSERT INTO student_routes(student_id,route_id,module_ids,revision,updated_at)
                        VALUES (?,'foundation',?,?,?) ON CONFLICT(student_id) DO UPDATE SET
                        module_ids=excluded.module_ids,revision=excluded.revision,updated_at=excluded.updated_at""",
                     (student_id, json.dumps(payload), english.get("revision", 0), timestamp()))
    return expected_revision + 1


def _exam_prefix(subject_id):
    return "" if subject_id == ENGLISH else exam_scope_prefix(subject_id)


# exam_dates has no subject column. English titles remain in the original format.
_EXAM_SCOPE = """((?='' AND substr(title,1,1)<>?) OR (?<>'' AND instr(title,?)=1))"""


def list_exams(db_path, student_id, *, since=None, subject_id=ENGLISH):
    prefix = _exam_prefix(subject_id)
    with connection(db_path) as conn:
        if subject_id != ENGLISH:
            require_membership(conn, [student_id], subject_id)
        return [{**dict(row), "title": row["title"][len(prefix):]} for row in conn.execute(
            f"""SELECT * FROM exam_dates WHERE student_id=? AND (? IS NULL OR exam_date>=?) AND {_EXAM_SCOPE}
                ORDER BY exam_date,id""", (student_id, since, since, prefix, EXAM_SCOPE_MARKER, prefix, prefix))]


def save_exam(db_path, student_id, title, exam_date, *, subject_id=ENGLISH):
    title = clean_text(title, "考试名称", 80, required=True)
    try:
        if date.fromisoformat(exam_date).isoformat() != exam_date:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("请选择有效的考试日期。") from None
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _require_student(conn, student_id)
        if subject_id != ENGLISH:
            require_membership(conn, [student_id], subject_id)
        conn.execute("INSERT OR IGNORE INTO exam_dates(student_id,title,exam_date,created_at) VALUES (?,?,?,?)",
                     (student_id, _exam_prefix(subject_id) + title, exam_date, timestamp()))


def remove_exam(db_path, student_id, exam_id, *, subject_id=ENGLISH):
    prefix = _exam_prefix(subject_id)
    with connection(db_path) as conn:
        if subject_id != ENGLISH:
            require_membership(conn, [student_id], subject_id)
        conn.execute(f"DELETE FROM exam_dates WHERE student_id=? AND id=? AND {_EXAM_SCOPE}",
                     (student_id, exam_id, prefix, EXAM_SCOPE_MARKER, prefix, prefix))


def recommend(db_path, student_id, *, today=None, subject_id=ENGLISH):
    today = today or date.today()
    route = get_route(db_path, student_id, subject_id=subject_id)
    records = {item["module"]["id"]: item for item in overview(db_path, student_id, subject_id=subject_id)}
    exams = list_exams(db_path, student_id, since=today.isoformat(), subject_id=subject_id)
    result = []
    eligible = [mid for mid in route["modules"] if mid in records and records[mid]["status"] not in ("mastered", "skipped")]
    if eligible:
        mid = eligible[0]
        state = records[mid]["status"]
        stats = records[mid]["stats"]
        role = "review" if state in ("learned", "weak") else "teach"
        if state == "new":
            role = "review" if stats["taught"] else "teach"
        reason = "学习路线中第一个尚未确认掌握的模块。"
        if stats["taught"]:
            reason += f"已有 {stats['taught']} 次新讲记录，建议复习核对。"
        elif state != "new":
            reason += f"当前学情为「{STATUS_LABELS[state]}」。"
        result.append({"module_id": mid, "role": role, "reason": reason})
    recent = (today - timedelta(days=RECENT_DAYS)).isoformat()
    weak = [mid for mid in eligible[1:] if records[mid]["stats"]["latest"] >= recent and
            (records[mid]["status"] == "weak" or records[mid]["suggestion"] == "weak")]
    if weak:
        mid = max(weak, key=lambda module: records[module]["stats"]["latest"])
        item = records[mid]
        stats = item["stats"]
        basis = "老师已标为薄弱" if item["status"] == "weak" else "近期作答提示需要复习"
        if stats["attempts"]:
            basis += f"，最近 {stats['attempts']} 题答对 {stats['correct']} 题"
        result.append({"module_id": mid, "role": "review", "reason": f"{basis}。最近记录 {stats['latest']}。"})
    if subject_id == ENGLISH and exams and exams[0]["exam_date"] <= (today + timedelta(days=EXAM_WINDOW_DAYS)).isoformat():
        seen = {item["module_id"] for item in result}
        reading = next((mid for mid in eligible if mid not in seen and records[mid]["module"]["group"] == "reading"), None)
        if reading:
            exam = exams[0]
            result.append({"module_id": reading, "role": "review", "reason": f"临近{exam['title']}（{exam['exam_date']}），可选做阅读练习。"})
    focus = [{"module_id": mid, "role": "review", "reason": f"{title}考后复盘已记录待巩固考点。"}
             for mid, title in recent_exam_modules(db_path, student_id, since=recent, until=today.isoformat(),
                                                   subject_id=subject_id)
             if mid in records and records[mid]["status"] != "skipped"][:2]
    exam_ids = {item["module_id"] for item in focus}
    return {"route": route, "recommendations": focus + [item for item in result if item["module_id"] not in exam_ids],
            "next_exam": exams[0] if exams else None}
