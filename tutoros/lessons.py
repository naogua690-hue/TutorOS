"""一对一 / 一对多课堂记录，公共内容与个人观察分开保存。"""
import json
from uuid import uuid4

from tutoros.database import connection
from tutoros.students import timestamp
from tutoros.subjects import ensure_subject, require_membership, require_subject, subject_key
from tutoros.teaching import (RecordConflictError, clean_text, decode_record, json_text,
                              student_snapshot, valid_date, valid_subject)

LESSON_FIELDS = {"content": "本次教学内容与进度", "materials": "教材单元 / 页码",
                 "observation": "公共课堂观察", "common_homework": "共同作业",
                 "source": "资料来源 / 补录说明"}
PERSONAL_FIELDS = {"observation": "个人课堂表现", "highlights": "表现亮点", "weaknesses": "薄弱知识点",
                   "homework_detail": "上次作业检查说明", "assigned_homework": "本次个人作业",
                   "next_focus": "下次教学重点"}
ATTENDANCE = ("出席", "缺席", "待确认")
HOMEWORK_STATUS = ("未检查", "完成", "部分完成", "未完成", "未布置", "未记录")

# 历史课堂可以脱离课次保存。若其关联课次已作废且没有其他有效关联，只保留追溯。
ACTIVE_LESSON_SQL = """l.archived=0 AND (
    NOT EXISTS (SELECT 1 FROM sessions history WHERE history.lesson_id=l.id)
    OR EXISTS (SELECT 1 FROM sessions live WHERE live.lesson_id=l.id AND live.archived=0))"""


def validate_lesson(day, subject, minutes, body, participants, *, registered_subject=False):
    valid_date(day, "授课日期")
    if not registered_subject:
        valid_subject(subject)
    if type(minutes) is not int or not 1 <= minutes <= 720:
        raise ValueError("实际课时应为 1～720 分钟的整数。")
    if not isinstance(body, dict) or set(body) - (set(LESSON_FIELDS) | {"is_backfill", "quick_note"}):
        raise ValueError("课堂公共内容无效。")
    result = {key: clean_text(body.get(key, ""), label, required=key == "content") for key, label in LESSON_FIELDS.items()}
    if "quick_note" in body:
        result["quick_note"] = clean_text(body["quick_note"], "课堂速记", 60000)
    if type(body.get("is_backfill", False)) is not bool:
        raise ValueError("补录标记无效。")
    result["is_backfill"] = body.get("is_backfill", False)
    if result["is_backfill"] and not result["source"]:
        raise ValueError("补录旧课时请填写资料来源。")
    if not isinstance(participants, dict) or not participants:
        raise ValueError("请至少选择一位参与学生。")
    personal = {}
    for student_id, item in participants.items():
        if type(student_id) is not int or not isinstance(item, dict) or set(item) - (set(PERSONAL_FIELDS) | {"attendance", "homework_status", "snapshot", "quick_note"}):
            raise ValueError("学生个人记录无效。")
        values = {key: clean_text(item.get(key, ""), label) for key, label in PERSONAL_FIELDS.items()}
        if "quick_note" in item:
            values["quick_note"] = clean_text(item["quick_note"], "个人速记", 60000)
        values["attendance"] = item.get("attendance", "待确认")
        values["homework_status"] = item.get("homework_status", "未检查")
        if values["attendance"] not in ATTENDANCE or values["homework_status"] not in HOMEWORK_STATUS:
            raise ValueError("请选择有效的出席和作业状态。")
        if values["attendance"] != "出席" and any(values[key] for key in ("observation", "highlights", "weaknesses")):
            raise ValueError("缺席或待确认学生不能填写本次出席表现，请先核对出席状态。")
        snapshot = item.get("snapshot", {})
        if not isinstance(snapshot, dict) or set(snapshot) - {"school_stage", "grade", "textbook"}:
            raise ValueError("当时的档案背景无效。")
        values["snapshot"] = {key: clean_text(value, "当时的档案背景", 300) for key, value in snapshot.items()}
        personal[student_id] = values
    return result, personal


def save_lesson(db_path, day, subject, minutes, body, participants, *, lesson_id=None,
                expected_revision=None, request_token=None, subject_id=None):
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return save_lesson_in_transaction(conn, day, subject, minutes, body, participants, lesson_id=lesson_id,
                                          expected_revision=expected_revision, request_token=request_token, subject_id=subject_id)


def save_lesson_in_transaction(conn, day, subject, minutes, body, participants, *, lesson_id=None,
                               expected_revision=None, request_token=None, preserve_quick_note=False, subject_id=None):
    raw_note = body.get("quick_note") if preserve_quick_note else None
    explicit_subject = subject_id is not None
    if explicit_subject:
        if require_subject(conn, subject_id)["name"] != subject:
            raise ValueError("课堂学科与当前学科不一致。")
    body, participants = validate_lesson(day, subject, minutes, body, participants, registered_subject=explicit_subject)
    if explicit_subject:
        require_membership(conn, participants, subject_id)
    elif subject_key(subject) == "english":
        subject_id = ensure_subject(conn, subject)
    else:
        subject_id = conn.execute("SELECT id FROM subjects WHERE name=?", (subject,)).fetchone()
        subject_id = subject_id[0] if subject_id else None
    if raw_note is not None:
        body["quick_note"] = raw_note
    encoded = json_text(body)
    now = timestamp()
    prior_snapshots = {}
    if lesson_id is not None:
        old = conn.execute(f"SELECT l.* FROM lessons l WHERE l.id=? AND {ACTIVE_LESSON_SQL}",
                           (lesson_id,)).fetchone()
        if not old or old["revision"] != expected_revision:
            raise RecordConflictError("课堂记录已被修改或作废，请取消编辑、刷新后重试。")
        if explicit_subject and old["subject_id"] != subject_id:
            raise ValueError("课堂记录不属于当前学科。")
        if old["subject"] != subject and conn.execute("SELECT 1 FROM sessions WHERE lesson_id=?", (lesson_id,)).fetchone():
            raise ValueError("已关联课次的课堂记录不能更改学科。")
        prior_snapshots = {row["student_id"]: json.loads(row["snapshot"]) for row in conn.execute(
            "SELECT * FROM lesson_students WHERE lesson_id=?", (lesson_id,))}
        if set(prior_snapshots) != set(participants):
            raise ValueError("已保存课堂的参与学生不能变更。误选请作废该课后重新录入，以保留原记录。")
    snapshots = {}
    for sid, item in participants.items():
        snapshots[sid] = prior_snapshots.get(sid) or student_snapshot(conn, sid)
        snapshots[sid].update(item["snapshot"])
    if lesson_id is None:
        token = request_token or uuid4().hex
        old = conn.execute("SELECT * FROM lessons WHERE request_token=?", (token,)).fetchone()
        if old:
            rows = conn.execute("SELECT student_id, body, snapshot FROM lesson_students WHERE lesson_id=?", (old["id"],)).fetchall()
            expected = {sid: json_text({k: v for k, v in item.items() if k != "snapshot"}) for sid, item in participants.items()}
            snapshots_match = all(row["student_id"] in participants and all(
                json.loads(row["snapshot"]).get(key) == value
                for key, value in participants[row["student_id"]]["snapshot"].items()) for row in rows)
            if (old["lesson_date"], old["subject"], old["duration_minutes"], old["body"]) != (day, subject, minutes, encoded) or {row["student_id"]: row["body"] for row in rows} != expected or not snapshots_match:
                raise RecordConflictError("此提交已保存，请刷新查看后再新增。")
            return old["id"]
        cursor = conn.execute("""INSERT INTO lessons
            (lesson_date, subject, duration_minutes, body, request_token, created_at, updated_at, subject_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", (day, subject, minutes, encoded, token, now, now, subject_id))
        lesson_id = cursor.lastrowid
    else:
        conn.execute("""UPDATE lessons SET lesson_date=?, subject=?, duration_minutes=?, body=?,subject_id=?,
            revision=revision+1, updated_at=? WHERE id=?""", (day, subject, minutes, encoded, subject_id, now, lesson_id))
    for sid, item in participants.items():
        values = {key: value for key, value in item.items() if key != "snapshot"}
        conn.execute("""INSERT INTO lesson_students (lesson_id, student_id, body, snapshot) VALUES (?, ?, ?, ?)
            ON CONFLICT(lesson_id, student_id) DO UPDATE SET body=excluded.body, snapshot=excluded.snapshot""",
            (lesson_id, sid, json_text(values), json_text(snapshots[sid])))
    return lesson_id


def get_lesson(db_path, lesson_id):
    with connection(db_path) as conn:
        row = conn.execute(f"SELECT l.*,({ACTIVE_LESSON_SQL}) AS source_active FROM lessons l WHERE l.id=?",
                           (lesson_id,)).fetchone()
        if row is None:
            raise ValueError("该课堂记录不存在。")
        result = decode_record(row)
        result["participants"] = {item["student_id"]: decode_record(item) for item in conn.execute(
            "SELECT * FROM lesson_students WHERE lesson_id=? ORDER BY student_id", (lesson_id,))}
    return result


def list_lessons(db_path, student_id=None, subject="", start="", end="", include_archived=False, *, subject_id=None,
                 with_personal=False):
    clauses, params = [], []
    if student_id is not None:
        clauses.append("EXISTS(SELECT 1 FROM lesson_students p WHERE p.lesson_id=l.id AND p.student_id=?)")
        params.append(student_id)
    if subject:
        clauses.append("l.subject=?")
        params.append(subject)
    if subject_id is not None:
        clauses.append("(l.subject_id=? OR (l.subject_id IS NULL AND l.subject=(SELECT name FROM subjects WHERE id=?)))")
        params.extend((subject_id, subject_id))
    for value, operator in ((start, ">="), (end, "<=")):
        if value:
            valid_date(value, "查询日期")
            clauses.append(f"l.lesson_date{operator}?")
            params.append(value)
    if start and end and start > end:
        raise ValueError("查询开始日期不能晚于结束日期。")
    if not include_archived:
        clauses.append(ACTIVE_LESSON_SQL)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    if with_personal:
        if student_id is None:
            raise ValueError("需指定要读取个人课堂记录的学生。")
        projection = "l.*, (SELECT p.body FROM lesson_students p WHERE p.lesson_id=l.id AND p.student_id=?) AS personal_body"
        params.insert(0, student_id)
    else:
        projection = "l.*"
    with connection(db_path) as conn:
        rows = conn.execute("SELECT " + projection + " FROM lessons l" + where + " ORDER BY l.lesson_date DESC,l.id DESC",
                            params).fetchall()
    records = [decode_record(row) for row in rows]
    if with_personal:
        for record in records:
            record["personal_body"] = json.loads(record["personal_body"])
    return records


def previous_homework(db_path, student_id, subject, before_date, exclude_id=None):
    # 只参考同科、此前实际出席且未作废的课堂，不把未来课或其他学生作业混入。
    with connection(db_path) as conn:
        rows = conn.execute(f"""SELECT l.*, p.body AS personal FROM lessons l JOIN lesson_students p ON p.lesson_id=l.id
            WHERE p.student_id=? AND l.subject=? AND {ACTIVE_LESSON_SQL} AND l.lesson_date<=?
            AND (? IS NULL OR (l.id!=? AND (l.lesson_date<? OR l.id<?)))
            ORDER BY l.lesson_date DESC,l.id DESC""",
            (student_id, subject, before_date, exclude_id, exclude_id, before_date, exclude_id)).fetchall()
    for row in rows:
        personal, public = json.loads(row["personal"]), json.loads(row["body"])
        if personal["attendance"] == "出席":
            return {"id": row["id"], "date": row["lesson_date"], "personal": personal["assigned_homework"],
                    "common": public["common_homework"], "common_note": public.get("quick_note", ""),
                    "personal_note": personal.get("quick_note", "")}
    return None
