"""汇总可核对的阶段学习证据，保存可编辑的报告快照。"""
from datetime import date
from io import BytesIO
import json

from tutoros.database import connection
from tutoros.docx_export import setup_document
from tutoros.exam_review import display_exam_title
from tutoros.knowledge import point_names
from tutoros.prep import replace_text
from tutoros.reports import _facts, lesson_snapshot_sources_active
from tutoros.students import timestamp
from tutoros.subject_adapters import point_labels
from tutoros.subjects import ENGLISH, require_membership
from tutoros.teaching import RecordConflictError, clean_text, valid_date


HEADINGS = ("阶段记录", "观察到的变化", "待巩固", "下一阶段")


def _decoded(row):
    return {**dict(row), "facts": json.loads(row["facts"])}


def _period(db_path, conn, student_id, start, end, subject_id=ENGLISH):
    saved = _facts(conn, student_id, "stage", start, end, None, allow_empty=True, subject_id=subject_id,
                   db_path=db_path)
    active = []
    for record in saved["records"]:
        active.append({key: record[key] for key in ("session_id", "lesson_id", "date", "duration_minutes", "modules",
                                                   "content", "attempts", "correct", "classroom", "next_focus")})
    for row in conn.execute("""SELECT l.id,l.lesson_date,l.duration_minutes,l.body AS public,ls.body AS personal
        FROM lessons l JOIN lesson_students ls ON ls.lesson_id=l.id
        WHERE ls.student_id=? AND (l.subject_id=? OR (l.subject_id IS NULL AND l.subject='英语' AND ?='english'))
        AND l.archived=0 AND l.lesson_date BETWEEN ? AND ?
        AND NOT EXISTS(SELECT 1 FROM sessions s WHERE s.lesson_id=l.id)""", (student_id, subject_id, subject_id, start, end)):
        personal = json.loads(row["personal"])
        if personal.get("attendance") == "出席":
            active.append({"session_id": None, "lesson_id": row["id"], "date": row["lesson_date"],
                           "duration_minutes": row["duration_minutes"], "modules": [],
                           "content": json.loads(row["public"]).get("content", ""), "attempts": 0, "correct": 0,
                           "classroom": [], "next_focus": personal.get("next_focus", "")})
    active.sort(key=lambda row: (row["date"], row["session_id"] or 0, row["lesson_id"]))
    names = {row[0]: "其他学生" for row in conn.execute("""SELECT name FROM students WHERE id<>?
            AND name<>(SELECT name FROM students WHERE id=?)""", (student_id, student_id))}
    active = replace_text(active, names)
    exams = []
    tags = point_names() if subject_id == ENGLISH else point_labels(db_path, subject_id)
    for row in conn.execute("""SELECT id,title,exam_date,facts FROM exam_reviews
                             WHERE student_id=? AND exam_date BETWEEN ? AND ?
                             AND coalesce(subject_id,'english')=? ORDER BY exam_date,id""", (student_id, start, end, subject_id)):
        facts = json.loads(row["facts"])
        exams.append({"id": row["id"], "title": replace_text(display_exam_title(row["title"]), names), "date": row["exam_date"],
                      "score": facts["score"], "points": [tags[p] for p in facts["points"] if p in tags]})
    if not active and not exams:
        raise ValueError("这段时间还没有已保存的出席课堂或考试复盘。")
    milestones, unresolved = [], {}
    for record in active:
        for item in record["classroom"]:
            point = item["point"]
            key = (point, item["qtype"])
            at = {"date": record["date"], "session_id": record["session_id"], "no": item["no"], "id": item["id"]}
            if item["outcome"] == "retest":
                unresolved[key] = at
            elif item["outcome"] == "independent":
                prior = unresolved.get(key)
                matched = prior and prior["session_id"] != at["session_id"] and prior["id"] == item["followup"]
                milestones.append({"point": point, "previous": unresolved.pop(key) if matched else None, **at})
    return {"start": start, "end": end, "lessons": active, "exams": exams, "milestones": milestones,
            "pending": [dict(point=point, **event) for (point, _), event in unresolved.items()], "next": saved["next"]}


def draft_stage(facts):
    lessons = facts["lessons"]
    lines = [HEADINGS[0]]
    if lessons:
        durations = [r["duration_minutes"] for r in lessons]
        total = f"，共 {sum(durations)} 分钟" if all(minutes is not None for minutes in durations) else ""
        lines.append(f"上了 {len(lessons)} 次课{total}。")
    if topics := list(dict.fromkeys(m for lesson in lessons for m in lesson["modules"])):
        lines.append("课上学了" + "、".join(topics[:10]) + "。")
    elif contents := list(dict.fromkeys(r["content"].splitlines()[0][:70] for r in lessons if r["content"].strip())):
        lines.append("课上做了" + "、".join(contents[:3]) + "。")
    if n := sum(r["attempts"] for r in lessons):
        lines.append(f"记录了 {n} 道课堂练习，答对 {sum(r['correct'] for r in lessons)} 道。")
    for exam in facts["exams"]:
        score = f"，成绩 {exam['score']}" if exam["score"] else ""
        lines.append(f"{exam['date']} {exam['title']}{score}。")
    if facts["milestones"]:
        lines.extend(("", HEADINGS[1]))
        for event in facts["milestones"][-5:]:
            prior = event["previous"]
            if prior:
                lines.append(f"{event['point']}。{prior['date']} 留待复测，{event['date']} 有一次独立答对。")
            else:
                lines.append(f"{event['date']} 有一次独立答对：{event['point']}。")
    pending = list(dict.fromkeys(item["point"] for item in facts["pending"]))
    exam_points = list(dict.fromkeys(point for item in facts["exams"] for point in item["points"]))
    if pending or exam_points:
        lines.extend(("", HEADINGS[2]))
    if pending:
        lines.append("课上要再测：" + "、".join(pending[:5]) + "。")
    if exam_points:
        lines.extend(("考试后要再练", *exam_points[:5]))
    next_lines = []
    if next_lesson := facts["next"]:
        scope = "、".join(next_lesson["modules"])
        next_lines.append(f"下次课安排在 {next_lesson['date']}" + (f"，计划学{scope}。" if scope else "。"))
    if pending or exam_points:
        next_lines.append("换几道新题，让孩子独立做一遍。")
    else:
        focus = next((r["next_focus"] for r in reversed(lessons) if r["next_focus"]), "")
        if focus:
            next_lines.append(focus)
    if next_lines:
        lines.extend(("", HEADINGS[3], *next_lines))
    return "\n".join(lines)


def generate_stage_report(db_path, student_id, start, end, *, subject_id=None):
    valid_date(start, "开始日期")
    valid_date(end, "结束日期")
    if not 0 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 365:
        raise ValueError("请选择一年以内且起止顺序正确的阶段。")
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if subject_id is not None:
            require_membership(conn, [student_id], subject_id)
        scope = subject_id or ENGLISH
        old = conn.execute("""SELECT * FROM stage_reports WHERE student_id=? AND period_start=? AND period_end=?
                              AND coalesce(subject_id,'english')=?""", (student_id, start, end, scope)).fetchone()
        if old:
            return _decoded(old)
        facts = _period(db_path, conn, student_id, start, end, scope)
        now = timestamp()
        rid = conn.execute("""INSERT INTO stage_reports(student_id,period_start,period_end,facts,draft,revision,created_at,updated_at,subject_id)
                           VALUES (?,?,?,?,?,1,?,?,?)""", (student_id, start, end, json.dumps(facts, ensure_ascii=False),
                                                        draft_stage(facts), now, now, subject_id)).lastrowid
        return _decoded(conn.execute("SELECT * FROM stage_reports WHERE id=?", (rid,)).fetchone())


def list_stage_reports(db_path, student_id, *, subject_id=ENGLISH):
    with connection(db_path) as conn:
        return [_decoded(row) for row in conn.execute("""SELECT * FROM stage_reports WHERE student_id=?
            AND coalesce(subject_id,'english')=? ORDER BY id DESC LIMIT 30""", (student_id, subject_id))]


def get_stage_report(db_path, student_id, start, end, *, subject_id=ENGLISH):
    with connection(db_path) as conn:
        row = conn.execute("""SELECT * FROM stage_reports WHERE student_id=? AND period_start=? AND period_end=?
                              AND coalesce(subject_id,'english')=?""", (student_id, start, end, subject_id)).fetchone()
        return ({**_decoded(row), "source_active": bool(lesson_snapshot_sources_active(conn, row["facts"], "$.lessons"))}
                if row else None)


def stage_report_text(text):
    for prefix in ("考试已核考点：", "考试复盘中已登记的待巩固考点：", "考试后要再练："):
        text = "\n".join("考试后要再练\n" + line.removeprefix(prefix).lstrip() if line.startswith(prefix) else line
                         for line in text.split("\n"))
    return text


def save_stage_report(db_path, student_id, report_id, text, *, expected_revision, confirm=False, subject_id=ENGLISH):
    text = clean_text(text, "阶段报告文字", 12000, required=True)
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""SELECT * FROM stage_reports WHERE id=? AND student_id=?
                              AND coalesce(subject_id,'english')=?""", (report_id, student_id, subject_id)).fetchone()
        if not row or row["revision"] != expected_revision:
            raise RecordConflictError("报告已修改，请重新打开。")
        if not lesson_snapshot_sources_active(conn, row["facts"], "$.lessons"):
            raise ValueError("阶段报告所用课次或课堂记录已作废或变更，恢复原记录后可继续。")
        if row["confirmed"] and not confirm:
            raise ValueError("已确认的报告请使用确认保存。")
        other_names = {r[0]: "其他学生" for r in conn.execute("""SELECT name FROM students WHERE id<>?
                      AND name<>(SELECT name FROM students WHERE id=?)""", (student_id, student_id))}
        text = replace_text(text, other_names)
        if (text, int(confirm)) == (row["draft"], row["confirmed"]):
            return
        now = timestamp()
        conn.execute("INSERT INTO stage_report_history(report_id,revision,snapshot,created_at) VALUES (?,?,?,?)",
                     (report_id, row["revision"], json.dumps(dict(row), ensure_ascii=False), now))
        conn.execute("""UPDATE stage_reports SET draft=?,confirmed=?,revision=revision+1,updated_at=?
                        WHERE id=? AND revision=?""", (text, int(confirm), now, report_id, expected_revision))


def stage_report_word(report, name):
    if not report["confirmed"]:
        raise ValueError("请先确认阶段报告。")
    doc = setup_document([], "", 0)
    doc.sections[0].header.paragraphs[0].text = ""
    for run in doc.sections[0].footer.paragraphs[0].runs:
        run.text = ""
    doc.core_properties.author = ""
    doc.core_properties.title = "阶段学习报告"
    doc.add_paragraph("阶段学习报告", "Title")
    doc.add_paragraph(f"{name}　{report['period_start']} 至 {report['period_end']}")
    for line in stage_report_text(report["draft"]).splitlines():
        if line.strip():
            doc.add_paragraph(line, "Heading 1" if line in HEADINGS else "Normal")
    output = BytesIO()
    doc.save(output)
    return output.getvalue()
