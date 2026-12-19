"""以课次为入口的板块备课和带卷号 Word。"""
from io import BytesIO
from itertools import groupby
import json
import re

from docx.shared import Pt

from tutoros.classroom import _followups, followups_for, snapshot_question
from tutoros.database import connection
from tutoros.docx_export import heading, paper_text, setup_document
from tutoros.knowledge import get_card, get_module
from tutoros.module_export import (DEFAULT_MODULE_QUESTIONS, _answer_pages, _card_pages, _question_pages,
                                   fit_question_groups, select_questions)
from tutoros.questions import DRAW_TRUSTS, OPEN_TYPES, ambiguity_review, read_question
from tutoros.exam_standard import bank_item_problems
from tutoros.sessions import advance_session_in_transaction, course_anchor, read_session
from tutoros.students import timestamp
from tutoros.teaching import RecordConflictError, clean_text

CONTEXT_TYPES = {"Q01": ("cloze",), "Q02": ("fill",), "Q03": ("fill",),
                 "Q04": ("task", "choice"), "Q05": ("writing",), "R01": ("reading",)}


def get_prep(db_path, session_id):
    with connection(db_path) as conn:
        row = conn.execute("SELECT * FROM session_preps WHERE session_id=?", (session_id,)).fetchone()
        return {**dict(row), "blocks": json.loads(row["blocks"])} if row else None


def has_preparation(prep):
    return bool(prep and ("guides" in prep["blocks"] or "free" in prep["blocks"]))


def _history(db_path, student_ids):
    attempted, weak = set(), {student_id: set() for student_id in student_ids}
    with connection(db_path) as conn:
        for sid in student_ids:
            attempted.update(row[0] for row in conn.execute(
                "SELECT DISTINCT question_id FROM attempts WHERE student_id=? AND question_id IS NOT NULL", (sid,)))
            weak[sid].update(row[0] for row in conn.execute("""SELECT DISTINCT e.point_id
                FROM evidence e JOIN (SELECT id FROM attempts WHERE student_id=?
                    ORDER BY happened_on DESC,id DESC LIMIT 10) a ON e.ref_id=a.id
                WHERE e.student_id=? AND e.ref_table='attempts' AND e.kind='attempt'
                    AND json_extract(e.result,'$.correct')=0 AND e.point_id IS NOT NULL""", (sid, sid)))
    return attempted, weak


def _ref(question):
    ref = {"id": question.get("id"), "revision": question.get("revision")}
    proof = question.get("verify_info") or {}
    if proof.get("origin") == "paper_candidate":
        ref["paper_scope"] = proof["paper_scope"]
    for key in ("option_order", "cloze_revision", "cloze_variant_job_id", "teacher_explanation", "reading_options", "corrected_key", "resolved_return", "manual_edit"):
        if key in question:
            ref[key] = question[key]
    return ref


def ordered_choice(question, order):
    options = question["options"]
    if sorted(order) != list(range(len(options))) or len(question["answers"]) != 1:
        raise ValueError("选项编号与原题不符。")
    letters = "ABCDEFGH"[:len(options)]
    mapping = {letters[old]: letters[new] for new, old in enumerate(order)}
    answer, = question["answers"]
    explanation = re.sub(r"(?<![a-zA-Z])([A-H])(?![a-zA-Z])(?=\s*(?:[\u4e00-\u9fff，。、；：）]|$))",
                         lambda m: mapping.get(m[1], m[1]), question["explanation"])
    return {**question, "option_order": order, "options": [options[i] for i in order],
            "answers": [mapping[answer]], "explanation": explanation}


def paper_question_view(question, ref):
    """Read the checked, draft-local changes after restoring the original option order."""
    provenance = question.get("verify_info") or {}
    if provenance.get("origin") == "paper_candidate" and provenance.get("shared_with"):
        question = {**question, "passage_id": provenance["shared_with"]}
    if "option_order" in ref and question.get("option_order") != ref["option_order"]:
        question = ordered_choice(question, ref["option_order"])
    patch = ref.get("cloze_revision")
    if patch:
        question = {**question, "draft_local_revision": True,
                    "cloze_revision": patch,
                    **{key: patch[key] for key in ("options", "explanation", "passage_body") if key in patch}}
    if "cloze_variant_job_id" in ref:
        question = {**question, "cloze_variant_job_id": ref["cloze_variant_job_id"]}
    if "reading_options" in ref:
        question = {**question, "options": list(ref["reading_options"]), "reading_options": ref["reading_options"],
                    "draft_local_revision": True}
    if key := ref.get("corrected_key"):
        question = {**question, "answers": [key], "corrected_key": key, "draft_local_revision": True}
    if explanation := ref.get("teacher_explanation"):
        question = {**question, "explanation": explanation, "teacher_explanation": explanation,
                    "draft_local_revision": True}
    if question.get("qtype") == "writing":
        from tutoros.free_exam import writing_sample_counts
        question = writing_sample_counts(question)
    if patch := ref.get("manual_edit"):
        fields = {key: patch[key] for key in ("stem", "options", "answers", "explanation", "answer_roots") if key in patch}
        question = {**question, **fields, "manual_edit": fields, "draft_local_revision": True}
    if source := ref.get("swap_from_passage_id"):
        question = {**question, "swap_from_passage_id": source}
    if notes := ref.get("teaching_notes"):
        question = {**question, **notes}
    return question


def _usable(question):
    return (not question["archived"] and question["trust"] in DRAW_TRUSTS and not bank_item_problems(question)
            and (question["qtype"] not in OPEN_TYPES or question["trust"] in ("teacher", "printed")))


def _context_practice(db_path, modules, exclude):
    """题型模块从完整语篇配到默认题量，语法课尝试一组配套材料。"""
    targets = [mid for mid in modules if mid in CONTEXT_TYPES]
    selected = {}
    used = set(exclude)
    with connection(db_path) as conn:
        for module in targets or modules:
            qtypes = CONTEXT_TYPES.get(module, ("choice", "fill"))
            params = ",".join("?" for _ in qtypes)
            candidates = conn.execute(f"""SELECT DISTINCT q.passage_id, CASE WHEN q.passage_id IS NULL THEN q.id END AS single_id
                FROM questions q JOIN question_points p ON p.question_id=q.id
                LEFT JOIN passages s ON s.id=q.passage_id LEFT JOIN materials m ON m.id=s.material_id
                WHERE p.point_id LIKE ? AND q.archived=0 AND q.qtype IN ({params})
                    AND COALESCE(m.status,'')<>'incomplete' AND
                    (q.passage_id IS NOT NULL OR q.qtype IN ('task','writing'))
                ORDER BY q.passage_id IS NULL, q.passage_id, single_id""", (module + ".%", *qtypes))
            groups = []
            for pid, single_id in candidates:
                ids = _passage_ids(conn, pid) if pid else [single_id]
                if not 1 <= len(ids) <= DEFAULT_MODULE_QUESTIONS or set(ids) & used:
                    continue
                questions = [read_question(conn, qid) for qid in ids]
                if all(_usable(q) for q in questions) and (not pid or questions[0]["passage_body"].strip()):
                    if not targets:
                        return {module: questions}
                    groups.append((questions, {point for q in questions for point in q["points"]
                                               if point.startswith(module + ".")}))
            fitted, _ = fit_question_groups(groups, DEFAULT_MODULE_QUESTIONS)
            if fitted:
                selected[module] = [q for group, _ in fitted for q in group]
                used.update(q["id"] for q in selected[module])
    return selected


def _passage_ids(conn, passage_id):
    return [r[0] for r in conn.execute(
        "SELECT id FROM questions WHERE passage_id=? ORDER BY no IS NULL,no,id", (passage_id,))]


def build_blocks(db_path, session, *, previous=None, redo=None, notes=None):
    modules = list(dict.fromkeys(m["module_id"] for m in session["modules"] if m["phase"] == "planned"))
    if not modules and not any(followups_for(db_path, session, student_id) for student_id in session["student_ids"]):
        raise ValueError("请先为课次选择计划模块。")
    if redo not in (None, "guides", "practice", "personal", "notes"):
        raise ValueError("备课板块无效。")
    if previous and previous.get("free"):
        if redo is not None:
            raise ValueError("请先选择模块备课，再调整模板板块。")
        previous = None
    blocks = dict(previous or {})
    blocks.pop("exports", None)
    warnings = dict(blocks.get("warnings", {}))
    if notes is not None:
        blocks["notes"] = {**blocks.get("notes", {}), **{key: clean_text(notes[key], label, limit=3000)
                           for key, label in (("vocabulary", "词汇"), ("homework", "作业"), ("timing", "课时安排"))
                           if key in notes}}
        if "word_quiz" in notes:
            blocks["notes"]["word_quiz"] = notes["word_quiz"]
    if redo in (None, "guides"):
        guides, notes = [], []
        for mid in modules:
            card = get_card(db_path, mid)
            if not card or card["status"] != "confirmed":
                notes.append(f"「{get_module(mid)['name']}」还没有确认的讲解卡。")
            else:
                guides.append({"module_id": mid, "revision": card["revision"], "body": card["body"]})
        blocks["guides"], warnings["guides"] = guides, notes
    if redo in (None, "practice", "personal"):
        used, weak = _history(db_path, session["student_ids"])
        with connection(db_path) as conn:
            for student_id in session["student_ids"]:
                for item in _followups(db_path, conn, session, student_id):
                    used.add(item["source"]["question"]["id"])
                    if item["question"]:
                        used.add(item["question"]["id"])
        if redo in (None, "personal"):
            if redo == "personal":
                used.update(ref["id"] for ref in blocks["practice"])
            personal = {}
            personal_warnings = []
            for sid, points in weak.items():
                selected = []
                for mid in sorted({point.split(".")[0] for point in points}):
                    questions, _ = select_questions(db_path, mid, per_point=2, exclude=used, only_points=points)
                    for q in questions[:max(0, 3 - len(selected))]:
                        selected.append(_ref(q))
                        used.add(q["id"])
                personal[str(sid)] = selected
                if points and not selected:
                    personal_warnings.append(str(sid))
            blocks["personal"] = personal
            blocks["personal_shortage"] = personal_warnings
        if redo in (None, "practice"):
            used.update(ref["id"] for refs in blocks["personal"].values() for ref in refs)
            contextual = _context_practice(db_path, modules, used)
            used.update(q["id"] for group in contextual.values() for q in group)
            practice, notes = [], []
            for mid in modules:
                group = contextual.get(mid, [])
                remaining = DEFAULT_MODULE_QUESTIONS - len(group)
                items, _ = select_questions(db_path, mid, per_point=remaining, exclude=used) if remaining else ([], {})
                # Give each eligible point a slot before taking another from the same point.
                slots = {}
                ranked = []
                for item in items:
                    point = item["_point"]
                    rank = slots.get(point, 0)
                    slots[point] = rank + 1
                    ranked.append((rank, item))
                items = [q for _, q in sorted(ranked, key=lambda pair: pair[0])[:remaining]]
                practice.extend(map(_ref, items))
                practice.extend(map(_ref, group))
                used.update(q["id"] for q in items)
                if len(items) < remaining:
                    notes.append(f"「{get_module(mid)['name']}」已配 {len(items) + len(group)}/{DEFAULT_MODULE_QUESTIONS} 题。")
            blocks["practice"], warnings["practice"] = practice, notes
    blocks["warnings"] = warnings
    blocks.setdefault("notes", {})
    return blocks


def save_prep(db_path, session_id, *, session_revision, prep_revision=0, redo=None, notes=None):
    with connection(db_path) as conn:
        session = read_session(conn, session_id)
    if session["revision"] != session_revision:
        raise RecordConflictError("课次已变化，请刷新后再备课。")
    if set((session.get("course_plan") or {}).get("kinds", [])) - {"module"}:
        raise ValueError("本课包含单元课或自由课，请在本课备课中按所选范围生成。")
    old = get_prep(db_path, session_id)
    if redo and not has_preparation(old):
        raise ValueError("请先生成备课。")
    blocks = build_blocks(db_path, session, previous=old["blocks"] if has_preparation(old) else None, redo=redo, notes=notes)
    _store_blocks(db_path, session_id, session_revision, prep_revision, blocks)


def confirmed_independent_preps(db_path, session):
    """List downloadable independent preparations for exactly this group."""
    participants = json.dumps(sorted(session["student_ids"]))
    with connection(db_path) as conn:
        rows = conn.execute("""SELECT j.id,json_extract(j.result,'$.material.title') AS title
            FROM jobs j
            WHERE j.kind='free_prep' AND j.status='done'
              AND coalesce(j.subject_id,'english')=?
              AND json_extract(j.params,'$.archived_at') IS NULL
              AND json_extract(j.params,'$.session_id') IS NULL
              AND json_extract(j.result,'$.confirmed_at') IS NOT NULL
              AND coalesce(json_array_length(j.result,'$.quality_findings'),0)=0
              AND (SELECT json_group_array(value) FROM
                  (SELECT DISTINCT value FROM json_each(j.params,'$.students') ORDER BY value))
                  =json(?)
            ORDER BY j.id DESC""", (session["subject_id"] or "english", participants))
        return {row["id"]: f"{row['title']} · #{row['id']}" for row in rows if row["title"]}


def adopt_free_prep(db_path, session_id, job_id, *, session_revision, prep_revision, independent=False):
    from tutoros.free_documents import material_guides, material_refs
    from tutoros.free_prep import require_free_export_ready
    with connection(db_path) as conn:
        session = read_session(conn, session_id)
        job = conn.execute("""SELECT params,result FROM jobs WHERE id=? AND kind='free_prep' AND status='done'
                           AND coalesce(subject_id,'english')=? AND json_extract(params,'$.archived_at') IS NULL""",
                           (job_id, session["subject_id"] or "english")).fetchone()
    if not job:
        raise ValueError("自由备课还没有完成。")
    params = json.loads(job["params"])
    result = json.loads(job["result"])
    if independent:
        if (session["status"] != "planned" or params.get("session_id") is not None
                or set(params.get("students", [])) != set(session["student_ids"])
                or not result.get("confirmed_at") or result.get("quality_findings")):
            raise ValueError("请选择与本课学生一致、已确认且可下载的独立备课。")
    elif (params.get("session_id"), params.get("session_revision"), params.get("prep_revision")) != (
            session_id, session_revision, prep_revision):
        raise RecordConflictError("课次或备课在生成期间已变化，请按当前版本重新生成。")
    if not independent and (plan := session.get("course_plan")) and (
            params.get("anchor") != course_anchor(session) or
            set(params.get("students", [])) != set(session["student_ids"]) or
            not set(plan["kinds"]) & {"unit", "free"}):
        raise RecordConflictError("备课与当前课次的学生或课型不匹配，请按所选范围重新生成。")
    material = result["material"]
    if material.get("paper_kind") == "general":
        if material.get("release_errors"):
            raise ValueError("请先处理卷面的缺题或答案问题。")
        blocks = {"job_id": job_id, "manual_notes": material["title"]}
        return _store_blocks(db_path, session_id, session_revision, prep_revision, blocks,
                             confirmed_result=job["result"])
    if session["subject_id"] == "math":
        if (not independent or material.get("subject_id") != "math" or material.get("release_errors")
                or len(material.get("math_items", [])) != 24):
            raise ValueError("请选择已确认、可下载的数学整卷。")
        blocks = {"job_id": job_id, "manual_notes": f"数学备课 · {material['title']} · 稿件 #{job_id}"}
        return _store_blocks(db_path, session_id, session_revision, prep_revision, blocks,
                             confirmed_result=job["result"])
    if result.get("quality_findings"):
        material["quality_findings"] = result["quality_findings"]
    from tutoros.free_student_paper import check_standalone_theme, independent_request
    brief = params.get("brief", "")
    with connection(db_path) as conn:
        conn.execute("BEGIN")
        items = _read_items(conn, material_refs(material))
    by_id = {q["id"]: q for q in items}
    if not material.get("exam_spec") and (material.get("independent_written") or independent_request(brief)):
        check_standalone_theme(material, brief, by_id)
    require_free_export_ready(material, by_id=by_id)
    blocks = {"free": material, "job_id": job_id, "guides": material_guides(material),
              "practice": material_refs(material), "personal": {}, "warnings": {}, "notes": {}}
    _store_blocks(db_path, session_id, session_revision, prep_revision, blocks,
                  confirmed_result=job["result"] if independent else None)


def _store_blocks(db_path, session_id, session_revision, prep_revision, blocks, *, confirmed_result=None):
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = read_session(conn, session_id)
        prior = conn.execute("SELECT revision,blocks FROM session_preps WHERE session_id=?", (session_id,)).fetchone()
        if current["revision"] != session_revision or (prior[0] if prior else 0) != prep_revision:
            raise RecordConflictError("备课或课次已变化，请刷新后重试。")
        if current["archived"] or current["status"] not in ("planned", "prepared"):
            raise ValueError("只有待备课或已备课的有效课次可以改备课。")
        if "job_id" in blocks and not conn.execute("""SELECT 1 FROM jobs WHERE id=? AND kind='free_prep' AND status='done'
                       AND json_extract(params,'$.archived_at') IS NULL AND (? IS NULL OR result=?)""",
                       (blocks["job_id"], confirmed_result, confirmed_result)).fetchone():
            raise RecordConflictError("自由备课已变化或作废，请重新选择。")
        if current.get("course_plan"):
            blocks = {**blocks, "course_plan": current["course_plan"]}
        if prior:
            previous = json.loads(prior["blocks"])
            history = previous.pop("previous_preparations", [])
            if (old_job := previous.get("job_id")) and old_job != blocks.get("job_id"):
                history.append({"revision": prep_revision, "blocks": previous})
            if history:
                blocks = {**blocks, "previous_preparations": history}
        conn.execute("""INSERT INTO session_preps(session_id,blocks,revision,updated_at) VALUES (?,?,?,?)
                       ON CONFLICT(session_id) DO UPDATE SET blocks=excluded.blocks,revision=excluded.revision,
                       updated_at=excluded.updated_at""",
                     (session_id, json.dumps(blocks, ensure_ascii=False), prep_revision + 1, timestamp()))
        if confirmed_result is not None:
            advance_session_in_transaction(conn, session_id, "prepared", expected_revision=session_revision)


def _read_items(conn, refs, *, returned=None, available_only=False, subject_id="english"):
    result = []
    incomplete = {r[0] for r in conn.execute("SELECT id FROM materials WHERE status='incomplete'")}
    broken = {r[0] for r in conn.execute("""SELECT p.id FROM passages p LEFT JOIN materials m ON m.id=p.material_id
                          WHERE m.status='incomplete' OR trim(p.body)=''""")}
    for ref in refs:
        question = read_question(conn, ref["id"], subject_id=subject_id)
        provenance = (question.get("verify_info") or {}) if question else {}
        exam_draft = (question and not question["archived"] and question["source_kind"] == "ai_original"
                      and ref.get("free_exam") and provenance.get("origin") == "free_exam"
                      and ref["free_exam"] == provenance.get("section") and provenance.get("review_models"))
        candidate = (question and not question["archived"] and question["trust"] == "unverified"
                     and provenance.get("origin") == "paper_candidate" and ref.get("paper_scope")
                     and ref["paper_scope"] == provenance.get("paper_scope"))
        trusted = (question and not question["archived"] and question["trust"] in DRAW_TRUSTS
                   and (question["qtype"] not in OPEN_TYPES or question["trust"] in ("teacher", "printed")))
        if ref.get("english_stock") and subject_id == "english" and question:
            from tutoros.english_stock import eligible
            trusted = eligible(question)
        if question and not question["archived"] and question["trust"] == "flagged":
            receipts = [f for f in ambiguity_review(question).get("findings", [])
                        if f["question_revision"] == ref["revision"] and f["stored_revision"] == question["revision"]
                        and f["original_stem"] == question["stem"]]
            repair = (returned or {}).get(ref["id"])
            resolved = next((f for f in receipts if ref.get("resolved_return") == f["created_at"]), None)
            if resolved and question["qtype"] == "cloze":
                displayed = ordered_choice(question, ref["option_order"]) if "option_order" in ref else question
                manual = ref.get("manual_edit") or {}
                revised_options = manual.get("options") or ref.get("reading_options") or []
                option = question["options"][ord(resolved["alternative"]) - 65]
                if option in displayed["options"] and len(revised_options) == len(displayed["options"]):
                    index = displayed["options"].index(option)
                    trusted = (revised_options[index] != option and
                               (bool(manual) or bool(ref.get("teacher_explanation"))))
            if repair in receipts or trusted:
                question = {**question, "revision": ref["revision"]}
                trusted = True
        if not question or question["revision"] != ref["revision"] or not (trusted or exam_draft or candidate):
            if available_only:
                continue
            raise RecordConflictError("备课里的题目已修改、作废或不再可用，请重做对应练习板块。")
        if question["material_id"] in incomplete or question["passage_id"] in broken:
            if available_only:
                continue
            raise RecordConflictError("题目来源或语篇已标为不完整，请重新取材。")
        result.append(paper_question_view(question, ref))
    rendered = []
    for pid, questions in groupby(result, key=lambda q: q["passage_id"]):
        group = list(questions)
        original = [q for q in group if not (q.get("verify_info") or {}).get("shared_with")]
        if pid and not available_only and (not original or [q["id"] for q in original] != _passage_ids(conn, pid)):
            raise RecordConflictError("语篇配套题已变化，请重做共同练习。")
        if pid:
            body = (original or group)[0]["passage_body"]
            tails = list(dict.fromkeys((q.get("verify_info") or {}).get("continuation", "") for q in group))
            if any(q["passage_body"] != body for q in group if (q.get("verify_info") or {}).get("shared_with")):
                raise RecordConflictError("新增卷内题与源语篇版本不符。")
            if any(tails):
                body = "\n\n".join([body, *(tail for tail in tails if tail)])
                group = [{**q, "passage_body": body} for q in group]
        rendered.extend(group)
    return rendered


def lesson_timing(minutes, blocks):
    stages = []
    if blocks["guides"]:
        stages.append(("讲解与示范", 3))
    if blocks["practice"]:
        stages.append(("共同练习与讲评", 4))
    if any(blocks["personal"].values()):
        stages.append(("个人回练", 2))
    if stages:
        stages.append(("总结与布置作业", 1))
    total = sum(weight for _, weight in stages)
    elapsed = cumulative = 0
    timing = []
    for label, weight in stages:
        cumulative += weight
        end = minutes * cumulative // total
        if end > elapsed:
            timing.append((label, end - elapsed))
        elapsed = end
    return timing


def preview_practice(db_path, blocks):
    with connection(db_path) as conn:
        return (_read_items(conn, blocks["practice"]),
                {sid: _read_items(conn, refs) for sid, refs in blocks["personal"].items()})


def _document(session, student_name, paper_id, guides, practice, personal, retests, notes, timing, audience):
    doc = setup_document([student_name], session["session_date"], session["duration_minutes"])
    header = doc.sections[0].header.paragraphs[0]
    if paper_id:
        header.add_run(f" | 卷号 P{paper_id}").font.size = Pt(9)
    doc.add_paragraph("英语课次练习" if audience != "teacher" else "英语课次练习 · 教师版", "Title")
    if words := notes.get("word_quiz"):
        from tutoros.free_documents import word_quiz
        heading(doc, "词汇检测 · 看英写中")
        word_quiz(doc, words, "看英写中", audience == "teacher")
    if audience != "teacher":
        if guides:
            heading(doc, "知识讲解")
            for guide in guides:
                doc.add_heading(get_module(guide["module_id"])["name"], level=2)
                _card_pages(doc, guide["body"])
        if vocabulary := paper_text(notes.get("vocabulary", "")):
            heading(doc, "词汇")
            doc.add_paragraph(vocabulary)
        if practice:
            heading(doc, "共同练习")
            _question_pages(doc, practice)
        if personal:
            heading(doc, "个人回练")
            _question_pages(doc, personal, start=len(practice) + 1)
        if retests:
            heading(doc, "复测练习")
            _question_pages(doc, retests, start=len(practice) + len(personal) + 1)
        if homework := paper_text(notes.get("homework", "")):
            heading(doc, "作业")
            doc.add_paragraph(homework)
    else:
        if notes.get("timing"):
            heading(doc, "课时安排")
            doc.add_paragraph(notes["timing"])
        elif timing:
            heading(doc, "建议课时分配")
            for label, minutes in timing:
                doc.add_paragraph(f"{label} · {minutes} 分钟")
        heading(doc, "参考答案与解析（教师用）")
        _answer_pages(doc, practice + personal)
        if retests:
            heading(doc, "复测练习答案")
            _answer_pages(doc, retests, start=len(practice) + len(personal) + 1)
    result = BytesIO()
    doc.save(result)
    return result.getvalue()


def export_prep(db_path, session_id, *, prep_revision, student_id):
    return prepare_word(db_path, session_id, prep_revision=prep_revision, student_ids=[student_id])[student_id]


def prepare_word(db_path, session_id, *, prep_revision, student_ids=None, confirm_revision=None, preview=False, audiences=("student", "teacher"), print_layout=None):
    """生成这版课次的试卷。确认和出卷可以在同一事务完成。"""
    with connection(db_path) as conn:
        conn.execute("BEGIN" if preview else "BEGIN IMMEDIATE")
        session = read_session(conn, session_id)
        row = conn.execute("SELECT blocks,revision FROM session_preps WHERE session_id=?", (session_id,)).fetchone()
        targets = session["student_ids"] if student_ids is None else student_ids
        if (not row or row["revision"] != prep_revision or session["archived"]
                or not set(targets) <= set(session["student_ids"])):
            raise RecordConflictError("备课或课次已变化，请刷新后再生成。")
        blocks = json.loads(row["blocks"])
        if blocks.get("free") and blocks.get("job_id") and conn.execute(
                "SELECT 1 FROM jobs WHERE id=? AND json_array_length(result,'$.quality_findings')>0",
                (blocks["job_id"],)).fetchone():
            raise RecordConflictError("本课采用的试卷有新退回记录，请采用复核后的修订稿。")
        if not has_preparation({"blocks": blocks}):
            raise ValueError("请先生成本课备课。")
        for guide in blocks["guides"]:
            card = conn.execute("SELECT status,revision FROM kp_cards WHERE module_id=?", (guide["module_id"],)).fetchone()
            if not card or card["status"] != "confirmed" or card["revision"] != guide["revision"]:
                raise RecordConflictError("讲解卡已修改或撤回，请重做讲解板块。")
        practice = _read_items(conn, blocks["practice"])
        layout = print_layout or blocks.get("free",{}).get("print_layout")
        if layout:
            from tutoros.paper_layout import printed_english
            from tutoros.free_documents import material_refs
            by_id = {q["id"]:q for q in practice}
            displayed = printed_english({**blocks["free"],"print_layout":layout},by_id)
            practice = [by_id[r["id"]] for r in material_refs(displayed)]
        per_student = {sid: _read_items(conn, blocks["personal"].get(str(sid), [])) for sid in targets}
        additional = blocks.get("free") or blocks.get("notes", {}).get("word_quiz")
        timing = lesson_timing(session["duration_minutes"], blocks)
        date_and_length = [session["session_date"], session["duration_minutes"]]
        if print_layout:
            from hashlib import sha256
            variant = sha256(json.dumps(print_layout,sort_keys=True).encode()).hexdigest()
            previous_exports = blocks.get("layout_exports",{}).get(variant,{})
        else:
            previous_exports = blocks.get("exports", {})
        exports = {**previous_exports, "papers": dict(previous_exports.get("papers", {})),
                   "retests": dict(previous_exports.get("retests", {}))}
        if exports.get("date_and_length") != date_and_length:
            exports = {"date_and_length": date_and_length, "papers": {}}
        assignments = exports.setdefault("retests", {})
        downloads = {}
        for student_id, personal in per_student.items():
            paper_id = exports["papers"].get(str(student_id))
            if paper_id is None:
                excluded = {q["id"] for q in practice + personal}
                chosen = [item for item in _followups(db_path, conn, session, student_id, excluded) if item["question"]]
                retests = [item["question"] for item in chosen]
            else:
                chosen = []
                retests = _read_items(conn, [entry["ref"] for entry in assignments.get(str(student_id), {}).values()])
            if not (practice or personal or additional or retests):
                continue
            if paper_id is None and not preview:
                paper_id = conn.execute("INSERT INTO papers(session_id,title,created_at) VALUES (?,?,?)",
                                        (session_id, blocks.get("free", {}).get("title", "英语课次练习"), timestamp())).lastrowid
                items = practice + personal + retests
                conn.executemany("INSERT INTO paper_questions(paper_id,no,question_id,snapshot) VALUES (?,?,?,?)",
                                 [(paper_id, n, q["id"], snapshot_question(q)) for n, q in enumerate(items, 1)])
                conn.executemany("INSERT INTO paper_question_students(paper_id,no,student_id) VALUES (?,?,?)",
                                 [(paper_id, n, student_id) for n in range(1, len(items) + 1)])
                exports["papers"][str(student_id)] = paper_id
                assignments[str(student_id)] = {str(item["source"]["id"]): {"no": n, "ref": _ref(item["question"])}
                                                for n, item in enumerate(chosen, len(practice) + len(personal) + 1)}
            student_name = conn.execute("SELECT name FROM students WHERE id=?", (student_id,)).fetchone()["name"]
            if "free" in blocks:
                from tutoros.free_documents import document
                material = {**blocks["free"],"print_layout":layout} if layout else blocks["free"]
                if retests:
                    label = "复测练习（不计分）" if "scored_total" in material else "复测练习"
                    chapter = {"title": label, "blocks": [{"type": "题库", "title": label, "questions": list(map(_ref, retests))}]}
                    material = {**material, "chapters": [*material["chapters"], chapter]}
                files = {a: document(material, practice + retests, a, name=student_name,
                                     date=session["session_date"], minutes=session["duration_minutes"],
                                     paper_id=paper_id) for a in audiences}
            else:
                files = {a: _document(session, student_name, paper_id, blocks["guides"], practice, personal, retests,
                                      blocks.get("notes", {}), timing, a) for a in audiences}
            downloads[student_id] = (paper_id, files)
        if not downloads:
            raise ValueError("还没有可导出的练习题，请补充可用题后重做练习板块。")
        if not preview and previous_exports != exports:
            if print_layout:
                blocks.setdefault("layout_exports",{})[variant] = exports
            else:
                blocks["exports"] = exports
            conn.execute("UPDATE session_preps SET blocks=? WHERE session_id=? AND revision=?",
                         (json.dumps(blocks, ensure_ascii=False), session_id, prep_revision))
        if confirm_revision is not None and not preview:
            advance_session_in_transaction(conn, session_id, "prepared", expected_revision=confirm_revision)
    return downloads
