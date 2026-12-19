"""课后原文、整理草稿与一次性确认保存。"""
from collections import Counter
import json
from pathlib import Path

from tutoros.ai_task import run_json_task
from tutoros.database import connection
from tutoros.jobs import register
from tutoros.knowledge import list_modules, point_names
from tutoros.learning import insert_evidence, learning_modules, modules_by_tag
from tutoros.lessons import save_lesson_in_transaction
from tutoros.llm import DeepSeekClient, load_settings
from tutoros.prep import display_aliases, replace_text
from tutoros.prompts import lesson_note
from tutoros.sessions import ROLES, read_session, validate_modules
from tutoros.students import timestamp
from tutoros.subjects import ENGLISH
from tutoros.teaching import RecordConflictError, clean_text, valid_date
from tutoros.teaching_methods import skill_prompt, stage_context

ROOT = Path(__file__).resolve().parents[1]
ACTIVE = ("planned", "prepared", "taught")
HOMEWORK_OPTIONS = ("", "完成", "部分完成", "未完成", "未检查")
MAX_NOTE = 60000


def aliases_for(session):
    return dict(zip(("Student_A", "Student_B"), session["student_ids"]))


def blank_note(aliases):
    return {"modules": [], "students": {alias: {"performance": "", "weak_points": [], "homework_status": ""}
                                        for alias in aliases}, "homework": "", "next_focus": "", "unclear": []}


def validate_note(data, aliases):
    if not isinstance(data, dict) or set(data) - {"modules", "students", "homework", "next_focus", "unclear"}:
        raise ValueError("整理结果应包含模块、学生记录、作业、下次重点和待确认项。")
    modules = data.get("modules")
    if not isinstance(modules, list) or any(
        not isinstance(item, dict) or set(item) != {"id", "role"} or
        not isinstance(item["id"], str) or not isinstance(item["role"], str) for item in modules
    ):
        raise ValueError("模块应使用有效编号和用途。")
    if len({item["id"] for item in modules}) != len(modules):
        raise ValueError("每个实际模块只能出现一次。")
    allowed_modules = {module["id"] for module in list_modules()}
    if any(item["id"] not in allowed_modules or item["role"] not in ROLES for item in modules):
        raise ValueError("实际模块编号或用途无效。请从给定模块和用途中选择。")
    students = data.get("students")
    if not isinstance(students, dict) or set(students) != set(aliases):
        raise ValueError("学生记录必须与本课的学生代号一致。")
    points = point_names()
    clean = blank_note(aliases)
    clean["modules"] = modules
    for alias, entry in students.items():
        if not isinstance(entry, dict) or set(entry) - {"performance", "weak_points", "homework_status"}:
            raise ValueError("个人记录只能包含表现、薄弱细分点和作业检查状态。")
        weak = entry.get("weak_points", [])
        if not isinstance(weak, list) or any(not isinstance(point, str) or point not in points for point in weak):
            raise ValueError("薄弱细分点编号无效。请从细分点表中选择。")
        homework_status = entry.get("homework_status", "")
        if homework_status not in HOMEWORK_OPTIONS:
            raise ValueError("作业检查状态无效。没有依据时请留空。")
        clean["students"][alias] = {"performance": clean_text(entry.get("performance", ""), "个人表现"),
                                    "weak_points": list(dict.fromkeys(weak)), "homework_status": homework_status}
    for field, label in (("homework", "共同作业"), ("next_focus", "下次重点")):
        clean[field] = clean_text(data.get(field, ""), label)
    unclear = data.get("unclear", [])
    if not isinstance(unclear, list) or len(unclear) > 20:
        raise ValueError("待确认项应为不超过 20 条的列表。")
    clean["unclear"] = [clean_text(item, "待确认项", limit=1000) for item in unclear]
    return clean


def _read_capture(row):
    if row is None:
        return None
    capture = dict(row)
    capture["context"] = json.loads(capture["context"])
    capture["parsed"] = json.loads(capture["parsed"]) if capture["parsed"] else None
    return capture


def _pending(conn, session_id):
    return conn.execute("""SELECT * FROM captures WHERE kind='lesson_note' AND status='pending'
                           AND json_extract(context,'$.session_id')=? ORDER BY id DESC LIMIT 1""",
                        (session_id,)).fetchone()


def pending_capture(db_path, session_id):
    with connection(db_path) as conn:
        return _read_capture(_pending(conn, session_id))


def store_capture(db_path, session_id, raw_text, *, expected_revision, preserve_pending=False):
    clean_text(raw_text, "课后速记", limit=MAX_NOTE, required=True)
    if len(raw_text) > MAX_NOTE:
        raise ValueError(f"课后速记最多允许 {MAX_NOTE} 个字符。")
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        session = read_session(conn, session_id)
        if (session["archived"] or session["lesson_archived"]
                or session["status"] not in ACTIVE or session["revision"] != expected_revision):
            raise RecordConflictError("课次已变化，请刷新后重新选择。本次未保存。")
        valid_date(session["session_date"], "授课日期")
        old = _pending(conn, session_id)
        if old and preserve_pending:
            raise RecordConflictError("已有课后速记草稿，请打开草稿继续。")
        if old and old["raw_text"] == raw_text and _read_capture(old)["context"]["revision"] == expected_revision:
            return old["id"]
        if old:
            conn.execute("UPDATE captures SET status='discarded' WHERE id=?", (old["id"],))
        context = json.dumps({"session_id": session_id, "revision": expected_revision})
        return conn.execute("INSERT INTO captures(kind,raw_text,context,created_at) VALUES ('lesson_note',?,?,?)",
                            (raw_text, context, timestamp())).lastrowid


def capture_job_state(db_path, capture_id):
    with connection(db_path) as conn:
        row = conn.execute("SELECT status,error FROM jobs WHERE dedupe_key=? ORDER BY id DESC LIMIT 1",
                           (f"lesson-note:{capture_id}",)).fetchone()
        return dict(row) if row else None


def _redactions(conn, aliases):
    names = {row["id"]: row["name"] for row in conn.execute("SELECT id,name FROM students")}
    counts = Counter(names.values())
    redact = {name: "其他学生" for name in names.values()}
    for alias, sid in aliases.items():
        name = names[sid]
        redact[name] = alias if counts[name] == 1 else "同名学生（无法区分）"
    return redact, {alias: names[sid] for alias, sid in aliases.items()}


def parse_capture(db_path, capture_id, client, progress):
    with connection(db_path) as conn:
        capture = _read_capture(conn.execute("SELECT * FROM captures WHERE id=? AND kind='lesson_note'",
                                            (capture_id,)).fetchone())
        if not capture or capture["status"] != "pending":
            return {"summary": "这份速记已经处理。"}
        if capture["parsed"] is not None:
            return {"summary": "速记已经整理，请核对。"}
        session = read_session(conn, capture["context"]["session_id"])
        if session["archived"] or session["lesson_archived"] or session["revision"] != capture["context"]["revision"]:
            raise RecordConflictError("课次已变化，请回到课后速记重新选择。")
        aliases = aliases_for(session)
        redact, _ = _redactions(conn, aliases)
    modules = {module["id"]: module["name"] for module in list_modules()}
    planned = [m for m in session["modules"] if m["phase"] == "planned"]
    related = {m["module_id"] for m in planned}
    points = point_names()
    preferred_points = {key: name for key, name in points.items() if key.split(".")[0] in related}
    other_points = {key: name for key, name in points.items() if key not in preferred_points}

    class RedactedClient:
        def chat(self, messages, **options):
            safe = [{**message, "content": replace_text(message["content"], redact)}
                    if message["role"] == "assistant" else message for message in messages]
            return client.chat(safe, **options)

    messages = lesson_note.messages(replace_text(capture["raw_text"], redact), list(aliases), modules, planned,
                                    {**preferred_points, **other_points})
    messages[0]["content"] += skill_prompt(stage_context(db_path, "session"))
    result = run_json_task(
        RedactedClient(), purpose="lesson_note_parse",
        messages=messages,
        validate=lambda data: validate_note(data, aliases),
        on_progress=lambda attempt, _: progress("正在整理课后速记…" if attempt == 1 else f"正在修正整理结果（第 {attempt - 1} 次）…"),
    )
    with connection(db_path) as conn:
        written = conn.execute("UPDATE captures SET parsed=? WHERE id=? AND status='pending'",
                               (json.dumps(result.data, ensure_ascii=False), capture_id)).rowcount
    return {"summary": "速记已整理，请核对后保存。" if written else "这份速记已经处理。"}


@register("lesson_note_parse")
def lesson_note_job(db_path, params, progress):
    settings = load_settings(ROOT, db_path)
    if settings is None:
        raise ValueError("还没有配置 DeepSeek。原文已保存，可以手动整理。")
    client = DeepSeekClient(settings, usage_log=Path(db_path).parent / "llm_usage.jsonl")
    return parse_capture(db_path, params["capture_id"], client, progress)


def _papers(conn, session):
    student_ids = session["student_ids"]
    marks = ",".join("?" for _ in student_ids)
    return conn.execute(
        f"""SELECT p.*, s.session_date, (SELECT student_id FROM paper_question_students x
                  WHERE x.paper_id=p.id ORDER BY no LIMIT 1) AS paper_student_id
            FROM papers p JOIN sessions s ON s.id=p.session_id
            WHERE s.archived=0 AND coalesce(s.subject_id,'english')=? AND (p.session_id=? OR (
                s.session_date<=? AND (SELECT count(*) FROM session_students x WHERE x.session_id=s.id
                AND x.student_id IN ({marks}))=?))
            ORDER BY (p.session_id=?) DESC,p.id DESC LIMIT 20""",
        (session["subject_id"], session["id"], session["session_date"], *student_ids, len(student_ids), session["id"]),
    ).fetchall()


def available_papers(db_path, session):
    with connection(db_path) as conn:
        return [dict(row) for row in _papers(conn, session)]


def _scored_questions(conn, paper_id, subject_id=ENGLISH):
    return {row["no"]: row["question_id"] for row in conn.execute(
        """SELECT p.no,p.question_id FROM paper_questions p JOIN questions q ON q.id=p.question_id
           WHERE p.paper_id=? AND coalesce(q.subject_id,'english')=?
           AND (CASE WHEN ?='english' THEN q.qtype NOT IN ('task','writing') ELSE q.qtype IN ('choice','fill') END)
           ORDER BY p.no""", (paper_id, subject_id, subject_id),
    )}


def paper_numbers(db_path, paper_id, *, subject_id=ENGLISH):
    with connection(db_path) as conn:
        return list(_scored_questions(conn, paper_id, subject_id))


def _store_attempts(db_path, conn, session, aliases, paper_ids, wrong, now):
    if set(wrong) != set(paper_ids) or not set(paper_ids) <= set(aliases):
        raise ValueError("请为对应学生选择试卷。")
    if not paper_ids:
        return
    papers = {paper["id"]: paper for paper in _papers(conn, session)}
    subject_id = session["subject_id"]
    modules = learning_modules(db_path, subject_id)
    module_ids = modules_by_tag(modules)
    for alias, paper_id in paper_ids.items():
        sid = aliases[alias]
        paper = papers.get(paper_id)
        if not paper or paper["paper_student_id"] not in (None, sid):
            raise ValueError("这份卷子不适用于该学生，请重新选择。")
        numbers = _scored_questions(conn, paper_id, subject_id)
        if not set(wrong[alias]) <= numbers.keys():
            raise ValueError("题号与所选卷子不一致。")
        snapshots = {}
        if subject_id != ENGLISH:
            snapshots = {r["no"]: json.loads(r["snapshot"]).get("points") for r in conn.execute(
                "SELECT no,snapshot FROM paper_questions WHERE paper_id=? AND snapshot IS NOT NULL", (paper_id,))}
        for number, qid in numbers.items():
            correct = number not in wrong[alias]
            attempt = conn.execute(
                """INSERT INTO attempts(student_id,question_id,paper_id,no,correct,session_id,happened_on,created_at,subject_id)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (sid, qid, paper_id, number, int(correct), session["id"], session["session_date"], now,
                 None if subject_id == ENGLISH else subject_id),
            ).lastrowid
            points = snapshots.get(number)
            if points is None:
                points = [row[0] for row in conn.execute("SELECT point_id FROM question_points WHERE question_id=?", (qid,))]
            for point in points:
                if (module_id := module_ids.get(point)) is not None:
                    insert_evidence(conn, sid, module_id, kind="attempt", ref_table="attempts", ref_id=attempt,
                                    point_id=point if point != module_id else None, happened_on=session["session_date"],
                                    result={"correct": correct, "paper_id": paper_id, "no": number},
                                    subject_id=subject_id, modules=modules)


def confirm_capture(db_path, capture_id, data, *, paper_id=None, paper_ids=None, wrong=None) -> int:
    token = f"lesson-note:{capture_id}"
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        capture = _read_capture(conn.execute("SELECT * FROM captures WHERE id=? AND kind='lesson_note'",
                                            (capture_id,)).fetchone())
        if capture and capture["status"] == "confirmed":
            return read_session(conn, capture["context"]["session_id"])["lesson_id"]
        if not capture or capture["status"] != "pending":
            raise ValueError("这份速记已被替换，请刷新后选择最新草稿。")
        session = read_session(conn, capture["context"]["session_id"])
        quick_lesson = conn.execute("""SELECT * FROM lessons WHERE id=? AND archived=0
                                       AND request_token LIKE 'parent-feedback:%'""",
                                    (session["lesson_id"],)).fetchone()
        if (session["archived"] or session["status"] not in ACTIVE
                or (session["lesson_id"] is not None and quick_lesson is None)
                or session["revision"] != capture["context"]["revision"]):
            raise RecordConflictError("课次已变化或已有课堂记录。本次未覆盖，原文仍保存在草稿。")
        aliases = aliases_for(session)
        clean = validate_note(data, aliases)
        actual = validate_modules((module["id"], module["role"]) for module in clean["modules"])
        _, alias_names = _redactions(conn, aliases)
        names = display_aliases(alias_names)
        module_names = {module["id"]: module["name"] for module in list_modules()}
        point_labels = point_names()
        raw = capture["raw_text"]
        body = {"content": "、".join(module_names[module] for module, _ in actual) or raw.strip()[:6000],
                "quick_note": raw, "common_homework": replace_text(clean["homework"], names)}
        participants = {}
        for alias, sid in aliases.items():
            item = clean["students"][alias]
            participants[sid] = {"attendance": "出席", "observation": replace_text(item["performance"], names),
                                 "homework_status": item["homework_status"] or "未记录",
                                 "weaknesses": "、".join(point_labels[p] for p in item["weak_points"]),
                                 "next_focus": replace_text(clean["next_focus"], names)}
        day, now = session["session_date"], timestamp()
        if quick_lesson:
            body["source"] = json.loads(quick_lesson["body"]).get("source", "")
            for previous in conn.execute("SELECT student_id,body FROM lesson_students WHERE lesson_id=?",
                                         (quick_lesson["id"],)):
                person = participants[previous["student_id"]]
                earlier = json.loads(previous["body"])
                for key in ("quick_note", "weaknesses", "assigned_homework"):
                    if earlier.get(key):
                        person[key] = "\n".join(dict.fromkeys(filter(None, (earlier[key], person.get(key)))))
        lesson = save_lesson_in_transaction(conn, day, "英语", session["duration_minutes"], body, participants,
                                            request_token=token, preserve_quick_note=True,
                                            lesson_id=quick_lesson["id"] if quick_lesson else None,
                                            expected_revision=quick_lesson["revision"] if quick_lesson else None)
        conn.executemany("INSERT INTO session_modules(session_id,module_id,role,phase) VALUES (?,?,?,'actual')",
                         [(session["id"], module, role) for module, role in actual])
        for alias, sid in aliases.items():
            for module, role in actual:
                if role in ("teach", "review"):
                    insert_evidence(conn, sid, module, kind="lesson", ref_table="lessons", ref_id=lesson,
                                    result={"role": role}, happened_on=day)
            for point in clean["students"][alias]["weak_points"]:
                insert_evidence(conn, sid, point.split(".")[0], point_id=point, kind="teacher",
                                ref_table="lessons", ref_id=lesson, result={"text": "老师确认本课薄弱点"}, happened_on=day)
        selected_papers = {alias: paper_id for alias in aliases} if paper_id is not None else (paper_ids or {})
        _store_attempts(db_path, conn, session, aliases, selected_papers, wrong or {}, now)
        # 速记确认本身提供已上课及课堂记录的证据，允许从尚未关联备课包的课次直接完成。
        conn.execute("UPDATE sessions SET status='recorded',lesson_id=?,revision=revision+1,updated_at=? WHERE id=?",
                     (lesson, now, session["id"]))
        conn.execute("UPDATE captures SET status='confirmed',parsed=?,confirmed_at=? WHERE id=?",
                     (json.dumps(clean, ensure_ascii=False), now, capture_id))
    return lesson
