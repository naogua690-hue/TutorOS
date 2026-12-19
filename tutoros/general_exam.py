"""Draft independent subject papers using versioned catalog and teaching rules."""
import json

from tutoros.ai_task import AITaskError, run_json_task, text_items, model_integer
from tutoros.knowledge import get_card
from tutoros.llm import LLMError
from tutoros.teaching import clean_text

LABELS = {"choice": "选择题", "fill": "填空题", "solution": "解答题"}


def ask(client, purpose, instruction, payload, validate, *, repairs=0, tokens=6500):
    return run_json_task(client, purpose=purpose, compatible=True, max_repairs=repairs,
                         validate=validate, max_tokens=tokens, timeout=160, temperature=.2, messages=[
                             {"role": "system", "content": instruction},
                             {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                         ]).data


def scope_context(db, client, params, progress):
    from tutoros.free_prep import _redactions
    from tutoros.prep import replace_text
    from tutoros.subject_adapters import catalog, teaching_context

    subject, reference = params["subject_id"], params.get("pack_ref")
    context = teaching_context(db, subject, reference=reference)
    from tutoros.subject_rules import read_rules
    context["subject_rules"] = {**read_rules(db,subject), "subject_id": subject, "constitution": context["constitution"]}
    context["brief"] = replace_text(params["brief"], _redactions(db))
    directory = catalog(db, subject, reference=reference)
    modules = directory.get("modules", [])
    unit = params.get("unit") or {}
    if unit:
        book, title = unit.get("book"), unit["title"]
        if book:
            books = next((entry["books"] for entry in directory.get("versions", [])
                          if entry.get("title") == unit.get("version")), directory.get("books", {}))
            chapter = next((row for row in books.get(book, ()) if row["title"] == title), None)
            if chapter is None:
                raise ValueError("教材目录已更新，请重新选择单元。")
            points = set(chapter.get("points", ()))
            modules = [module for module in modules if any(point["id"] in points for point in module["points"])]
        else:
            modules = [module for module in modules if module["id"] == unit.get("module")]
            if not modules:
                raise ValueError("学科目录已更新，请重新选择单元。")
        context["unit"] = title
    else:
        modules = [module for module in modules if module["name"] in context["brief"]
                   or any(point["name"] in context["brief"] for point in module["points"])]
    found = {module["id"]: get_card(db, f"{subject}:{module['id']}") for module in modules}
    context["knowledge_cards"] = [{"module": module["name"], "body": found[module["id"]]["body"]}
                                  for module in modules if found[module["id"]]]
    context["modules"] = modules
    return context, []


def plan(reply):
    sections = reply.get("sections") if isinstance(reply, dict) else None
    if isinstance(sections, dict):
        sections = [sections]
    if not isinstance(sections, list) or not sections or len(sections) > 12:
        raise ValueError("没有返回可用的题型和题量。")
    rows = []
    for index, row in enumerate(sections, 1):
        if not isinstance(row, dict) or row.get("type") not in tuple(LABELS):
            raise ValueError(f"第 {index} 个板块没有可识别的题型。")
        section = {"type": row["type"]}
        for key, label, limit in (("count", "题量", 40), ("score", "每题分值", 100)):
            value = model_integer(row.get(key))
            if type(value) is not int or not 1 <= value <= limit:
                raise ValueError(f"第 {index} 个板块的{label}需为 1 至 {limit} 的整数。")
            section[key] = value
        lines = model_integer(row.get("lines"))
        section["lines"] = lines if type(lines) is int and 0 <= lines <= 20 else (4 if row["type"] == "solution" else 0)
        rows.append(section)
    if sum(row["count"] for row in rows) > 40:
        raise ValueError("每套卷最多 40 道题。")
    minutes = model_integer(reply.get("minutes", 20))
    if type(minutes) is not int or not 1 <= minutes <= 180:
        minutes = 20
    return {"sections": rows, "minutes": minutes}


def _strings(value, label, maximum, length):
    value = text_items(value)
    if len(value) > maximum:
        raise ValueError(f"{label}格式无效。")
    return [clean_text(item, label, length, required=True) for item in value]


def _item(row, slot, rules, *, defer_figure=False, db=None):
    from tutoros.docx_export import paper_text
    from tutoros.math_calculation import verify_key
    from tutoros.question_checks import check_card_fields
    from tutoros.subject_rules import normalize_option

    kind = slot["type"]
    stem = paper_text(clean_text(row.get("stem"), "题面", 5000, required=True))
    options = _strings(row.get("options", []), "选项", 4, 800)
    switches = rules["check_switches"]
    if switches["strict_option_latex"]:
        options = [normalize_option(option, chemistry=rules["base_card_id"] in {"chemistry", "zj_science"})
                   for option in options]
    answers = _strings(row.get("answers", row.get("answer")), "参考答案", 12, 1800)
    if not stem or not answers or (kind == "choice" and
            (len(set(options)) != 4 or answers not in [["A"], ["B"], ["C"], ["D"]])) or (kind != "choice" and options):
        raise ValueError("缺少可直接作答的题面或答案。")
    payload = {"work_lines": slot["lines"], "source_tier": "original"}
    if defer_figure:
        switches = dict(switches, orphan_figure_check=False)
    elif db is not None:
        from tutoros.paper_figures import bind, figure
        subject = rules["subject_id"]
        bind(db, subject, payload, row)
        for block in payload.get("content", []):
            figure(db, payload, block, subject_id=subject)
    check_card_fields(
        {"payload": payload, "stem": stem, "options": options, "answers": answers, "chemical_equation": row.get("chemical_equation")},
        rules["base_card_id"], switches, check_rubric=False)
    if row.get("steps") or row.get("rubric"):
        from tutoros.spec_exam import _solution_payload
        scoring = _solution_payload(row, answers, slot["score"])
        payload.update({k: scoring[k] for k in ("rubric", "score_warning", "points_value") if k in scoring})
    if switches["arithmetic_check"] and isinstance(spec := row.get("verification"), dict):
        values = [options["ABCD".index(answers[0])]] if kind == "choice" else answers
        check = verify_key(spec, values)
        if check["status"] == "mismatch":
            raise ValueError("卷面答案与本机验算结果矛盾。")
        payload["local_check"] = check
    return {"no": slot["no"], "section": slot["section"], "qtype": kind, "points_value": slot["score"],
            "stem": stem, "options": options, "answers": answers, "payload": payload,
            "explanation": clean_text(row.get("explanation", ""), "解析", 3500)}


def _batch(db, client, context, slots, methods, existing, *, repairs=0):
    lookup = {slot["no"]: slot for slot in slots}

    def decode(reply):
        rows = reply.get("questions") if isinstance(reply, dict) else None
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            raise ValueError("模型没有返回题目。")
        items, errors = {}, {}
        for row in rows:
            if not isinstance(row, dict) or type(number := model_integer(row.get("no"))) is not int or number not in lookup:
                continue
            try:
                item = _item(row, lookup[number], context["subject_rules"], db=db)
                if item["stem"] in existing or any(item["stem"] == other["stem"] for other in items.values()):
                    raise ValueError("题干重复。")
                items[number] = item
            except ValueError as exc:
                errors[number] = str(exc)
        return items, {number: errors.get(number, "缺题") for number in lookup if number not in items}

    from tutoros.subject_rules import prompt
    compiled = prompt(context["subject_rules"], context["scope"].get("学段","初中"), [slot["type"] for slot in slots])
    return ask(client, "subject_paper_draft", compiled + "\n" + """根据教师要求、学科宪法、方法卡和知识卡出题。只返回 JSON。
逐题遵守题位的题型、分值和范围。每道题须有学生可见的全部材料和条件，不引用未提供的图片或资料。
材料可用时要注明来源，虚构材料注明模拟，禁止编造官方引文。不得在题面提示正确选项或解析。
返回 {"questions":[{"no":1,"stem":"完整材料与题干","options":["选项文字"],"answers":["参考答案"],
"explanation":"解析","steps":[{"points":1,"text":"采分依据"}]}]}。选择题 4 个不同选项，单选答案写 A–D。
填空与解答的 options 为 []，按必要的采分点给出答案。公式用 $...$。
可确定性验算的理科题另给 verification 原始条件，支持 arithmetic(expression)、
equation(expression,right)、chemical_balance(equation) 等，同卷面原始条件一致，程序读取实际题键。""",
        {**{k:v for k,v in context.items() if k!="subject_rules"}, "slots": slots, "method_cards": methods, "avoid": existing},
        decode, repairs=repairs, tokens=14000)


def _review(client, context, items, methods):
    public = [{key: item[key] for key in ("no", "stem", "options")} for item in items]

    def decode(data):
        if not isinstance(rows := data.get("solutions"), list):
            raise ValueError("缺少独立作答结果。")
        return rows

    try:
        result = ask(client, "subject_paper_blind", """只看学生题面独立作答。逐题返回可能的答案；
选择题用字母。证据不足时在 concerns 说明实际缺失的条件，没有疑点填空字符串。
只输出 JSON {"solutions":[{"no":1,"answers":["A"],"concerns":""}]}。""",
            {"scope": context["scope"], "method_cards": methods, "questions": public},
            decode, tokens=6500)
    except (AITaskError, LLMError):
        return ["独立审阅未完成，请在发卷前核对答案与评分。"]
    notes = {entry["no"]: entry for entry in result if isinstance(entry, dict) and type(entry.get("no")) is int}
    findings = []
    for item in items:
        number = item["no"]
        answer = notes.get(number, {})
        if not answer:
            findings.append(f"第 {number} 题未取得独立作答结果。")
        elif isinstance(note := answer.get("concerns"), str) and note.strip():
            findings.append(f"第 {number} 题待核对：{note.strip()[:400]}")
        elif item["qtype"] == "choice" and item["answers"] != answer.get("answers"):
            findings.append(f"第 {number} 题的模型盲解与题键有差异，请核对。")
    return findings


def build(db, client, params, progress, presets):
    from tutoros.subject_adapters import resolve_cards

    def methods(phase, kinds=()):
        return resolve_cards(db, phase, kinds, subject_id=params["subject_id"], reference=params.get("pack_ref"))

    progress("正在确定题型、题量与范围")
    selected = params.get("template")
    context, findings = scope_context(db, client, params, progress)
    if selected:
        if selected not in presets:
            raise ValueError("组卷模板已更新，请重新选择。")
        spec = presets[selected]
    else:
        from re import search

        full = bool(search(r"(?<!\d)100\s*分", context["brief"]))

        def decode(data):
            spec = plan(data)
            if full and sum(row["count"] * row["score"] for row in spec["sections"]) != 100:
                raise ValueError("老师要求 100 分，题位分值合计须为 100 分。")
            return spec

        spec = ask(client, "subject_paper_plan", """把教师原话转为组卷规格，保留明确的题量与分数。
格式：{"minutes":20,"sections":[{"type":"choice / fill / solution 三选一","count":3,"score":2,"lines":0}]}。
count 是题量，score 是每题分数，lines 是每题留白行数。合计最多 40 题。未指定时给简短专项。""",
                   {**context, "methods": methods("session")}, decode, repairs=1, tokens=1700)
    slots = []
    for section, spec_row in enumerate(spec["sections"]):
        for _ in range(spec_row["count"]):
            slots.append({**spec_row, "no": len(slots) + 1, "section": section})
    kinds = list(dict.fromkeys(slot["type"] for slot in slots))
    draft_cards = methods("draft", kinds)
    session_cards = methods("session", kinds)
    verify_cards = methods("verify", kinds)
    export_cards = methods("export", kinds)
    context["session_methods"] = session_cards
    context["export_methods"] = export_cards
    budget = getattr(client, "exam_budget", None)
    limit = getattr(budget, "limit", params.get("_exam_limit", 5))
    size = 10 if limit == 15 else 40
    items, missing, repair_notes = {}, {}, {}
    for offset in range(0, len(slots), size):
        group = slots[offset:offset + size]
        progress(f"正在出题 · 第 {group[0]['no']}–{group[-1]['no']} 题")
        try:
            added, errors = _batch(db, client, context, group, draft_cards, [item["stem"] for item in items.values()],
                                   repairs=0)
        except (AITaskError, LLMError) as exc:
            added, errors = {}, {slot["no"]: str(exc) for slot in group}
        else:
            repair_notes.update(errors)
        items.update(added)
        missing.update(errors)
    if missing and (budget is None or budget.remaining() > 0):
        progress("正在补齐第 " + "、".join(map(str, missing)) + " 题")
        gaps = [{**slot, "补题原因": repair_notes.get(slot["no"], "没有收到可用的题目，请按对应题号补齐。")[:180]} for slot in slots if slot["no"] in missing]
        try:
            added, missing = _batch(db, client, context, gaps, draft_cards,
                                    [item["stem"] for item in items.values()])
        except (AITaskError, LLMError):
            pass
        else:
            items.update(added)
    ordered = [items[key] for key in sorted(items)]
    review = ordered and params.get("enable_blind_review", False)
    if review and (budget is None or budget.remaining() > 0):
        progress("正在独立核对学生题面")
        findings.extend(_review(client, context, ordered, verify_cards))
    elif review:
        findings.append("本卷请求额度已用完，请在发卷前核对答案。")
    return {"title": f"{context.get('unit') or context['subject_name']} · {selected or '专项练习'}",
            "paper_kind": "general", "subject_id": params["subject_id"], "math_items": ordered, "spec": spec, "minutes": spec["minutes"],
            "total_score": sum(item["points_value"] for item in ordered),
            "section_titles": {str(i): LABELS[row["type"]] for i, row in enumerate(spec["sections"])},
            "layout_preset": context["layout"].get("preset", "standard_a4"),
            "release_errors": [f"第 {number} 题未完成。{message}" for number, message in missing.items()],
            "quality_findings": findings, "methods": {"draft": draft_cards, "session": session_cards,
                                                       "verify": verify_cards, "export": export_cards}}


def replace_slot(db, subject, paper_id, slot_id, version, swap_id, session_id, progress):
    from tutoros.database import connection
    from tutoros.free_slot_swap import _edit_json, _paper, version_digest
    from tutoros.jobs import ExamBudget
    from tutoros.library_jobs import _client
    from tutoros.students import timestamp
    from tutoros.subject_adapters import resolve_cards

    with connection(db) as conn:
        raw, params, session = _paper(conn, paper_id, version, session_id, subject_id=subject)
    material = json.loads(raw)["material"]
    items = material["math_items"]
    index = next((i for i, item in enumerate(items) if str(item["no"]) == slot_id), None)
    if index is None:
        raise ValueError(f"当前卷面找不到第 {slot_id} 题。")
    client = _client(db)
    client.exam_budget = ExamBudget(db, paper_id)
    context, _ = scope_context(db, client, {**params, "subject_id": subject,
                                           "pack_ref": material.get("pack_ref")}, progress)
    old = items[index]
    kind = old["qtype"]
    slot = {"no": old["no"], "type": kind, "score": old["points_value"],
            "section": old["section"], "lines": old["payload"]["work_lines"]}
    progress(f"正在独立更换第 {slot_id} 题")
    methods = resolve_cards(db, "swap", [kind], subject_id=subject, reference=params.get("pack_ref"))
    if not methods:
        methods = material.get("methods", {}).get("draft", [])
    replacements, gaps = _batch(db, client, {**context, "replace": old["stem"]}, [slot], methods, [q["stem"] for q in items])
    if old["no"] in gaps:
        raise ValueError(f"第 {slot_id} 题未替换，原题已保留。{gaps[old['no']]}请单独重试该题。")
    replacement = replacements[old["no"]]
    findings = [note for note in material.get("quality_findings", []) if not note.startswith(f"第 {slot_id} 题")]
    if params.get("enable_blind_review", False) and client.exam_budget.remaining():
        findings.extend(_review(client, context, [replacement], material["methods"]["verify"]))
    elif params.get("enable_blind_review", False):
        findings.append(f"第 {slot_id} 题已更换，请核对新题答案。")
    updated = _edit_json(raw, ("material",), [(("math_items", index), replacement), (("quality_findings",), findings)])
    changed = json.loads(updated)
    changed.pop("confirmed_at", None)
    changed["quality_findings"] = findings
    child_params = {key: value for key, value in params.items() if key not in {"archived_at", "_worker_job_id"}}
    child_params.update(revises_job_id=paper_id, revision_action="slot_swap", _exam_requests=[], swap_job_id=swap_id)
    if session and session["adopted"]:
        child_params.update(session_id=session["id"], session_revision=session["revision"],
                            prep_revision=session["prep_revision"])
    with connection(db) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _, _, live_session = _paper(conn, paper_id, version_digest(raw), session_id, subject_id=subject)
        if live_session != session:
            raise ValueError("课次已变化。")
        now = timestamp()
        child = conn.execute("""INSERT INTO jobs(kind,status,params,result,created_at,finished_at,subject_id,pack_ref)
            SELECT 'free_prep','done',?,?,?,?,subject_id,pack_ref FROM jobs WHERE id=?""",
            (json.dumps(child_params, ensure_ascii=False), json.dumps(changed, ensure_ascii=False), now, now, paper_id)).lastrowid
    return {"summary": f"已更换第 {slot_id} 题", "paper_id": paper_id, "slot_id": slot_id, "child_id": child}
