"""当堂观察及下一课复测。观察独立于整卷计分。"""
import json
from datetime import date
from pathlib import Path

from tutoros.database import connection
from tutoros.jobs import enqueue, register, worker_alive
from tutoros.learning import CLASSROOM_OBSERVATION, insert_evidence, learning_modules, modules_by_tag
from tutoros.questions import DRAW_TRUSTS, iter_questions, near_duplicate, read_question
from tutoros.exam_standard import bank_item_problems
from tutoros.sessions import read_session
from tutoros.subjects import ENGLISH
from tutoros.teaching import RecordConflictError

OPEN = ("planned", "prepared", "taught")
OUTCOMES = {"independent": "复测独立答对", "retest": "待复测"}


def snapshot_question(question):
    core = {key: question[key] for key in (
        "id", "revision", "qtype", "stem", "options", "answers", "explanation", "passage_id", "passage_body", "points"
    )}
    core.update({key: question[key] for key in ("subject_id", "payload", "passage_payload") if question.get(key) is not None})
    source = (question.get("verify_info") or {}).get("tt_source")
    if source:
        core["no"] = source["item_no"]
        core["verify_info"] = {"tt_source": {key: source[key] for key in ("instruction", "word_bank") if source.get(key)}}
    return json.dumps(core, ensure_ascii=False)


def _papers(conn, session_id, student_id):
    return conn.execute("""SELECT p.id,p.title FROM papers p WHERE p.session_id=?
        AND EXISTS (SELECT 1 FROM paper_questions q WHERE q.paper_id=p.id)
        AND NOT EXISTS (SELECT 1 FROM paper_question_students t WHERE t.paper_id=p.id AND t.student_id<>?)
        ORDER BY p.id DESC""", (session_id, student_id)).fetchall()


def _paper_questions(conn, paper_id, subject_id):
    rows = conn.execute("""SELECT p.* FROM paper_questions p JOIN questions q ON q.id=p.question_id
                           WHERE p.paper_id=? AND coalesce(q.subject_id,'english')=? ORDER BY p.no""",
                        (paper_id, subject_id)).fetchall()
    return {r["no"]: {"question": json.loads(r["snapshot"]) if r["snapshot"] else
                      read_question(conn, r["question_id"], subject_id=subject_id),
                      "snapshot": bool(r["snapshot"])} for r in rows}


def _observations(conn, session_id, student_id, subject_id):
    return [{**json.loads(r["result"]), "id": r["id"]} for r in conn.execute(
        """SELECT id,result FROM evidence WHERE ref_table=? AND ref_id=? AND student_id=?
           AND coalesce(subject_id,'english')=? ORDER BY id DESC""",
        (CLASSROOM_OBSERVATION, session_id, student_id, subject_id))]


def observation_facts(conn, session_id, student_id, *, include_source=False, db_path=None):
    session = conn.execute("SELECT subject_id FROM sessions WHERE id=?", (session_id,)).fetchone()
    if session is None:
        return []
    subject_id = session["subject_id"] or ENGLISH
    rows = _observations(conn, session_id, student_id, subject_id)
    if not rows:
        return []
    modules = learning_modules(db_path, subject_id)
    tags = {entry["id"]: entry["name"] for module in modules.values() for entry in (module, *module.get("points", ()))}
    return [{"point": tags.get(r["point"], r["point"]),
             "outcome": r["outcome"], "no": r["no"],
             **({"id": r["id"], "followup": r.get("followup"), "qtype": r.get("question", {}).get("qtype")}
                if include_source else {})} for r in reversed(rows)
            if r["outcome"] in OUTCOMES]


def observed_students(db_path, session):
    with connection(db_path) as conn:
        return [sid for sid in session["student_ids"] if observation_facts(conn, session["id"], sid, db_path=db_path)]


def pending_points(db_path, student_id, *, subject_id=ENGLISH):
    with connection(db_path) as conn:
        before = {"session_date": date.today().isoformat(), "id": 2**63 - 1, "subject_id": subject_id}
        return list(dict.fromkeys(row["point"] for row in _pending(conn, before, student_id)))


def _pending(conn, session, student_id):
    prior = conn.execute("""SELECT o.id,o.result FROM evidence o JOIN sessions s ON s.id=o.ref_id
        JOIN lessons l ON l.id=s.lesson_id AND l.archived=0
        WHERE o.ref_table=? AND o.student_id=? AND s.archived=0 AND s.status IN ('recorded','reported')
        AND coalesce(o.subject_id,'english')=? AND coalesce(s.subject_id,'english')=?
        AND coalesce(l.subject_id,'english')=? AND (?<>'english' OR l.subject='英语')
        AND (s.session_date<? OR (s.session_date=? AND s.id<?))
        ORDER BY s.session_date DESC,s.id DESC,(json_extract(o.result,'$.outcome')='retest') DESC,o.id DESC""",
        (CLASSROOM_OBSERVATION, student_id, *([session["subject_id"]] * 4),
         session["session_date"], session["session_date"], session["id"])).fetchall()
    sources, seen = [], set()
    for row in prior:
        item = {**json.loads(row["result"]), "id": row["id"]}
        key = (item["point"], item["question"]["qtype"])
        if item["outcome"] == "void" or key in seen:
            continue
        seen.add(key)
        if item["outcome"] == "retest":
            sources.append(item)
    return sources


def _new_question(db_path, conn, student_id, source, exclude=(), *, subject_id=ENGLISH):
    old = source["question"]
    used = {r[0] for r in conn.execute("SELECT question_id FROM attempts WHERE student_id=?", (student_id,))}
    used.update(r[0] for r in conn.execute("""SELECT q.question_id FROM paper_questions q JOIN papers p ON p.id=q.paper_id
        JOIN sessions s ON s.id=p.session_id JOIN session_students x ON x.session_id=s.id
        WHERE x.student_id=? AND s.archived=0 AND s.status IN ('recorded','reported')
        AND NOT EXISTS (SELECT 1 FROM paper_question_students ps WHERE ps.paper_id=q.paper_id AND ps.student_id<>?)""",
        (student_id, student_id)))
    used.update(r[0] for r in conn.execute("""SELECT json_extract(result,'$.question.id') FROM evidence
        WHERE student_id=? AND ref_table=? AND json_extract(result,'$.outcome')<>'void'""",
        (student_id, CLASSROOM_OBSERVATION)))
    used.update(exclude)
    incomplete = {r[0] for r in conn.execute("SELECT id FROM materials WHERE status='incomplete'")}
    point = source["point"]
    if subject_id == ENGLISH:
        scope = {"point_id": point} if "." in point else {"module_id": point}
    else:
        module = learning_modules(db_path, subject_id).get(point)
        scope = {"point_ids": [point, *(p["id"] for p in module.get("points", ()))]} if module else {"point_id": point}
    candidates = (q for q in iter_questions(db_path, **scope, trusts=DRAW_TRUSTS, qtype=old["qtype"], subject_id=subject_id)
                  if subject_id != ENGLISH or not bank_item_problems(q))
    for item in candidates:
        if (item["id"] not in used and item["id"] != old["id"] and item["passage_id"] is None
                and item["material_id"] not in incomplete and item["qtype"] in ("choice", "fill")
                and not near_duplicate(item["stem"], old["stem"])):
            return item
    return None


def followups_for(db_path, session, student_id, exclude=()):
    with connection(db_path) as conn:
        return _followups(db_path, conn, session, student_id, exclude)


def _followups(db_path, conn, session, student_id, exclude=()):
    subject_id = session["subject_id"]
    observations = {r["followup"]: r for r in _observations(conn, session["id"], student_id, subject_id)
                    if r["followup"] is not None}
    prep = conn.execute("SELECT blocks FROM session_preps WHERE session_id=?", (session["id"],)).fetchone()
    exports = json.loads(prep[0]).get("exports", {}) if prep else {}
    paper_id = exports.get("papers", {}).get(str(student_id))
    assigned = exports.get("retests", {}).get(str(student_id), {})
    result, used = [], set(exclude)
    for source in _pending(conn, session, student_id):
        existing = observations.get(source["id"])
        recorded = existing and existing["outcome"] == "independent"
        if recorded:
            item = existing["question"]
        elif (entry := assigned.get(str(source["id"]))) and paper_id is not None:
            item = _paper_questions(conn, paper_id, subject_id).get(entry["no"], {}).get("question")
        else:
            item = _new_question(db_path, conn, student_id, source, used, subject_id=subject_id)
        if item:
            used.add(item["id"])
        result.append({"source": source, "question": item, "record": existing})
    return result


def teaching_view(db_path, session, student_id, paper_id=None):
    with connection(db_path) as conn:
        papers = {r["id"]: r["title"] for r in _papers(conn, session["id"], student_id)}
        chosen = paper_id if paper_id in papers else next(iter(papers), None)
        subject_id = session["subject_id"]
        return {"papers": papers, "paper_id": chosen, "questions": _paper_questions(conn, chosen, subject_id),
                "observations": _observations(conn, session["id"], student_id, subject_id)}


def _editable(conn, session_id, student_id):
    session = read_session(conn, session_id)
    if (session["archived"] or session["lesson_archived"] or session["status"] not in OPEN
            or student_id not in session["student_ids"]
            or session["session_date"] > date.today().isoformat()):
        raise RecordConflictError("课次已结束或已变更，请刷新后核对。")
    return session


def selection_version(observations, paper_id):
    return tuple((r["id"], r["version"]) for r in observations if r["paper_id"] == paper_id)


def save_retest_selection(db_path, session_id, student_id, paper_id, numbers, *, expected_version):
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        session = _editable(conn, session_id, student_id)
        subject_id = session["subject_id"]
        if paper_id not in {r["id"] for r in _papers(conn, session_id, student_id)}:
            raise ValueError("试卷不属于本课的这位学生。")
        observations = _observations(conn, session_id, student_id, subject_id)
        if selection_version(observations, paper_id) != expected_version:
            raise RecordConflictError("已选题号在别处更改，请核对后再选。")
        old = {r["no"]: r for r in observations if r["paper_id"] == paper_id}
        questions = _paper_questions(conn, paper_id, subject_id)
        modules = learning_modules(db_path, subject_id)
        module_ids = modules_by_tag(modules)
        numbers = set(numbers)
        if not numbers <= questions.keys():
            raise ValueError("题号与所选试卷不一致。")
        for no in sorted(numbers | old.keys()):
            prior = old.get(no)
            outcome = "retest" if no in numbers else "void"
            if prior and prior["outcome"] == outcome:
                continue
            q = questions[no]["question"]
            point = prior["point"] if prior else next((tag for tag in q["points"] if tag in module_ids), None)
            _write(conn, session, student_id, prior, outcome, point, q, modules, module_ids, paper_id=paper_id, no=no)
        return selection_version(_observations(conn, session_id, student_id, subject_id), paper_id)


def record_retest(db_path, session_id, student_id, source_id, *, passed, question_id, expected_version):
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        session = _editable(conn, session_id, student_id)
        item = next((item for item in _followups(db_path, conn, session, student_id)
                     if item["source"]["id"] == source_id), None)
        if not item or not item["question"] or item["question"]["id"] != question_id:
            raise RecordConflictError("题目已变化，请重新打开后记录。")
        old = item["record"]
        if (old or {}).get("version", 0) != expected_version:
            raise RecordConflictError("这题的复测结果已在别处更改。")
        modules = learning_modules(db_path, session["subject_id"])
        _write(conn, session, student_id, old, "independent" if passed else "void",
               item["source"]["point"], item["question"], modules, modules_by_tag(modules), followup=source_id)


def _write(conn, session, student_id, old, outcome, point, question, modules, module_ids, *,
           paper_id=None, no=None, followup=None):
    result = {"paper_id": paper_id, "no": no, "outcome": outcome, "point": point,
              "question": json.loads(snapshot_question(question)), "followup": followup,
              "version": old["version"] + 1 if old else 1}
    if old:
        conn.execute("UPDATE evidence SET result=? WHERE id=?", (json.dumps(result, ensure_ascii=False), old["id"]))
    else:
        if (module_id := module_ids.get(point)) is None:
            raise ValueError("请先为该题关联本学科考点。")
        insert_evidence(conn, student_id, module_id, kind="teacher", result=result,
                        point_id=point if point != module_id else None, ref_table=CLASSROOM_OBSERVATION,
                        ref_id=session["id"], happened_on=session["session_date"],
                        subject_id=session["subject_id"], modules=modules)


def variant_build_state(db_path, source):
    """下次备课发现缺题时，沿现有双盲验证流程至多提交一次。"""
    from tutoros.llm import LLMError, load_settings

    q = source["question"]
    if q["qtype"] not in ("choice", "fill") or q["passage_id"] is not None:
        return "暂无同考点变题，请从题库补充。"
    key = f"class-retest:{source['id']}:{source['version']}"
    with connection(db_path) as conn:
        existing = conn.execute("SELECT status FROM jobs WHERE dedupe_key=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
    if existing:
        if existing["status"] in ("queued", "running"):
            return "后台正补变题，可继续备课。"
        return "暂无通过验证的变题。"
    try:
        settings = load_settings(Path(__file__).resolve().parents[1], db_path) if worker_alive(db_path) else None
    except LLMError:
        settings = None
    if not settings or settings.model == settings.review_model:
        return "暂无题库变题。配置双盲解模型并启动后台后可自动补题。"
    enqueue(db_path, "class_retest_variant", {"id": source["id"], "version": source["version"]}, dedupe_key=key, once=True)
    return "后台正补变题，可继续备课。"


@register("class_retest_variant")
def build_variant(db_path, params, progress):
    from tutoros.free_supply import supplement_questions
    from tutoros.library_jobs import _client

    with connection(db_path) as conn:
        row = conn.execute("""SELECT e.result,e.student_id FROM evidence e JOIN sessions s ON s.id=e.ref_id
            JOIN lessons l ON l.id=s.lesson_id AND l.archived=0
            WHERE e.id=? AND e.ref_table=? AND s.status IN ('recorded','reported') AND s.archived=0""",
            (params["id"], CLASSROOM_OBSERVATION)).fetchone()
        source = json.loads(row["result"]) if row else {}
        if source.get("version") != params["version"] or source.get("outcome") != "retest":
            return {"added": 0}
        if _new_question(db_path, conn, row["student_id"], source):
            return {"added": 0}
    old, point = source["question"], source["point"]
    if old["qtype"] not in ("choice", "fill") or old["passage_id"] is not None:
        raise ValueError("自动变题仅适用于独立客观题。")
    block = {"title": "同考点复测", "qtypes": [old["qtype"]], "points": [point], "count": 1, "levels": [], "terms": []}
    questions, reason = supplement_questions(db_path, _client(db_path), "用不同语境检测同一考点。", block, [], [point],
                                             [old], progress, {})
    if not questions:
        raise ValueError(reason or "没有通过校验的新题。")
    return {"added": len(questions)}
