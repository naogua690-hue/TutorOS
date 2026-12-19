"""家长反馈。先固定事实，再生成可核对的本机草稿。"""
from contextlib import nullcontext
from datetime import date
import json
import re

from tutoros.ai_task import run_json_task
from tutoros.classroom import OUTCOMES, observation_facts
from tutoros.database import connection
from tutoros.jobs import register
from tutoros.learning import learning_modules
from tutoros.lessons import ACTIVE_LESSON_SQL
from tutoros.library_jobs import _client
from tutoros.prep import replace_text
from tutoros.students import timestamp
from tutoros.teaching import RecordConflictError, clean_text, valid_date
from tutoros.teaching_methods import skill_prompt, stage_context
from tutoros.subjects import ENGLISH, require_membership


def _scope(student_id, kind, start, end, session_id):
    if kind == "lesson" and type(session_id) is int:
        return f"{student_id}:lesson:{session_id}"
    if kind == "weekly" and session_id is None:
        valid_date(start, "开始日期")
        valid_date(end, "结束日期")
        if not 0 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 6:
            raise ValueError("周反馈请选择不超过七天的日期范围。")
        return f"{student_id}:weekly:{start}:{end}"
    raise ValueError("请选择课后或周反馈的范围。")


def available_feedback_sessions(db_path, student_id, *, subject_id=None):
    with connection(db_path) as conn:
        return [dict(row) for row in conn.execute("""
            SELECT s.id,s.session_date FROM sessions s
            JOIN session_students x ON x.session_id=s.id
            JOIN lessons l ON l.id=s.lesson_id
            JOIN lesson_students ls ON ls.lesson_id=l.id AND ls.student_id=x.student_id
            WHERE x.student_id=? AND s.archived=0 AND l.archived=0
              AND (? IS NULL OR coalesce(s.subject_id,'english')=?)
              AND s.status IN ('taught','recorded','reported')
              AND json_extract(ls.body,'$.attendance')='出席'
            ORDER BY s.session_date DESC,s.id DESC""", (student_id, subject_id, subject_id))]


def _facts(conn, student_id, kind, start, end, session_id, *, allow_empty=False, subject_id=None, db_path=None):
    if not conn.execute("SELECT 1 FROM students WHERE id=?", (student_id,)).fetchone():
        raise ValueError("学生档案不存在。")
    if kind == "lesson":
        row = conn.execute("""SELECT s.session_date,s.subject_id FROM sessions s JOIN session_students x ON x.session_id=s.id
                              WHERE s.id=? AND x.student_id=? AND s.archived=0
                              AND (? IS NULL OR coalesce(s.subject_id,'english')=?)""",
                           (session_id, student_id, subject_id, subject_id)).fetchone()
        if not row:
            raise ValueError("请选择这位学生的有效课次。")
        start = end = row["session_date"]
        subject_id = row["subject_id"] or ENGLISH
    elif subject_id is None:
        subject_id = ENGLISH
    rows = conn.execute("""SELECT s.id,s.session_date,s.lesson_id,s.note,ls.body,l.body AS lesson_body,l.duration_minutes,
        (SELECT COUNT(*) FROM session_students peers WHERE peers.session_id=s.id) AS people FROM sessions s
        JOIN session_students x ON x.session_id=s.id JOIN lessons l ON l.id=s.lesson_id
        JOIN lesson_students ls ON ls.lesson_id=l.id AND ls.student_id=x.student_id
        WHERE x.student_id=? AND s.archived=0 AND l.archived=0 AND s.status IN ('taught','recorded','reported')
          AND s.session_date BETWEEN ? AND ? AND (? IS NULL OR s.id=?) AND coalesce(s.subject_id,'english')=?
        ORDER BY s.session_date,s.id""", (student_id, start, end, session_id, session_id, subject_id)).fetchall()
    records = []
    module_catalog = learning_modules(db_path, subject_id)
    for row in rows:
        personal = json.loads(row["body"])
        public = json.loads(row["lesson_body"])
        if personal["attendance"] != "出席":
            continue
        modules = [module_catalog.get(item[0], {}).get("name", item[0]) for item in conn.execute(
            """SELECT DISTINCT module_id FROM session_modules WHERE session_id=? AND phase='actual'
               ORDER BY module_id""", (row["id"],))]
        attempts, correct = conn.execute("""SELECT count(*),coalesce(sum(correct),0) FROM attempts
                                            WHERE session_id=? AND student_id=? AND coalesce(subject_id,'english')=?""",
                                         (row["id"], student_id, subject_id)).fetchone()
        content = public.get("content", "")
        if kind == "lesson" and not allow_empty and (
            (row["people"] > 1 and content == public.get("quick_note")) or content == "本课已有讲题观察。"
        ):
            content = ""
        records.append({"session_id": row["id"], "lesson_id": row["lesson_id"], "date": row["session_date"],
                        "modules": modules, "attempts": attempts, "correct": correct,
                        **({"duration_minutes": None if row["note"] == "课时未记" else row["duration_minutes"]}
                           if allow_empty else {}),
                        **({"content": content} if allow_empty or kind == "lesson" else {}),
                        "classroom": observation_facts(conn, row["id"], student_id, include_source=allow_empty, db_path=db_path),
                        "homework_status": personal.get("homework_status", "未记录"),
                        "observation": personal.get("observation", ""),
                        "quick_note": personal.get("quick_note") or (
                            public.get("quick_note", "") if row["people"] == 1 else ""),
                        "highlights": personal.get("highlights", ""),
                        "weaknesses": personal.get("weaknesses", ""),
                        "assigned_homework": personal.get("assigned_homework", ""),
                        "common_homework": public.get("common_homework", ""),
                        "next_focus": personal.get("next_focus", "")})
    own = conn.execute("SELECT name FROM students WHERE id=?", (student_id,)).fetchone()[0]
    others = {r[0]: "其他学生" for r in conn.execute(
        "SELECT name FROM students WHERE id<>? AND name<>?", (student_id, own))}
    for record in records:
        for field in ("quick_note", "observation", "highlights", "weaknesses", "assigned_homework", "common_homework", "next_focus"):
            record[field] = replace_text(record[field], others)
        if "content" in record:
            record["content"] = replace_text(record["content"], others)
    if not records and not allow_empty:
        raise ValueError("该范围内没有已保存且出席的课次，先完成课后记录。")
    planned = conn.execute("""SELECT s.id,s.session_date FROM sessions s JOIN session_students x ON x.session_id=s.id
        WHERE x.student_id=? AND s.archived=0 AND s.status IN ('planned','prepared') AND s.session_date>?
        AND coalesce(s.subject_id,'english')=?
        ORDER BY s.session_date,s.id LIMIT 1""", (student_id, end, subject_id)).fetchone()
    next_lesson = None
    if planned:
        modules = [module_catalog.get(item[0], {}).get("name", item[0]) for item in conn.execute(
            "SELECT DISTINCT module_id FROM session_modules WHERE session_id=? AND phase='planned' ORDER BY module_id",
            (planned["id"],))]
        next_lesson = {"session_id": planned["id"], "date": planned["session_date"], "modules": modules}
    return {"start": start, "end": end, "records": records, "next": next_lesson}


def draft_from_facts(facts):
    lines = []
    for record in facts["records"]:
        modules = "、".join(record["modules"])
        lines.append(f"{record['date']} 上课" + (f"，学习了{modules}。" if modules else "。"))
        if record.get("content") and record["content"] != modules:
            lines.append(record["content"])
        if record["attempts"]:
            lines.append(f"记录了 {record['attempts']} 道课堂练习，答对 {record['correct']} 道。")
        if record["homework_status"] not in ("未记录", "未检查"):
            lines.append(f"上次作业：{record['homework_status']}。")
        for item in record.get("classroom", []):
            lines.append(f"讲题观察：{item['point']}，{OUTCOMES[item['outcome']]}。")
        for field, label in (("observation", "课堂表现"), ("highlights", "表现亮点"),
                             ("weaknesses", "待巩固内容"), ("common_homework", "课后练习"),
                             ("assigned_homework", "个人练习"), ("next_focus", "后续重点")):
            if record.get(field):
                lines.append(f"{label}：{record[field]}")
    plan = facts["next"]
    if plan:
        topics = "、".join(plan["modules"])
        lines.append(f"下次课安排在 {plan['date']}" + (f"，计划学{topics}。" if topics else "。"))
    return "\n".join(lines)


PARENT_TONES = ("自然直接", "温和鼓励")


def parent_draft_from_facts(facts, tone=PARENT_TONES[0]):
    record = facts["records"][0]
    warm = tone == PARENT_TONES[1]

    def phrase(*fields):
        return "；".join(dict.fromkeys(record[field].strip(" 。；\n") for field in fields if record.get(field)))

    taught = phrase("content") or "、".join(record["modules"])
    if taught:
        taught = re.sub(r"^(?:(?:本节课|这节课|今天|课堂上|老师|我|本课)[，、 ]*)+", "", taught)
        taught = ("这节课" if warm else "本节课") + (
            taught if taught.startswith(("讲", "练习", "学习", "复习", "梳理", "安排", "完成", "做了"))
            else "学习了" + taught)
    followup = phrase("next_focus") or "、".join((facts.get("next") or {}).get("modules", []))
    needs_practice = phrase("weaknesses") or "、".join(dict.fromkeys(
        item["point"] for item in record.get("classroom", []) if item["outcome"] == "retest"))
    parts = (
        phrase("observation"), phrase("highlights"), taught,
        (("接下来可以多练练" if warm else "还需巩固") + needs_practice) if needs_practice else "",
        (("课后可以先完成" if warm else "课后作业是") + homework)
        if (homework := phrase("common_homework", "assigned_homework")) else "",
        (("下节课我们会继续关注" if warm else "下节课计划") + followup) if followup else "",
    )
    return "。".join(part for part in parts if part) + "。" if any(parts) else "本节课已完成。"


def lesson_snapshot_sources_active(conn, facts_json, path="$.records"):
    # 核对已存草稿原先引用的课次及记录。周反馈也不能保留期间已作废的旧事实。
    return conn.execute(f"""SELECT NOT EXISTS (
        SELECT 1 FROM json_each(?,?) fact
        LEFT JOIN sessions s ON s.id=json_extract(fact.value,'$.session_id')
        LEFT JOIN lessons l ON l.id=json_extract(fact.value,'$.lesson_id')
        WHERE l.id IS NULL OR l.archived=1 OR
            (json_extract(fact.value,'$.session_id') IS NOT NULL
             AND (s.id IS NULL OR s.archived=1 OR s.lesson_id IS NOT l.id)) OR
            (json_extract(fact.value,'$.session_id') IS NULL AND NOT ({ACTIVE_LESSON_SQL}))
    )""", (facts_json, path)).fetchone()[0]


def _require_active_source(conn, row):
    if not lesson_snapshot_sources_active(conn, row["facts"]):
        raise ValueError("反馈所用课次或课堂记录已作废或变更，恢复原记录后可继续。")


def _decoded(row):
    return {**dict(row), "facts": json.loads(row["facts"])}


def generate_report(db_path, student_id, kind, *, start=None, end=None, session_id=None, conn=None,
                    initial_draft=None, subject_id=None):
    scope = _scope(student_id, kind, start, end, session_id)
    with (connection(db_path) if conn is None else nullcontext(conn)) as db:
        if conn is None:
            db.execute("BEGIN IMMEDIATE")
        conn = db
        if kind == "lesson":
            session = conn.execute("SELECT subject_id FROM sessions WHERE id=?", (session_id,)).fetchone()
            actual = (session["subject_id"] or ENGLISH) if session else ENGLISH
            if subject_id is not None and actual != subject_id:
                raise ValueError("该课次不属于当前学科。")
            subject_id = actual
        elif subject_id is not None:
            require_membership(conn, [student_id], subject_id)
            if subject_id != ENGLISH:
                scope = f"{subject_id}:{scope}"
        old = conn.execute("SELECT * FROM reports WHERE scope_key=?", (scope,)).fetchone()
        if old:
            _require_active_source(conn, old)
            return {**_decoded(old), "source_active": True}
        facts = _facts(conn, student_id, kind, start, end, session_id, subject_id=subject_id, db_path=db_path)
        now = timestamp()
        rid = conn.execute("""INSERT INTO reports(student_id,kind,period_start,period_end,session_id,scope_key,
                   facts,draft,status,revision,created_at,updated_at,subject_id) VALUES (?,?,?,?,?,?,?,?,'draft',1,?,?,?)""",
                           (student_id, kind, facts["start"], facts["end"], session_id, scope,
                            json.dumps(facts, ensure_ascii=False),
                            initial_draft if initial_draft is not None else (
                                parent_draft_from_facts(facts) if kind == "lesson" else draft_from_facts(facts)),
                            now, now, subject_id if conn.execute("SELECT 1 FROM subjects WHERE id=?", (subject_id,)).fetchone()
                            else None)).lastrowid
        return {**_decoded(conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()), "source_active": True}


def list_reports(db_path, student_id, *, subject_id=None):
    with connection(db_path) as conn:
        return [{**_decoded(row), "source_active": bool(lesson_snapshot_sources_active(conn, row["facts"]))}
                for row in conn.execute("""SELECT * FROM reports WHERE student_id=?
                    AND (? IS NULL OR coalesce(subject_id,'english')=?) ORDER BY id DESC LIMIT 30""",
                                        (student_id, subject_id, subject_id))]


def list_voice_samples(db_path, *, subject_id=ENGLISH):
    with connection(db_path) as conn:
        return [dict(row) for row in conn.execute("""SELECT * FROM voice_samples WHERE owner_id=1
                                                   AND coalesce(subject_id,'english')=? ORDER BY id DESC""", (subject_id,))]


def add_voice_sample(db_path, text, contains_real_names=False, *, kind="lesson", extra_names="", subject_id=None):
    text = clean_text(text, "反馈范本", 1500, required=True)
    if kind not in ("lesson", "stage"):
        raise ValueError("请选择范本类型。")
    with connection(db_path) as conn:
        if subject_id is not None:
            from tutoros.subjects import require_subject
            require_subject(conn, subject_id)
        if not contains_real_names:
            names = {row[0] for row in conn.execute("SELECT name FROM students")}
            names.update(name.strip() for name in re.split(r"[、，,；;\n]+", extra_names) if name.strip())
            text = replace_text(text, {name: "{学生}" for name in names})
        return conn.execute("INSERT INTO voice_samples(text,contains_real_names,created_at,kind,subject_id) VALUES (?,?,?,?,?)",
                            (text, int(contains_real_names), timestamp(), kind, subject_id)).lastrowid


def delete_voice_sample(db_path, sample_id, *, subject_id=ENGLISH):
    with connection(db_path) as conn:
        conn.execute("DELETE FROM voice_samples WHERE id=? AND owner_id=1 AND coalesce(subject_id,'english')=?", (sample_id, subject_id))


def save_report(db_path, student_id, report_id, text, *, expected_revision, confirm=False, subject_id=None):
    text = clean_text(text, "反馈文字", 12000, required=True)
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM reports WHERE id=? AND student_id=?", (report_id, student_id)).fetchone()
        if (not row or row["revision"] != expected_revision
                or subject_id is not None and (row["subject_id"] or ENGLISH) != subject_id):
            raise RecordConflictError("反馈已在别处修改，请刷新。")
        _require_active_source(conn, row)
        own = conn.execute("SELECT name FROM students WHERE id=?", (student_id,)).fetchone()[0]
        others = {entry[0]: "其他学生" for entry in conn.execute(
            "SELECT name FROM students WHERE id<>? AND name<>?", (student_id, own))}
        text = replace_text(text, others)
        status = "confirmed" if confirm else "draft"
        if row["status"] == "confirmed" and not confirm:
            raise ValueError("已确认的反馈请使用「确认并保存」，以保留原有状态。")
        conn.execute("""UPDATE reports SET draft=?,final=?,status=?,revision=revision+1,updated_at=? WHERE id=?""",
                     (text, text if confirm else "", status, timestamp(), report_id))
        if confirm and row["session_id"] is not None:
            conn.execute("""UPDATE sessions SET status='reported',revision=revision+1,updated_at=?
                            WHERE id=? AND status='recorded' AND archived=0 AND NOT EXISTS (
                                SELECT 1 FROM session_students x WHERE x.session_id=sessions.id AND NOT EXISTS (
                                    SELECT 1 FROM reports r WHERE r.session_id=sessions.id AND r.student_id=x.student_id
                                      AND r.status='confirmed'))""", (timestamp(), row["session_id"]))


def _validate_tone(data):
    if not isinstance(data, dict) or data.get("greeting") not in ("家长您好", "您好", ""):
        raise ValueError("反馈开头格式无效。")
    if data.get("closing") not in ("谢谢您的配合", "感谢您的关注", ""):
        raise ValueError("反馈结尾格式无效。")
    return {"greeting": data["greeting"], "closing": data["closing"]}


@register("report_polish")
def polish_report(db_path, params, progress):
    """AI 只选择话术，事实段保持程序生成，便于逐句核对。"""
    with connection(db_path) as conn:
        row = conn.execute("SELECT * FROM reports WHERE id=? AND status='draft' AND revision=?",
                           (params["id"], params["revision"])).fetchone()
        sample = conn.execute("""SELECT text FROM voice_samples WHERE id=? AND contains_real_names=0
                                AND coalesce(subject_id,'english')=?""",
                              (params.get("sample_id"), (row["subject_id"] or ENGLISH) if row else ENGLISH)).fetchone()
        names = {r[0]: "学生" for r in conn.execute("SELECT name FROM students")}
        if row:
            _require_active_source(conn, row)
    if not row:
        raise RecordConflictError("草稿已修改或定稿，请打开最新版本。")
    facts = _decoded(row)["facts"]
    progress("正在整理反馈措辞…")
    tone = run_json_task(
        _client(db_path), purpose="report_polish", max_repairs=0, max_tokens=120, validate=_validate_tone,
        messages=[{"role": "system", "content": "只返回 JSON。为中文家长反馈选简短礼貌的首尾。"
                   "greeting 只选家长您好、您好、空字符串。closing 只选谢谢您的配合、感谢您的关注、空字符串。"
                   + skill_prompt(stage_context(db_path, "session"))},
                  {"role": "user", "content": "按以下范本选择礼貌开头与结尾，范本只参考语气："
                   + replace_text(sample["text"], names) if sample else "请选合适的礼貌开头与结尾。"}],
    ).data
    text = "\n".join(filter(None, (tone["greeting"] + "：" if tone["greeting"] else "",
                                   draft_from_facts(facts), tone["closing"] + "。" if tone["closing"] else "")))
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _require_active_source(conn, row)
        cursor = conn.execute("""UPDATE reports SET draft=?,revision=revision+1,updated_at=?
            WHERE id=? AND revision=? AND status='draft'""", (text, timestamp(), params["id"], params["revision"]))
        if not cursor.rowcount:
            raise RecordConflictError("草稿已修改，本次整理没有覆盖老师的文字。")
    return {"summary": "反馈措辞已整理，请刷新反馈查看。"}
