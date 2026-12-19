"""学情统计、建议与证据。"""
from datetime import date
import json

from tutoros.database import connection
from tutoros.knowledge import get_module, list_modules
from tutoros.lessons import ACTIVE_LESSON_SQL
from tutoros.students import timestamp
from tutoros.subjects import ENGLISH, MATH, require_membership
from tutoros.teaching import RecordConflictError, valid_date

STATUS_LABELS = {"new": "未学", "learned": "学过", "mastered": "掌握", "weak": "薄弱", "skipped": "跳过"}
EVIDENCE_LABELS = {"lesson": "课堂", "attempt": "作答", "exam": "考试", "teacher": "老师确认"}
CLASSROOM_OBSERVATION = "classroom_observation"

# 未关联课次的手工记录仍可计入。关联课次作废后留下原证据，供恢复或追溯。
_EVIDENCE_SOURCES = """
    FROM evidence e
    LEFT JOIN attempts a ON e.ref_table='attempts' AND a.id=e.ref_id
    LEFT JOIN sessions s ON s.id=CASE
        WHEN e.ref_table IN ('sessions','classroom_observation') THEN e.ref_id
        WHEN e.ref_table='attempts' THEN a.session_id END
    LEFT JOIN lessons l ON l.id=CASE WHEN e.ref_table='lessons' THEN e.ref_id ELSE s.lesson_id END
"""
_ACTIVE_EVIDENCE = f"""
    (e.ref_table<>:observation OR json_extract(e.result,'$.outcome')<>'void')
    AND coalesce(e.subject_id,'english')=:subject
    AND (a.id IS NULL OR coalesce(a.subject_id,'english')=:subject)
    AND (s.id IS NULL OR coalesce(s.subject_id,'english')=:subject)
    AND (l.id IS NULL OR (coalesce(l.subject_id,'english')=:subject AND (:subject<>'english' OR l.subject='英语')))
    AND (e.ref_table<>'exam_reviews' OR coalesce(json_extract(e.result,'$.superseded'),0)=0)
    AND (s.id IS NULL OR s.archived=0) AND (l.id IS NULL OR l.archived=0)
    AND (e.ref_table<>'lessons' OR l.id IS NULL OR ({ACTIVE_LESSON_SQL}))
"""


def learning_modules(db_path, subject_id):
    if subject_id == ENGLISH:
        return {module["id"]: module for module in list_modules()}
    if db_path is None:
        return {}
    from tutoros.subject_adapters import catalog

    modules = {module["id"]: module for module in catalog(db_path, subject_id)["modules"]}
    if subject_id == MATH:
        from tutoros.math_pack import PACK_ID
        from tutoros.subject_catalog import math_chapter_module_points
        from tutoros.subject_packs import active_pack

        pack = active_pack(db_path, subject_id)
        if pack and pack.manifest["id"] == PACK_ID:
            for mid, point, name in math_chapter_module_points():
                if mid in modules and point not in {p["id"] for p in modules[mid]["points"]}:
                    modules[mid]["points"].append({"id": point, "name": name})
    return modules


def modules_by_tag(modules):
    return {tag: module["id"] for module in modules.values()
            for tag in (module["id"], *(p["id"] for p in module.get("points", ())))}


def _require_module(modules, module_id):
    module = modules.get(module_id)
    if module is None:
        raise ValueError("请从该学科目录选择知识模块。")
    return module


def insert_evidence(conn, student_id, module_id, *, kind, result, happened_on, point_id=None, ref_table="",
                    ref_id=None, subject_id=ENGLISH, modules=None):
    module = get_module(module_id) if modules is None and subject_id == ENGLISH else _require_module(modules or {}, module_id)
    if point_id is not None and point_id not in {p["id"] for p in module.get("points", ())}:
        raise ValueError("细分点不属于所选模块。")
    if kind not in EVIDENCE_LABELS:
        raise ValueError("证据类型无效。")
    valid_date(happened_on, "证据日期")
    return conn.execute("""INSERT INTO evidence(student_id,module_id,point_id,kind,ref_table,ref_id,result,happened_on,created_at,subject_id)
                            VALUES (?,?,?,?,?,?,?,?,?,?)""",
                        (student_id, module_id, point_id, kind, ref_table, ref_id,
                         json.dumps(result, ensure_ascii=False), happened_on, timestamp(),
                         None if subject_id == ENGLISH else subject_id)).lastrowid


def add_evidence(db_path, student_id, module_id, *, subject_id=ENGLISH, **fields) -> int:
    modules = learning_modules(db_path, subject_id)
    with connection(db_path) as conn:
        if subject_id != ENGLISH:
            require_membership(conn, [student_id], subject_id)
        return insert_evidence(conn, student_id, module_id, subject_id=subject_id, modules=modules, **fields)


def _decode(row):
    evidence = dict(row)
    evidence["result"] = json.loads(evidence["result"])
    return evidence


def list_evidence(db_path, student_id, module_id, *, limit=50, subject_id=ENGLISH) -> list[dict]:
    _require_module(learning_modules(db_path, subject_id), module_id)
    with connection(db_path) as conn:
        if subject_id != ENGLISH:
            require_membership(conn, [student_id], subject_id)
        return [_decode(row) for row in conn.execute(
            f"""SELECT e.* {_EVIDENCE_SOURCES} WHERE e.student_id=:student AND e.module_id=:module
                AND {_ACTIVE_EVIDENCE} ORDER BY e.happened_on DESC,e.id DESC LIMIT :limit""",
            {"student": student_id, "module": module_id, "subject": subject_id,
             "observation": CLASSROOM_OBSERVATION, "limit": limit},
        )]


def _stats(conn, student_id, module, subject_id):
    params = {"student": student_id, "module": module["id"], "subject": subject_id,
              "observation": CLASSROOM_OBSERVATION,
              "tags": json.dumps([module["id"], *(p["id"] for p in module.get("points", ()))])}
    facts = conn.execute(f"""SELECT e.kind,e.result,e.happened_on,e.ref_table,e.ref_id,e.id {_EVIDENCE_SOURCES}
                             WHERE e.student_id=:student AND e.module_id=:module AND {_ACTIVE_EVIDENCE}
                             ORDER BY e.happened_on DESC,e.id DESC""", params).fetchall()
    attempts = conn.execute("""SELECT a.correct,a.happened_on FROM attempts a
           LEFT JOIN sessions s ON s.id=a.session_id LEFT JOIN lessons l ON l.id=s.lesson_id
           WHERE a.student_id=:student AND coalesce(a.subject_id,'english')=:subject
           AND (s.id IS NULL OR (s.archived=0 AND coalesce(s.subject_id,'english')=:subject))
           AND (l.id IS NULL OR (l.archived=0 AND coalesce(l.subject_id,'english')=:subject
                AND (:subject<>'english' OR l.subject='英语'))) AND (
           EXISTS (SELECT 1 FROM evidence e WHERE e.student_id=a.student_id AND e.module_id=:module
                   AND coalesce(e.subject_id,'english')=:subject
                   AND e.kind='attempt' AND e.ref_table='attempts' AND e.ref_id=a.id)
           OR (NOT EXISTS (SELECT 1 FROM evidence e WHERE e.student_id=a.student_id
                          AND coalesce(e.subject_id,'english')=:subject
                          AND e.kind='attempt' AND e.ref_table='attempts' AND e.ref_id=a.id)
               AND EXISTS (SELECT 1 FROM question_points p JOIN questions q ON q.id=p.question_id
                           WHERE p.question_id=a.question_id AND coalesce(q.subject_id,'english')=:subject
                           AND (p.point_id IN (SELECT value FROM json_each(:tags)) OR
                                (:subject='english' AND substr(p.point_id,1,instr(p.point_id,'.')-1)=:module)))))
           ORDER BY a.happened_on DESC,a.id DESC LIMIT 10""", params).fetchall()
    lessons, taught = set(), set()
    for row in facts:
        if row["kind"] == "lesson":
            source = (row["ref_table"], row["ref_id"]) if row["ref_id"] is not None else ("evidence", row["id"])
            result = json.loads(row["result"])
            role = result.get("role") if isinstance(result, dict) else result
            lessons.add(source)
            if role == "teach":
                taught.add(source)
    latest = max(facts[0]["happened_on"] if facts else "", attempts[0]["happened_on"] if attempts else "")
    return {"lessons": len(lessons), "taught": len(taught), "correct": sum(a["correct"] for a in attempts),
            "attempts": len(attempts), "evidence": len(facts), "latest": latest}


def module_stats(db_path, student_id, module_id, *, subject_id=ENGLISH) -> dict:
    module = _require_module(learning_modules(db_path, subject_id), module_id)
    with connection(db_path) as conn:
        return _stats(conn, student_id, module, subject_id)


def suggest_status(stats) -> str | None:
    attempts = stats.get("attempts", 0)
    if attempts >= 5:
        score = stats["correct"] / attempts
        if score >= 0.8:
            return "mastered"
        if score < 0.6:
            return "weak"
        return "learned"
    return "learned" if stats.get("taught") else None


def _status_key(subject_id, module_id):
    # student_modules has no subject column. Keep legacy English keys verbatim.
    return module_id if subject_id == ENGLISH else f"{subject_id}:{module_id}"


def overview(db_path, student_id, *, subject_id=ENGLISH) -> list[dict]:
    modules = learning_modules(db_path, subject_id)
    result = []
    with connection(db_path) as conn:
        if subject_id != ENGLISH:
            require_membership(conn, [student_id], subject_id)
        current = {row["module_id"]: dict(row) for row in conn.execute(
            "SELECT * FROM student_modules WHERE student_id=?", (student_id,),
        )}
        for module in modules.values():
            entry = current.get(_status_key(subject_id, module["id"]), {})
            stats = _stats(conn, student_id, module, subject_id)
            status = entry.get("status", "new")
            suggestion = suggest_status(stats)
            result.append({"module": module, "status": status, "updated_at": entry.get("updated_at"),
                           "suggestion": suggestion if suggestion != status else None, "stats": stats})
    return result


def set_status(db_path, student_id, module_id, status, *, by="teacher", expected_updated_at=None,
               subject_id=ENGLISH) -> None:
    modules = learning_modules(db_path, subject_id)
    module = _require_module(modules, module_id)
    key = _status_key(subject_id, module_id)
    if status not in STATUS_LABELS or by not in ("teacher", "suggestion") or (by == "suggestion" and status == "skipped"):
        raise ValueError("请选择有效的学情状态。")
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if subject_id != ENGLISH:
            require_membership(conn, [student_id], subject_id)
        previous = conn.execute("SELECT status,updated_at FROM student_modules WHERE student_id=? AND module_id=?",
                                (student_id, key)).fetchone()
        if expected_updated_at is not None and expected_updated_at != (previous["updated_at"] if previous else ""):
            raise RecordConflictError("学情已在别处修改，请刷新后重试。")
        stats = _stats(conn, student_id, module, subject_id) if by == "suggestion" else None
        if stats is not None and suggest_status(stats) != status:
            raise RecordConflictError("建议依据已变化，请刷新后再确认。")
        old = previous["status"] if previous else "new"
        if old == status:
            return
        conn.execute("""INSERT INTO student_modules(student_id,module_id,status,set_by,updated_at) VALUES (?,?,?,?,?)
                        ON CONFLICT(student_id,module_id) DO UPDATE SET status=excluded.status,
                        set_by=excluded.set_by,updated_at=excluded.updated_at""",
                     (student_id, key, status, by, timestamp()))
        result = {"before": old, "status": status, "confirmed_suggestion": by == "suggestion"}
        if stats is not None:
            result["basis"] = stats
        insert_evidence(conn, student_id, module_id, kind="teacher", ref_table="student_modules",
                        result=result, happened_on=date.today().isoformat(), subject_id=subject_id, modules=modules)
