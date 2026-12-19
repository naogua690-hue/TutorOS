"""本机考后复盘。成绩、已核错题和考点有据才进入反馈。"""
from datetime import date
from decimal import Decimal
import json
import re

from tutoros.database import connection
from tutoros.knowledge import get_module, point_names
from tutoros.learning import insert_evidence, learning_modules, modules_by_tag
from tutoros.prep import replace_text
from tutoros.students import timestamp
from tutoros.teaching import RecordConflictError, clean_text, valid_date


EXAM_SCOPE_MARKER = "\x1f"


def exam_scope_prefix(subject_id):
    return f"{EXAM_SCOPE_MARKER}{subject_id}{EXAM_SCOPE_MARKER}"


def display_exam_title(title):
    return title.split(EXAM_SCOPE_MARKER, 2)[-1] if title.startswith(EXAM_SCOPE_MARKER) else title


def _papers(conn, student_id, subject_id="english"):
    return conn.execute("""SELECT p.id,p.title,s.session_date FROM papers p JOIN sessions s ON s.id=p.session_id
        JOIN session_students st ON st.session_id=s.id AND st.student_id=? WHERE s.archived=0
        AND coalesce(s.subject_id,'english')=?
        AND EXISTS (SELECT 1 FROM paper_questions q WHERE q.paper_id=p.id)
        AND NOT EXISTS (SELECT 1 FROM paper_question_students j WHERE j.paper_id=p.id AND j.student_id<>?)
        UNION ALL SELECT DISTINCT p.id,p.title,substr(p.created_at,1,10) AS session_date
        FROM papers p JOIN paper_question_students ps ON ps.paper_id=p.id JOIN paper_questions pq ON pq.paper_id=p.id
        JOIN questions q ON q.id=pq.question_id WHERE p.session_id IS NULL AND ps.student_id=? AND coalesce(q.subject_id,'english')=?
        ORDER BY 3 DESC,1 DESC LIMIT 30""", (student_id, subject_id, student_id,student_id,subject_id)).fetchall()


def review_papers(db_path, student_id, *, subject_id="english"):
    with connection(db_path) as conn:
        return {p["id"]: f"{p['session_date']} · {p['title']} · P{p['id']}"
                for p in _papers(conn, student_id, subject_id)}


def _score(value):
    value = clean_text(value, "成绩", 30)
    if not value:
        return None
    if re.fullmatch(r"\d{1,4}(?:\.\d{1,2})?", value):
        return value
    parts = re.fullmatch(r"(\d{1,4}(?:\.\d{1,2})?)\s*[/／]\s*(\d{1,4}(?:\.\d{1,2})?)", value)
    if not parts or not Decimal(0) <= Decimal(parts[1]) <= Decimal(parts[2]) or Decimal(parts[2]) == 0:
        raise ValueError("成绩可填 82 或 82/100，也可留空。得分不能超过满分。")
    return f"{parts[1]}/{parts[2]}"


def _numbers(value):
    value = clean_text(value, "错题号", 600)
    if not value:
        return []
    numbers = set()
    for token in re.split(r"[、,，\s；;]+", value):
        match = re.fullmatch(r"([1-9]\d{0,2})(?:[-–—－]([1-9]\d{0,2}))?", token)
        if not match:
            raise ValueError("错题号可填 2、5、15 或 8-10。")
        lo, hi = int(match[1]), int(match[2] or match[1])
        if hi < lo:
            raise ValueError("错题范围请从小到大填写。")
        numbers.update(range(lo, hi + 1))
    if len(numbers) > 200:
        raise ValueError("单次最多登记 200 道错题。")
    return sorted(numbers)


def _decoded(row):
    return {**dict(row), "title": display_exam_title(row["title"]), "facts": json.loads(row["facts"])}


def list_reviews(db_path, student_id, *, subject_id="english"):
    with connection(db_path) as conn:
        return [_decoded(row) for row in conn.execute("""SELECT * FROM exam_reviews WHERE student_id=?
            AND coalesce(subject_id,'english')=?
            ORDER BY exam_date DESC,id DESC LIMIT 50""", (student_id, subject_id))]


def _labels(points):
    labels = point_names()
    return [labels[p] if p in labels else get_module(p)["name"] for p in points]


def draft_feedback(title, day, facts, labels=None):
    lines = [f"{day} 的{title}已完成考后复盘。"]
    if facts["score"]:
        lines.append(f"本次成绩为 {facts['score']}。")
    if facts["wrong"]:
        lines.append("本次已核对的错题包括第 " + "、".join(map(str, facts["wrong"])) + " 题。")
    if facts["points"]:
        names = _labels(facts["points"]) if labels is None else [labels[p] for p in facts["points"]]
        lines.append("接下来重点复习" + "、".join(names) + "，再用同类新题检查是否能独立完成。")
    return "\n".join(lines)


def _history(conn, row, now):
    conn.execute("INSERT INTO exam_review_history(review_id,revision,snapshot,created_at) VALUES (?,?,?,?)",
                 (row["id"], row["revision"], json.dumps(dict(row), ensure_ascii=False), now))


def _existing(conn, student_id, review_id, revision, subject_id="english"):
    row = conn.execute("""SELECT * FROM exam_reviews WHERE id=? AND student_id=?
                       AND coalesce(subject_id,'english')=?""", (review_id, student_id, subject_id)).fetchone()
    if not row or row["revision"] != revision:
        raise RecordConflictError("复盘已在别处修改，请重新打开。")
    return row


def save_exam_review(db_path, student_id, title, exam_date, *, score="", wrong="", points=(), paper_id=None,
                     review_id=None, expected_revision=None, recognized=None, scan_id=None, subject_id="english"):
    title = clean_text(title, "考试名称", 80, required=True)
    valid_date(exam_date, "考试日期")
    score, wrong = _score(score), _numbers(wrong)
    points = list(dict.fromkeys(points))
    selected_points = points.copy()
    modules = learning_modules(db_path, subject_id)
    module_ids = modules_by_tag(modules)
    if subject_id == "english":
        valid = point_names()
    else:
        from tutoros.subject_adapters import point_labels
        valid = point_labels(db_path, subject_id)
        if recognized is not None or scan_id is not None:
            raise ValueError("当前学科可手工记录复盘。")
    if not set(points) <= valid.keys():
        raise ValueError("请选择已核对的考点。")
    using_recognized_edits = recognized is not None
    if using_recognized_edits:
        from tutoros.exam_scan import clean_scan_rows
        recognized = clean_scan_rows(recognized)
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if subject_id == "english":
            student = conn.execute("SELECT subjects FROM students WHERE id=?", (student_id,)).fetchone()
            if not student or "英语" not in student[0].split("、"):
                raise ValueError("请选择有英语学科的学生。")
        else:
            from tutoros.subjects import require_membership
            require_membership(conn, [student_id], subject_id)
        old = _existing(conn, student_id, review_id, expected_revision, subject_id) if review_id is not None else None
        original = json.loads(old["facts"]) if old else {}
        if recognized is None:
            recognized, scan_id = original.get("recognized", []), original.get("scan_id")
        elif scan_id != original.get("scan_id") or scan_id is None:
            scan = conn.execute("""SELECT 1 FROM jobs WHERE id=? AND status='done' AND kind='exam_scan'
                         AND json_extract(params,'$.student_id')=? AND json_extract(params,'$.review_id') IS ?""",
                                (scan_id, student_id, review_id)).fetchone()
            if not scan:
                raise ValueError("这次识别不属于这份复盘，请重新打开。")
        if using_recognized_edits:
            wrong = sorted(set(wrong) | {item["no"] for item in recognized if item["mark"] == "错题"})
        if len(wrong) > 200:
            raise ValueError("单次最多登记 200 道错题。")
        if not (score or wrong or points or recognized):
            raise ValueError("至少记录成绩、错题、考点或已核对的作答。")
        if paper_id is not None:
            paper = next((p for p in _papers(conn, student_id, subject_id) if p["id"] == paper_id), None)
            if not paper or paper["session_date"] > exam_date:
                raise ValueError("此卷不属于这位学生或日期晚于本次考试。")
            snapshots = {r["no"]: r["snapshot"] for r in conn.execute(
                "SELECT no,snapshot FROM paper_questions WHERE paper_id=?", (paper_id,))}
            if not set(wrong) <= snapshots.keys():
                raise ValueError("有错题号不在所选试卷里。")
            for no in wrong:
                if snapshots[no]:
                    points.extend(p for p in json.loads(snapshots[no])["points"] if p in valid and p not in points)
        facts = {"score": score, "wrong": wrong, "points": points, "selected_points": selected_points, "paper_id": paper_id}
        if scan_id is not None:
            facts.update(recognized=recognized, scan_id=scan_id)
        # The legacy uniqueness constraint has no subject column. Only qualify a stored title on collision.
        scoped_title = exam_scope_prefix(subject_id) + title
        duplicates = conn.execute("""SELECT * FROM exam_reviews WHERE student_id=? AND exam_date=?
                                     AND title IN (?,?)""", (student_id, exam_date, title, scoped_title)).fetchall()
        duplicate = next((row for row in duplicates if (row["subject_id"] or "english") == subject_id), None)
        if duplicate and duplicate["id"] != review_id:
            if old is None and (duplicate["subject_id"] or "english") == subject_id and json.loads(duplicate["facts"]) == facts:
                return duplicate["id"]
            raise ValueError("同一天已有同名考试，请打开该记录修改。")
        if old and (title, exam_date, facts) == (display_exam_title(old["title"]), old["exam_date"], json.loads(old["facts"])):
            return review_id
        stored_title = scoped_title if any(row["title"] == title and row["id"] != review_id for row in duplicates) else title
        now = timestamp()
        feedback = draft_feedback(title, exam_date, facts, valid)
        payload = json.dumps(facts, ensure_ascii=False)
        if old:
            _history(conn, old, now)
            conn.execute("""UPDATE exam_reviews SET title=?,exam_date=?,facts=?,feedback=?,confirmed=0,
                revision=revision+1,updated_at=? WHERE id=? AND revision=?""",
                (stored_title, exam_date, payload, feedback, now, review_id, expected_revision))
            conn.execute("""UPDATE evidence SET result=json_set(result,'$.superseded',1)
                WHERE ref_table='exam_reviews' AND ref_id=?""", (review_id,))
        else:
            review_id = conn.execute("""INSERT INTO exam_reviews(student_id,title,exam_date,facts,feedback,revision,created_at,updated_at,subject_id)
                VALUES (?,?,?,?,?,1,?,?,?)""", (student_id, stored_title, exam_date, payload, feedback, now, now, subject_id)).lastrowid
        for point in points:
            if (module_id := module_ids.get(point)) is not None:
                insert_evidence(conn, student_id, module_id, kind="exam", point_id=point if point != module_id else None,
                                ref_table="exam_reviews", ref_id=review_id, happened_on=exam_date,
                                result={"text": f"{title} · 已核对待巩固考点"}, subject_id=subject_id, modules=modules)
        return review_id


def save_feedback(db_path, student_id, review_id, text, *, expected_revision, subject_id="english"):
    text = clean_text(text, "反馈文字", 12000, required=True)
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = _existing(conn, student_id, review_id, expected_revision, subject_id)
        own = conn.execute("SELECT name FROM students WHERE id=?", (student_id,)).fetchone()[0]
        others = {r[0]: "其他学生" for r in conn.execute("SELECT name FROM students WHERE id<>? AND name<>?",
                                                                  (student_id, own))}
        text = replace_text(text, others)
        if old["confirmed"] and text == old["feedback"]:
            return
        now = timestamp()
        _history(conn, old, now)
        conn.execute("""UPDATE exam_reviews SET feedback=?,confirmed=1,revision=revision+1,updated_at=?
                        WHERE id=? AND revision=?""", (text, now, review_id, expected_revision))


def recent_exam_modules(db_path, student_id, *, since, until, subject_id="english"):
    with connection(db_path) as conn:
        row = conn.execute("""SELECT title,facts FROM exam_reviews WHERE student_id=? AND exam_date BETWEEN ? AND ?
                              AND coalesce(subject_id,'english')=? AND json_array_length(facts,'$.points')>0
                              ORDER BY exam_date DESC,id DESC LIMIT 1""", (student_id, since, until, subject_id)).fetchone()
    if not row:
        return []
    module_ids = modules_by_tag(learning_modules(db_path, subject_id))
    return [(mid, display_exam_title(row["title"])) for mid in
            dict.fromkeys(module_ids[p] for p in json.loads(row["facts"])["points"] if p in module_ids)]
