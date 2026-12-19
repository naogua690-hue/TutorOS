"""Pick scoped bank questions and create numeric variants of suitable figures."""
from hashlib import sha256
import json
import re

from tutoros.ai_task import AITaskError, question_payload, run_json_task
from tutoros.math_exam import SOURCES, validate_item
from tutoros.math_omml import FRACTION_PROMPT


def source_options(value):
    if value is None:
        return ["original"]
    if not isinstance(value, list) or not value or any(source not in SOURCES for source in value):
        raise ValueError("请至少选择一个可用的数学题源。")
    return [source for source in SOURCES if source in value]


def materialize_figure(db_path, item, subject_id=None):
    from tutoros.paper_figures import bind
    from tutoros.subjects import MATH

    payload = item["payload"]
    if payload.get("diagram_draft"):
        bind(db_path, subject_id or item.get("subject_id") or payload.get("subject_id") or MATH, payload, {})


def fill_from_bank(db_path, client, slots, items, sources, brief):
    if not {"bank", "locked"}.intersection(sources):
        return slots
    from tutoros.questions import iter_questions
    from tutoros.subjects import MATH
    from tutoros.subject_adapters import point_labels

    labels = point_labels(db_path, MATH)
    candidates = list(iter_questions(db_path, subject_id=MATH, trusts=("printed", "teacher")))
    used = {item["payload"].get("bank_question_id") for item in items.values()}
    remaining = []
    # At most one variant per root keeps the short paper's draft and blind-review budget intact.
    locked_attempted = getattr(client, "math_locked_attempted", False)
    for slot in slots:
        focus = slot["concept"]
        for question in candidates:
            payload = question.get("payload") or {}
            topics = [payload.get("core", ""), *(labels.get(key, "") for key in question["points"])]
            if (question["id"] in used or question["qtype"] != slot["kind"] or question["passage_id"]
                    or payload.get("points_value") != slot["score"]
                    or not any(topic and (topic in focus or focus in topic or topic in brief) for topic in topics)):
                continue
            item = {"no": slot["no"], "qtype": question["qtype"], "points_value": slot["score"],
                    "stem": question["stem"], "options": question["options"], "answers": question["answers"],
                    "explanation": question["explanation"],
                    "payload": {**payload, "bank_question_id": question["id"], "type_id": slot["topic"]}}
            if "bank" in sources and question["source_kind"] == "real":
                item["payload"]["source_tier"] = "bank"
            elif "locked" in sources and not locked_attempted and can_lock(item):
                locked_attempted = client.math_locked_attempted = True
                try:
                    item = locked_variant(db_path, client, item, slot, purpose="math_exam_draft")
                except (AITaskError, ValueError):
                    continue
            else:
                continue
            items[slot["no"]] = item
            used.add(question["id"])
            break
        else:
            remaining.append(slot)
    return remaining


NUM = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def can_lock(item):
    payload = item["payload"]
    has_image = any(block["type"] == "image" for block in payload.get("content", ()))
    check = payload.get("local_check") or {}
    return (has_image and bool(NUM.search(item["stem"])) and not payload.get("diagram_spec")
            and item["qtype"] in {"choice", "fill"} and check.get("status") == "checked"
            and isinstance(payload.get("verification"), dict))


def locked_variant(db_path, client, old, slot, *, purpose="free_slot_swap"):
    from tutoros.math_documents import _figure

    if not can_lock(old):
        raise ValueError("锁图改数需要已有题图和可本机验算的客观母题。")
    payload = old["payload"]
    blocks = payload["content"]
    images = [block for block in blocks if block["type"] == "image"]
    hashes = [sha256(_figure(db_path, payload, block, subject_id=old.get("subject_id") or "math")).hexdigest() for block in images]
    conditions = payload["verification"]
    if conditions["kind"] == "function":
        return _locked_function(client, old, slot, blocks, hashes, purpose)
    keys = ("expression", "right", "at")

    def numeric_shape(value):
        return NUM.sub("#", value) if isinstance(value, str) else value

    def decode(packet):
        _, rows = question_payload(packet)
        if len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError("需返回一道锁图变式。")
        raw = rows[0]
        spec = raw.get("verification")
        if (not isinstance(spec, dict) or any(spec.get(key) != conditions.get(key) for key in ("kind", "operator"))
                or spec.get("variable", "x") != conditions.get("variable", "x")
                or any(numeric_shape(spec.get(key)) != numeric_shape(conditions.get(key)) for key in keys)
                or all(spec.get(key) == conditions.get(key) for key in keys)):
            raise ValueError("变式须保持算式结构，只变换数值。")
        stem = raw.get("stem")
        if not isinstance(stem, str) or stem == old["stem"] or numeric_shape(stem) != numeric_shape(old["stem"]):
            raise ValueError("题干只能替换数字。")
        # Keep the changed coefficients/inputs tied to a changed number visible in the problem.
        changed_stem = {(a, b) for a, b in zip(NUM.findall(old["stem"]), NUM.findall(stem), strict=True) if a != b}
        changed_spec = {(a, b) for key in keys if isinstance(spec.get(key), str)
                        for a, b in zip(NUM.findall(conditions[key]), NUM.findall(spec[key]), strict=True) if a != b}
        if not changed_spec or not changed_spec <= changed_stem:
            raise ValueError("验算的变更数字必须对应题干中的数字。")
        if old["qtype"] == "choice":
            options = raw.get("options")
            if not isinstance(options, list) or list(map(numeric_shape, options)) != list(map(numeric_shape, old["options"])):
                raise ValueError("变式选项只能替换数字。")
        candidate = validate_item({**raw, "formulae": []}, slot, locked=blocks)
        answers = candidate["answers"] if old["qtype"] == "fill" else [candidate["options"]["ABCD".index(candidate["answers"][0])]]
        old_answers = old["answers"] if old["qtype"] == "fill" else [old["options"]["ABCD".index(old["answers"][0])]]
        from tutoros.math_exam import _answer_key
        if _answer_key(answers) == _answer_key(old_answers) or candidate["payload"].get("local_check", {}).get("status") != "checked":
            raise ValueError("变式须更新卷面答案并通过本机验算。")
        candidate["payload"].update({key: payload[key] for key in ("asset_pack", "subject_id", "bank_question_id", "core")
                                     if key in payload})
        candidate["payload"].update(source_tier="locked", origin=SOURCES["locked"], locked_image_sha256=hashes)
        candidate["blind"] = {"status": "local", "findings": []}
        return candidate

    request = {"no": old["no"], "stem": old["stem"], "options": old["options"], "answers": old["answers"],
               "verification": conditions, "figure_labels": [block["alt"] for block in images]}
    return run_json_task(
        client, purpose=purpose, max_tokens=1300, max_repairs=0, temperature=.12, timeout=45, validate=decode,
        failure_redactions={},
        messages=[{"role": "system", "content":
                   '只输出 JSON {"questions":[{"no":题号,"stem":"题干","options":[],"answers":[],"explanation":"解析","verification":{}}]}。'
                   "保持题干和选项每一个非数字字符逐字一致。仅改变题干中未标在原图上的数值，题图完全不变。"
                   "同步更新答案与验算数值，保持验算算式及条件的其他字符逐字一致，答案实际值须改变。"
                   "选择题仍唯一正确，答案用字母。只用非负整数替换。"
                   + FRACTION_PROMPT + "锁图改数时沿用题干和选项的原有写法，这条排版要求用于新写的答案和解析。"},
                  {"role": "user", "content": json.dumps(request, ensure_ascii=False)}],
    ).data


def _locked_function(client, old, slot, blocks, hashes, purpose):
    import sympy as sp
    from tutoros.math_exam import _answer_key
    from tutoros.math_verify import expression

    payload = old["payload"]
    condition = payload["verification"]
    variable = condition.get("variable", "x")
    old_at = condition["at"]
    if not re.fullmatch(r"-?\d+", old_at):
        raise ValueError("锁图改数目前支持题干中写明的整数代入位置。")
    pattern = re.compile(r"(?<![A-Za-z])(" + re.escape(variable) + r"\s*=\s*)" + re.escape(old_at) + r"(?![\d.])")
    if len(pattern.findall(old["stem"])) != 1:
        raise ValueError("题干须写明可修改的单个代入位置。")
    symbol = sp.Symbol(variable, real=True)
    formula, _ = expression(condition["expression"], symbol)
    choices = {}
    for delta in (1, -1, 2, -2):
        value = int(old_at) + delta
        if isinstance(condition.get("graph_range"), list) and not condition["graph_range"][0] <= value <= condition["graph_range"][1]:
            continue
        actual = sp.simplify(formula.subs(symbol, value))
        now = {**condition, "at": str(value), "expected": str(actual)}
        from tutoros.math_verify import verify
        if actual != formula.subs(symbol, int(old_at)) and verify(now)["status"] == "checked":
            choices[str(value)] = actual
    if not choices:
        raise ValueError("当前题图与定义域内没有合适的新代入值。")

    def decode(packet):
        at = str(packet.get("at")) if isinstance(packet, dict) else ""
        if at not in choices:
            raise ValueError("模型未选中有效的新代入位置。")
        answer = "$" + sp.latex(choices[at]) + "$"
        options = list(old["options"])
        answers = [answer]
        if old["qtype"] == "choice":
            index = next((i for i, value in enumerate(options) if _answer_key([answer]) == _answer_key([value])), None)
            if index is None:
                index = "ABCD".index(old["answers"][0])
                options[index] = answer
            answers = ["ABCD"[index]]
        new_stem = pattern.sub(lambda match: match[1] + at, old["stem"])
        candidate = validate_item({"no": old["no"], "stem": new_stem, "options": options, "answers": answers,
                                   "explanation": f"将 ${variable}={at}$ 代入函数解析式，得 {answer}。",
                                   "verification": {**condition, "at": at}}, slot, locked=blocks)
        if candidate["payload"]["local_check"]["status"] != "checked":
            raise ValueError("新答案未通过本机验算。")
        candidate["payload"].update({key: payload[key] for key in ("asset_pack", "subject_id", "bank_question_id", "core")
                                     if key in payload})
        candidate["payload"].update(source_tier="locked", origin=SOURCES["locked"], locked_image_sha256=hashes)
        candidate["blind"] = {"status": "local", "findings": []}
        return candidate

    return run_json_task(
        client, purpose=purpose, max_tokens=120, max_repairs=0, temperature=.2, timeout=30,
        validate=decode, failure_redactions={},
        messages=[{"role": "system", "content": '给函数图读值题选一个新代入位置，仅从候选中选。输出 JSON {"at":"所选整数"}。'},
                  {"role": "user", "content": json.dumps({"stem": old["stem"], "old": old_at, "choices": list(choices)},
                                                        ensure_ascii=False)}],
    ).data
