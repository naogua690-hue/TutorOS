"""Apply the teacher's optional advanced filters once to a resolved paper."""

from collections import Counter, defaultdict

from backend.app.schemas.paper_engine import PrintQuestionEdit
from backend.app.services.cpsat_solver import load_candidates, solve
from tutoros.database import connection
from tutoros.questions import read_question
from tutoros.spec_exam import _SECTION_QTYPE


def _quota(section, subject):
    kind = section["section_type"]
    if subject == "english":
        if kind == "grammar":
            return "grammar"
        if kind == "fill":
            return {"词汇": "vocabulary", "其他填空": "other_fill"}.get(section["title"], "fill")
    return _SECTION_QTYPE[kind]


def select(db, params, material):
    """Pin the previewed questions, solve once without shortening the exclusion window."""
    from tutoros.api.paper_preferences import DIFFICULTY_LEVELS, TeacherBlueprint
    spec = material["resolved_spec"]
    subject, sections = spec["subject_id"], spec["sections"]
    quotas, targets = Counter(), defaultdict(list)
    for index, section in enumerate(sections):
        key = _quota(section, subject)
        quotas[key] += section["count"]
        targets[key].append(index)
    constraints = dict(params.get("bank_constraints") or {})
    students = params.get("students") or []
    constraints.update(quotas=dict(quotas), subject_id=subject, strict_filters=True,
                       student_id=students[0] if students else constraints.get("student_id"))
    constraints.setdefault("include_ai_ready", True)
    bp = TeacherBlueprint.model_validate(constraints)
    if bp.difficulty_level:
        bp.target_difficulty = DIFFICULTY_LEVELS[bp.difficulty_level][0]
        bp.difficulty_tolerance = 0.1
    keep = {qid: i for i, qid in enumerate(bp.keep_question_ids)}
    edits = params.get("bank_edits") or {}
    chosen = defaultdict(list)
    with connection(db) as conn:
        conn.execute("BEGIN")
        from backend.app.services.cpsat_solver import paper_scope_exclusions
        bp.exclude_question_ids = list(set(bp.exclude_question_ids) | paper_scope_exclusions(conn, spec))
        units, edges, _ = load_candidates(conn, bp, bp.exclude_days)
        status, picked, _ = solve(units, edges, bp, bp.difficulty_tolerance, True)
        if status == "UNKNOWN":
            material["generation_errors"].append("题库筛选超时，未确定可用题数。")
        picked.sort(key=lambda u: min(keep.get(qid, len(keep)) for qid in u.ids))
        for unit in picked:
            if len(unit.types) != 1:
                continue
            kind = next(iter(unit.types))
            index = next((i for i in targets[kind] if len(chosen[i]) + len(unit.ids) <= sections[i]["count"]), None)
            if index is None:
                continue
            rows = [read_question(conn, qid, subject_id=subject) for qid in unit.ids]
            if any(q["qtype"] != _SECTION_QTYPE[sections[index]["section_type"]] for q in rows):
                continue
            rows.sort(key=lambda q: (q.get("no") or 0, q["id"]))
            chosen[index].extend(rows)

    missing = keep.keys() - {q["id"] for rows in chosen.values() for q in rows}
    if missing:
        raise ValueError("原选题与当前题量、排除范围或完整性要求冲突，未替换题号：" +
                         "、".join(map(str, sorted(missing))) + "。请核对试排结果。")
    offset = 0
    for i, section in enumerate(sections):
        for j, q in enumerate(chosen.get(i, [])):
            if subject == "english":
                q.update(english_stock=True, points_value=section["score_each"])
            else:
                slots = section.get("slots")
                score = slots[j]["score"] if slots else section["score_each"]
                q.update(no=offset+j+1, points_value=score, section=i,
                         payload={**(q.get("payload") or {}), "bank_question_id": q["id"], "source_tier": "bank"})
            if edit := edits.get(str(q["id"])):
                from tutoros.paper_draft import _manual
                values = PrintQuestionEdit.model_validate(edit).model_dump(exclude_none=True)
                if any(v != q.get(k) for k, v in values.items()):
                    _manual(q, values)
        offset += section["count"]
    return dict(chosen)
