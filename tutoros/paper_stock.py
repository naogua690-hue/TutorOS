"""Local selection for a resolved paper. No client or model is needed here."""
import re
from tutoros.database import connection
from tutoros.english_stock import FILL_DIRECTIONS, fill_form, inventory, requested_form, take
from tutoros.paper_document import questions
from tutoros.questions import _subject_points, read_question
from tutoros.spec_exam import _SECTION_QTYPE
from tutoros.vocabulary import match_vocabulary_from_text


def normalized_stem_key(text):
    """Normalize a question stem or passage body for intra-paper deduplication."""
    raw = (text or "").strip()
    if re.fullmatch(r"(?:第\s*\d+\s*空|Blank\s*\d+)[：:\s_（）()]*", raw, re.IGNORECASE):
        return ""
    cleaned = re.sub(r"^\s*\d+[.、)）]\s*", "", raw)
    cleaned = re.sub(r"\[\[?\d+\]?\]|_{2,}|\(\s*\)|（\s*）", " ", cleaned)
    tokens = re.findall(r"[a-z0-9\u4e00-\u9fff+*/=<>−×÷^-]+", cleaned.casefold())
    return "".join(tokens)


def passage_key(text):
    return re.sub(r"\s+|</?em-dot>", "", text or "").casefold()


def english_context(db, params, material):
    spec = material["resolved_spec"]
    with connection(db) as conn:
        points = _subject_points(conn, spec["subject_id"])
    vocab = match_vocabulary_from_text(spec["title"], params.get("scope", ""), spec["brief"])
    material["matched_vocab_units"] = vocab["unit_codes"]
    return points, vocab


def english_pool(db, params, spec, context):
    points, vocab = context
    return inventory(db, params.get("students", []), spec["brief"], vocab, points,
                     specialty=spec["paper_mode"] == "custom", spec=spec)


def english_rows(material, pool, index, count):
    spec = material["resolved_spec"]
    s = spec["sections"][index]
    kind = s["section_type"]
    shared = kind in ("reading", "cloze", "task_reading", "grammar", "word_bank", "translation")
    if _SECTION_QTYPE[kind] == "fill":
        pool = [g for g in pool if (g[0].get("passage_kind") == kind if shared else not g[0].get("passage_id"))]
    from tutoros.english_stock import _stem_signature
    used = set()
    for q in questions(material):
        ident = (q.get("passage_body") or q["stem"]).strip().casefold()
        used.update((q["id"], ident))
        if not q.get("passage_body"):
            sig, tokens = _stem_signature(ident)
            if sig:
                used.add(("sig", sig))
            if len(tokens) >= 4:
                used.add(("tokens", tokens))
    form = requested_form(spec["brief"]) if kind == "fill" else None
    rows = []
    while len(rows) < count:
        capacity = s["count"] - sum(1 for _ in questions(material, index)) if shared and spec.get("flexible_stock") else count - len(rows)
        group = take(pool, _SECTION_QTYPE[kind], capacity, used,
                     exact=shared and not spec.get("flexible_stock"), form=form)
        if not group:
            break
        if kind == "fill":
            form = form or fill_form(group[0]["stem"])
            s["student_direction"] = FILL_DIRECTIONS[form]
        from copy import deepcopy
        rows.extend(dict(deepcopy(q), english_stock=True, points_value=s["score_each"]) for q in group)
        if group[0].get("passage_body"):
            break
    return rows


def local_rows(db, params, material, slots):
    """Select whole eligible CP-SAT units. Never split a material to meet a quota."""
    from backend.app.schemas.paper_engine import PaperBlueprint
    from backend.app.services.cpsat_solver import load_candidates, solve
    from tutoros.session_prep import _history
    if not slots:
        return []
    if claimed := params.get("_claimed"):
        fresh = local_rows(db, {**params, "_claimed": (), "_exclude": claimed}, material, slots)
        if len(fresh) == len(slots):
            return fresh
    spec = material["resolved_spec"]
    subject = spec["subject_id"]
    kind = slots[0]["kind"]
    students = params.get("students") or []
    used = set(_history(db, students)[0]) if students else set()
    used_stems = set()
    for q in questions(material):
        used.add((q.get("payload") or {}).get("bank_question_id") or q.get("id"))
        if not q.get("passage_body") and (sk := normalized_stem_key(q.get("stem"))):
            used_stems.add(sk)
    used.discard(None)
    used.update(params.get("_exclude", ()))
    from backend.app.services.cpsat_solver import paper_scope_exclusions
    with connection(db) as conn:
        points = _subject_points(conn, subject)
        used.update(paper_scope_exclusions(conn, spec))
        focus = [k for k, name in points.items() if k in spec["brief"] or name and name in spec["brief"]]
        if module := (params.get("unit") or {}).get("module"):
            focus += [k for k in points if k == module or k.startswith(module + ".")]
        used.update(r[0] for r in conn.execute("""
            SELECT q.id FROM questions q LEFT JOIN materials m ON q.material_id=m.id
            LEFT JOIN passages p ON p.id=q.passage_id LEFT JOIN materials pm ON p.material_id=pm.id
            WHERE q.subject_id=? AND (m.status='incomplete' OR pm.status='incomplete'
              OR json_extract(CASE WHEN json_valid(q.verify_info) THEN q.verify_info END,'$.origin')='paper_candidate'
              OR q.answers IN ('[]','')
              OR (q.passage_id IS NOT NULL AND coalesce(trim(p.body),'')='' AND coalesce(trim(p.payload),'')=''))""", (subject,)))
        bp = PaperBlueprint(subject_id=subject, quotas={kind: len(slots)}, point_ids=focus[:500],
                            exclude_question_ids=list(used), include_ai_ready=True, strict_filters=True, target_duration_min=len(slots)*2)
        units, edges, _ = load_candidates(conn, bp, 0)
        _, selected, _ = solve(units, edges, bp, bp.difficulty_tolerance, True)
        rows = []
        for unit in selected:
            group = [read_question(conn, key, subject_id=subject) for key in unit.ids]
            group.sort(key=lambda q: q.get("no") or 0)
            if any(q["qtype"] != kind for q in group):
                continue
            group_stems = [normalized_stem_key(q.get("stem")) if not q.get("passage_body") else "" for q in group]
            if any(sk and sk in used_stems for sk in group_stems):
                continue
            for q, sk in zip(group, group_stems):
                if sk:
                    used_stems.add(sk)
                slot = slots[len(rows)]
                payload = {**(q.get("payload") or {}), "bank_question_id": q["id"], "source_tier": "bank"}
                rows.append({**q, "payload": payload, "no": slot["no"], "points_value": slot["score"],
                             "section": slot["section"]})
    return rows
