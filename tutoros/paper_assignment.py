"""Explicit classroom issue. A download alone never records student history."""
from itertools import groupby
import json

from tutoros.database import connection
from tutoros.free_slot_swap import version_digest
from tutoros.paper_draft import printable
from tutoros.questions import save_questions_in_transaction
from tutoros.students import timestamp
from tutoros.subjects import require_membership


def _link_question(conn, q, subject, job, no):
    ident = q.get("id") or q.get("question_id")
    if ident and conn.execute("SELECT 1 FROM questions WHERE id=? AND coalesce(subject_id,'english')=?",
                              (ident, subject)).fetchone():
        return ident
    # An issued AI question gets an unverified reference; keep the whole printed surface in the snapshot.
    from tutoros.spec_exam import _solution_payload
    payload = None
    if q["qtype"] == "solution":
        payload = _solution_payload({}, q["answers"], q.get("points_value"))
    item = {k:q[k] for k in ("stem","options","answers","qtype")}
    item.update(points=[], payload=payload, no=no)
    result = save_questions_in_transaction(conn, [item], subject_id=subject, source_kind="ai_original",
              allow_unclassified=True, fingerprint_scope=f"issue:{job}:{no}",
              verify_info={"origin":"paper_candidate","paper_scope":f"issued:{job}"})
    return result["ids"][0]


def issue(db, row, subject, student, version):
    from tutoros.free_prep import free_prep_version
    if version_digest(row["result"]) != version:
        raise ValueError("卷面已经更新，请打开最新稿件。")
    job = row["id"]
    material, questions = printable(json.loads(row["result"])["material"], db)
    if material.get("question_errors") or not questions:
        raise ValueError("请先修改或移除标红题目，保证登记题号与学生手中的卷面一致。草稿仍可下载。")
    with connection(db) as conn:
        conn.execute("BEGIN IMMEDIATE")
        require_membership(conn, [student], subject)
        current = free_prep_version(conn, job, subject_id=subject)
        if not current or current["replacement_id"] or current["result"] != row["result"]:
            raise ValueError("卷面已经更新，请打开最新稿件。")
        prior = conn.execute("""SELECT pq.paper_id,ps.student_id FROM paper_questions pq
            JOIN paper_question_students ps ON ps.paper_id=pq.paper_id AND ps.no=pq.no
            WHERE pq.no=1 AND json_extract(pq.snapshot,'$.issued_job')=?""", (job,)).fetchall()
        if existing := next((r for r in prior if r["student_id"] == student), None):
            return existing["paper_id"]
        refs = dict(conn.execute("SELECT no,question_id FROM paper_questions WHERE paper_id=?",
                                (prior[0]["paper_id"],))) if prior else {}
        pid = conn.execute("INSERT INTO papers(title,created_at) VALUES (?,?)",
                           (material["title"], timestamp())).lastrowid
        for no, q in enumerate(questions, 1):
            qid = refs.get(no) or _link_question(conn, q, subject, job, no)
            snapshot = dict(q, id=qid, issued_job=job, no=no, points=q.get("points") or [], subject_id=subject)
            conn.execute("INSERT INTO paper_questions(paper_id,no,question_id,snapshot) VALUES (?,?,?,?)",
                         (pid,no,qid,json.dumps(snapshot,ensure_ascii=False)))
            conn.execute("INSERT INTO paper_question_students(paper_id,no,student_id) VALUES (?,?,?)",
                         (pid,no,student))
            conn.execute("INSERT OR IGNORE INTO student_question_history VALUES (?,?,date('now','localtime'))",
                         (student,qid))
        return pid


def variant_spec(db, review, subject, student):
    """Build a small targeted paper from the actual wrong items. Never guess missing catalog tags."""
    facts = review["facts"]
    from tutoros.exam_review import _papers
    with connection(db) as conn:
        require_membership(conn, [student], subject)
        pid = facts.get("paper_id")
        if not pid or pid not in {p["id"] for p in _papers(conn, student, subject)}:
            raise ValueError("请先选择该生已经登记的试卷。")
        snapshots = {r[0]:json.loads(r[1]) for r in conn.execute(
            "SELECT no,snapshot FROM paper_questions WHERE paper_id=? AND snapshot IS NOT NULL", (pid,))}
    missed = [snapshots[n] for n in facts.get("wrong", []) if n in snapshots]
    if not missed:
        raise ValueError("请勾选错题后再生成变式。")
    from tutoros.spec_exam import _SECTION_QTYPE
    kinds = {v:k for k,v in _SECTION_QTYPE.items()}
    kinds.update(fill="fill", solution="short_answer", task="task_reading")
    sections = []
    for qtype, rows in groupby(missed, key=lambda q:q["qtype"]):
        group = list(rows)
        samples = []
        for q in group:
            sample = {"题面": q["stem"], "选项": q.get("options") or []}
            if q.get("passage_body"):
                sample["材料"] = q["passage_body"][:900]
            if (parts := (q.get("payload") or {}).get("subparts")):
                sample["小问"] = [p["text"] for p in parts]
            samples.append(sample)
        sections.append(dict(section_type=kinds[qtype], count=len(group), score_each=group[0].get("points_value") or 2,
                             samples=samples))
    return dict(subject_id=subject, exam_title=review["title"][:70]+" · 错题变式",
                brief="按每道原题的考点和解题方法逐题生成变式，换情境与数据，避免照抄。", students=[student],
                source_mode="new", paper_mode="custom", sections=sections)
