"""课次的计划、关联记录和状态。"""
from datetime import date
from json import dumps, loads

from tutoros.database import connection
from tutoros.knowledge import get_module
from tutoros.students import timestamp
from tutoros.subjects import ENGLISH, require_membership
from tutoros.syllabus import list_units
from tutoros.teaching import RecordConflictError, clean_text, valid_date

STATUSES = ("planned", "prepared", "taught", "recorded", "reported")
STATUS_LABELS = dict(zip(STATUSES, ("已排课", "已备课", "已上课", "已记录", "已反馈")))
ROLES = {"teach": "新讲", "review": "复习", "test": "检测"}
COURSE_KINDS = {"module": "模块课", "unit": "单元课", "free": "自由课"}


def validate_modules(modules):
    clean = []
    for module_id, role in modules:
        get_module(module_id)
        if role not in ROLES:
            raise ValueError("请选择有效的模块用途。")
        clean.append((module_id, role))
    return list(dict.fromkeys(clean))


def validate_course_plan(plan, modules):
    if plan is None:  # Older and manually arranged sessions have no explicit course plan.
        return None
    kinds = plan.get("kinds") if isinstance(plan, dict) else None
    if (not isinstance(kinds, (list, tuple)) or not kinds
            or any(not isinstance(k, str) or k not in COURSE_KINDS for k in kinds)):
        raise ValueError("请选择至少一种课型。")
    kinds = [kind for kind in COURSE_KINDS if kind in kinds]
    if "module" in kinds and not modules:
        raise ValueError("模块课至少选择一个新讲或复习模块。")
    if "module" not in kinds and modules:
        raise ValueError("请先选择模块课，再安排新讲或复习模块。")
    result = {"kinds": kinds}
    if "unit" in kinds:
        unit = plan.get("unit") or {}
        book = unit.get("book") if isinstance(unit, dict) else None
        code = unit.get("code") if isinstance(unit, dict) else None
        if not book or not code:
            raise ValueError("请选择单元课的教材册别和单元。")
        selected = next((item for item in list_units(book) if item["unit_code"] == code and not code.endswith("-CUSTOM")), None)
        if selected is None:
            raise ValueError("请选择与教材册别匹配的单元。")
        result["unit"] = {"book": book, "code": code, "title": selected["title"]}
    if "free" in kinds:
        result["free_brief"] = clean_text(plan.get("free_brief", ""), "自由课要求", limit=6000)
    return result


def course_scope(plan, modules):
    """给组课引擎的范围，独立材料和已排课次使用同样的字段。"""
    anchor = {"课型": plan["kinds"]}
    if "module" in plan["kinds"]:
        anchor["模块安排"] = dict(modules)
        anchor["模块"] = list(anchor["模块安排"])
    if unit := plan.get("unit"):
        anchor.update({"册别": unit["book"], "单元编号": unit["code"], "单元或专项": unit["title"]})
    return anchor


def course_anchor(session):
    plan = session.get("course_plan")
    modules = [m for m in session["modules"] if m["phase"] == "planned"]
    if not plan:
        return {"模块": [m["module_id"] for m in modules], "分钟": session["duration_minutes"]}
    return {**course_scope(plan, [(m["module_id"], m["role"]) for m in modules]),
            "分钟": session["duration_minutes"], "日期": session["session_date"]}


def _validate_schedule(session_date, duration_minutes):
    try:
        if date.fromisoformat(session_date).isoformat() != session_date:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("请选择有效的授课日期。") from None
    if type(duration_minutes) is not int or not 1 <= duration_minutes <= 720:
        raise ValueError("课时应为 1～720 分钟。")


def create_session(db_path, session_date, student_ids, *, duration_minutes=120, modules=(), note="",
                   reuse_same_plan=False, course_plan=None, subject_id=None) -> int:
    _validate_schedule(session_date, duration_minutes)
    ids = list(dict.fromkeys(student_ids))
    if not 1 <= len(ids) <= 2 or any(type(student_id) is not int for student_id in ids):
        raise ValueError("请选择一位或两位学生。")
    if subject_id not in (None, ENGLISH) and (modules or course_plan is not None):
        raise ValueError("本学科请先用普通排课安排日期和课时。")
    modules = validate_modules(modules)
    course_plan = validate_course_plan(course_plan, modules)
    note = clean_text(note, "课次备注")
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if any(not conn.execute("SELECT 1 FROM students WHERE id=?", (sid,)).fetchone() for sid in ids):
            raise ValueError("所选学生已不存在，请刷新后重试。")
        if subject_id is not None:
            require_membership(conn, ids, subject_id)
        if reuse_same_plan:
            existing = conn.execute("""SELECT * FROM sessions WHERE session_date=? AND duration_minutes=?
                                       AND archived=0 AND status IN ('planned','prepared')
                                       AND coalesce(subject_id,'english')=?""",
                                    (session_date, duration_minutes, subject_id or ENGLISH)).fetchall()
            for row in existing:
                session = _details(conn, row)
                planned = {(m["module_id"], m["role"]) for m in session["modules"] if m["phase"] == "planned"}
                if (set(session["student_ids"]) == set(ids) and planned == set(modules)
                        and session["course_plan"] == course_plan):
                    return session["id"]
        now = timestamp()
        sid = conn.execute(
            "INSERT INTO sessions(session_date,duration_minutes,note,created_at,updated_at,subject_id) VALUES (?,?,?,?,?,?)",
            (session_date, duration_minutes, note, now, now, subject_id),
        ).lastrowid
        conn.executemany("INSERT INTO session_students(session_id,student_id) VALUES (?,?)", [(sid, student) for student in ids])
        conn.executemany("INSERT INTO session_modules(session_id,module_id,role,phase) VALUES (?,?,?,'planned')",
                         [(sid, module, role) for module, role in modules])
        if course_plan:
            conn.execute("INSERT INTO session_preps(session_id,blocks,revision,updated_at) VALUES (?,?,1,?)",
                         (sid, dumps({"course_plan": course_plan}, ensure_ascii=False), now))
    return sid


def update_session_plan(db_path, session_id, session_date, duration_minutes, modules, course_plan, *,
                        expected_revision, prep_revision):
    """Save the plan for an existing lesson and retain any replaced preparation."""
    _validate_schedule(session_date, duration_minutes)
    modules = validate_modules(modules)
    course_plan = validate_course_plan(course_plan, modules)
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = read_session(conn, session_id)
        prep = conn.execute("SELECT blocks,revision FROM session_preps WHERE session_id=?", (session_id,)).fetchone()
        if row["revision"] != expected_revision or (prep["revision"] if prep else 0) != prep_revision:
            raise RecordConflictError("课次或备课已变化，请刷新后重新修改计划。")
        if row["archived"] or row["status"] not in ("planned", "prepared"):
            raise ValueError("只有尚未授课且未作废的课次可以调整计划。")
        existing = {(item["module_id"], item["role"]) for item in row["modules"] if item["phase"] == "planned"}
        existing_plan = row["course_plan"] or ({"kinds": ["module"]} if existing else None)
        changed = set(modules) != existing or course_plan != existing_plan
        if not changed and (session_date, duration_minutes) == (row["session_date"], row["duration_minutes"]):
            return
        now = timestamp()
        conn.execute("""UPDATE sessions SET session_date=?,duration_minutes=?,status=?,plan_id=?,
                       revision=revision+1,updated_at=? WHERE id=? AND revision=?""",
                     (session_date, duration_minutes, "planned" if changed else row["status"],
                      None if changed else row["plan_id"], now, session_id, expected_revision))
        if not changed:
            return
        conn.execute("DELETE FROM session_modules WHERE session_id=? AND phase='planned'", (session_id,))
        conn.executemany("INSERT INTO session_modules(session_id,module_id,role,phase) VALUES (?,?,?,'planned')",
                         [(session_id, module, role) for module, role in modules])
        prior = loads(prep["blocks"]) if prep else {}
        history = prior.pop("previous_preparations", [])
        if "guides" in prior or "free" in prior:
            history.append({"revision": prep_revision, "blocks": prior})
        blocks = {"course_plan": course_plan} if course_plan else {}
        if history:
            blocks["previous_preparations"] = history
        conn.execute("""INSERT INTO session_preps(session_id,blocks,revision,updated_at) VALUES (?,?,?,?)
                       ON CONFLICT(session_id) DO UPDATE SET blocks=excluded.blocks,revision=excluded.revision,
                       updated_at=excluded.updated_at""",
                     (session_id, dumps(blocks, ensure_ascii=False), prep_revision + 1, now))


def _details(conn, row):
    session = dict(row)
    session["subject_id"] = session["subject_id"] or ENGLISH
    sid = session["id"]
    session["student_ids"] = [item[0] for item in conn.execute(
        "SELECT student_id FROM session_students WHERE session_id=? ORDER BY student_id", (sid,),
    )]
    session["modules"] = [dict(item) for item in conn.execute(
        "SELECT module_id,role,phase FROM session_modules WHERE session_id=? ORDER BY phase,module_id,role", (sid,),
    )]
    info = conn.execute("""SELECT
        (SELECT json_extract(blocks,'$.course_plan') FROM session_preps WHERE session_id=?) AS course_plan,
        COALESCE((SELECT archived FROM lessons WHERE id=?),0) AS lesson_archived""",
                        (sid, session["lesson_id"])).fetchone()
    session["course_plan"] = loads(info["course_plan"]) if info["course_plan"] else None
    session["lesson_archived"] = bool(info["lesson_archived"])
    return session


def read_session(conn, session_id) -> dict:
    row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise ValueError("这节课不存在，请刷新后重选。")
    return _details(conn, row)


def get_session(db_path, session_id, *, subject_id=None) -> dict:
    with connection(db_path) as conn:
        row = read_session(conn, session_id)
        if subject_id is not None and (row["subject_id"] or ENGLISH) != subject_id:
            raise ValueError("该课次不属于当前学科。")
        return row


def list_sessions(db_path, student_id=None, *, include_archived=False, limit=50, subject_id=None) -> list[dict]:
    clauses, args = [], []
    if student_id is not None:
        clauses.append("EXISTS (SELECT 1 FROM session_students x WHERE x.session_id=s.id AND x.student_id=?)")
        args.append(student_id)
    if not include_archived:
        clauses.append("s.archived=0")
    if subject_id is not None:
        clauses.append("coalesce(s.subject_id,'english')=?")
        args.append(subject_id)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with connection(db_path) as conn:
        rows = conn.execute("SELECT s.* FROM sessions s" + where + " ORDER BY session_date DESC,s.id DESC LIMIT ?",
                            (*args, limit)).fetchall()
        return [_details(conn, row) for row in rows]


def list_archived_sessions(db_path, *, limit=50, subject_id=None):
    with connection(db_path) as conn:
        rows = conn.execute("""SELECT * FROM sessions WHERE archived=1
                               AND (? IS NULL OR coalesce(subject_id,'english')=?)
                               ORDER BY session_date DESC,id DESC LIMIT ?""", (subject_id, subject_id, limit)).fetchall()
        return [_details(conn, row) for row in rows]


def list_pending_sessions(db_path, student_id=None):
    with connection(db_path) as conn:
        rows = conn.execute("""SELECT s.* FROM sessions s WHERE s.archived=0 AND s.status IN ('planned','prepared')
                            AND (? IS NULL OR EXISTS (SELECT 1 FROM session_students p
                            WHERE p.session_id=s.id AND p.student_id=?))
                            ORDER BY s.session_date,s.id""", (student_id, student_id)).fetchall()
        return [_details(conn, row) for row in rows]


def _check_record(conn, session, *, plan_id=None, lesson_id=None):
    student_ids = set(session["student_ids"])
    if plan_id is not None:
        plan = conn.execute("SELECT archived,status,subject_id FROM lesson_plans WHERE id=?", (plan_id,)).fetchone()
        plan_students = {r[0] for r in conn.execute("SELECT student_id FROM lesson_plan_students WHERE plan_id=?", (plan_id,))}
        if (not plan or plan["archived"] or plan["status"] == "draft" or plan_students != student_ids
                or (plan["subject_id"] or ENGLISH) != (session["subject_id"] or ENGLISH)):
            raise ValueError("请选择与本课学生一致、已确认的备课包。")
    if lesson_id is not None:
        lesson = conn.execute("SELECT archived,lesson_date,subject_id FROM lessons WHERE id=?", (lesson_id,)).fetchone()
        lesson_students = {r[0] for r in conn.execute("SELECT student_id FROM lesson_students WHERE lesson_id=?", (lesson_id,))}
        if (not lesson or lesson["archived"] or lesson["lesson_date"] != session["session_date"]
                or lesson_students != student_ids or (lesson["subject_id"] or ENGLISH) != (session["subject_id"] or ENGLISH)):
            raise ValueError("请选择日期和学生都与本课一致的课堂记录。")
        if conn.execute("SELECT 1 FROM sessions WHERE lesson_id=? AND id<>? AND archived=0",
                        (lesson_id, session["id"])).fetchone():
            raise ValueError("这份课堂记录已经关联到另一节课。")


def available_links(db_path, session, kind) -> dict[int, str]:
    if kind == "plan":
        sql = "SELECT id,target_date AS day FROM lesson_plans WHERE archived=0 AND status<>'draft' ORDER BY target_date DESC,id DESC"
        arg, field = (), "plan_id"
    elif kind == "lesson":
        sql = "SELECT id,lesson_date AS day FROM lessons WHERE archived=0 AND lesson_date=? ORDER BY id DESC"
        arg, field = (session["session_date"],), "lesson_id"
    else:
        raise ValueError("关联类型无效。")
    options = {}
    with connection(db_path) as conn:
        for row in conn.execute(sql, arg):
            try:
                _check_record(conn, session, **{field: row["id"]})
            except ValueError:
                continue
            options[row["id"]] = f"{row['day']} · #{row['id']}"
    return options


def advance_session(db_path, session_id, status, *, expected_revision, plan_id=None, lesson_id=None) -> int:
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return advance_session_in_transaction(conn, session_id, status, expected_revision=expected_revision,
                                              plan_id=plan_id, lesson_id=lesson_id)


def save_manual_preparation(db_path, session_id, subject_id, notes, *, expected_revision):
    notes = clean_text(notes, "备课记录", limit=6000, required=True)
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        session = read_session(conn, session_id)
        if (session["subject_id"] != subject_id or subject_id == ENGLISH or session["status"] != "planned"
                or session["archived"] or session["revision"] != expected_revision):
            raise RecordConflictError("课次已变化或不属于当前学科，请刷新后再保存。")
        conn.execute("INSERT INTO session_preps(session_id,blocks,revision,updated_at) VALUES (?,?,1,?)",
                     (session_id, dumps({"manual_notes": notes}, ensure_ascii=False), timestamp()))
        return advance_session_in_transaction(conn, session_id, "prepared", expected_revision=expected_revision)


def advance_session_in_transaction(conn, session_id, status, *, expected_revision, plan_id=None, lesson_id=None):
    row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    if not row or row["archived"] or row["revision"] != expected_revision:
        raise RecordConflictError("课次已变化，请刷新后重试。本次未保存。")
    session = _details(conn, row)
    current = STATUSES.index(session["status"])
    if current + 1 >= len(STATUSES) or STATUSES[current + 1] != status:
        raise ValueError("请按课次顺序操作，不能跳步或倒退。")
    if (plan_id is not None and status != "prepared") or (lesson_id is not None and status != "recorded"):
        raise ValueError("请在对应的课次步骤关联记录。")
    if status == "prepared" and plan_id is None:
        prep = conn.execute("SELECT blocks FROM session_preps WHERE session_id=?", (session_id,)).fetchone()
        blocks = loads(prep["blocks"]) if prep else {}
        if not (blocks.get("practice") or any(blocks.get("personal", {}).values()) or blocks.get("free")
                or (row["subject_id"] not in (None, ENGLISH) and blocks.get("manual_notes"))
                or blocks.get("notes", {}).get("word_quiz") or any(blocks.get("exports", {}).get("retests", {}).values())):
            raise ValueError("请先关联已确认的备课包，或生成含练习的课次备课。")
    if status in ("taught", "recorded"):
        valid_date(session["session_date"], "授课日期")
    if status == "recorded" and lesson_id is None:
        raise ValueError("请先关联课堂记录。")
    _check_record(conn, session, plan_id=plan_id, lesson_id=lesson_id)
    conn.execute("""UPDATE sessions SET status=?,plan_id=coalesce(?,plan_id),lesson_id=coalesce(?,lesson_id),
                    revision=revision+1,updated_at=? WHERE id=? AND revision=?""",
                 (status, plan_id, lesson_id, timestamp(), session_id, expected_revision))
    return expected_revision + 1


def _set_session_archived(db_path, session_id, archived, *, expected_revision) -> int:
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not row or row["revision"] != expected_revision or bool(row["archived"]) == archived:
            raise RecordConflictError("课次已变化，请刷新后重试。本次未保存。")
        if not archived and row["lesson_id"] and conn.execute(
            "SELECT 1 FROM sessions WHERE id<>? AND lesson_id=? AND archived=0",
            (session_id, row["lesson_id"]),
        ).fetchone():
            raise ValueError("该课堂记录已被另一有效课次关联，请先核对两节课。")
        updated = conn.execute("""UPDATE sessions SET archived=?,revision=revision+1,updated_at=?
                                  WHERE id=? AND revision=?""",
                               (int(archived), timestamp(), session_id, expected_revision)).rowcount
        if updated != 1:
            raise RecordConflictError("课次已变化，请刷新后重试。本次未保存。")
    return expected_revision + 1


def archive_session(db_path, session_id, *, expected_revision) -> int:
    return _set_session_archived(db_path, session_id, True, expected_revision=expected_revision)


def restore_session(db_path, session_id, *, expected_revision) -> int:
    return _set_session_archived(db_path, session_id, False, expected_revision=expected_revision)
