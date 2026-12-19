"""Draft and independently review the installed Zhejiang math simulation preset."""
from fractions import Fraction
import json
import re
import unicodedata

from tutoros.subject_rules import teaching_guidance
from tutoros.ai_task import AITaskError, question_payload, run_json_task
from tutoros.llm import DEFAULT_MODEL, PRO_MODEL, LLMError
from tutoros.math_calculation import CONTRACTS, PROMPT as CALC_PROMPT, compile_calculation, verify_key
from tutoros.math_omml import FRACTION_PROMPT, equation
from tutoros.math_verify import normalize_math, verify
from tutoros.word_rich import _MARKUP
from tutoros.math_pack import STANDARD
from tutoros.question_checks import references_figure
from tutoros.question_payload import validate_payload
from tutoros.subject_adapters import resolve_cards
from tutoros.subjects import MATH
from tutoros.teaching import clean_text
from tutoros.teaching_methods import skill_prompt


SECTIONS = {"choice": "一、选择题（10 题，每题 3 分，共 30 分）",
            "fill": "二、填空题（6 题，每题 3 分，共 18 分）",
            "solution": "三、解答题（8 题，共 72 分）"}
EXPECTED = {"choice": [3] * 10, "fill": [3] * 6, "solution": [6, 6, 8, 8, 10, 10, 12, 12]}
GROUPS = tuple(tuple(range(start, end)) for start, end in (
    (1, 6), (6, 11), (11, 14), (14, 17), (17, 21), (21, 23), (23, 25)
))
TOPICS = (
    "algebra", "geometry", "algebra", "statistics", "function", "geometry", "statistics", "algebra", "function", "geometry",
    "algebra", "function", "geometry", "statistics", "algebra", "geometry",
    "algebra", "statistics", "geometry", "geometry", "algebra", "geometry", "function", "geometry",
)
TOPIC_NAMES = {"algebra": "数与代数", "geometry": "图形与几何", "function": "函数", "statistics": "统计与概率"}
CONCEPTS = (
    "有理数运算", "轴对称图形辨析", "科学记数法", "中位数", "一次函数求值",
    "平行线角关系", "两步简单概率", "因式分解", "二次函数顶点辨认", "圆周角",
    "负整数有理数混合运算", "反比例函数取值", "多边形内角和", "加权平均", "一元一次不等式",
    "相似或圆中的比例计算", "分式方程与增根", "频数、样本推断或概率",
    "直角三角形的高", "三角形全等或平行四边形证明",
    "数的结构阅读类比或整式推理", "圆的切线或弦角证明", "二次函数区间讨论", "几何分类讨论与两种合法情形",
)
SOURCES = {"bank": "校本真题库", "locked": "母题锁图变式", "original": "AI 原创 + 声明式代码画图"}
SHORT = "数学专项"


def exam_format(presets, brief, mode=None):
    if mode not in (None, "full", "short"):
        raise ValueError("请选择数学专项卷或 120 分整卷。")
    preset = parse_preset(presets, "120 分整卷")
    if preset is None:
        return None
    if mode == "full" or mode is None and parse_preset(presets, brief):
        return "full"
    return "short" if mode == "short" or isinstance(brief, str) and brief.strip() else None


def parse_preset(presets, brief):
    preset = presets.get(STANDARD)
    if (not preset or preset.get("sections") != EXPECTED or preset.get("total") != 120
            or preset.get("minutes") != 120 or not isinstance(brief, str)):
        return None
    return preset if any(token in brief for token in ("120", "１２０", "统考", "整卷", "中考")) else None


def _slot(no):
    kind = "choice" if no <= 10 else "fill" if no <= 16 else "solution"
    score = EXPECTED[kind][no - 17] if kind == "solution" else 3
    return {"no": no, "kind": kind, "score": score, "topic": TOPICS[no - 1], "concept": CONCEPTS[no - 1],
            **({"check_kind": CONTRACTS[no]} if no in CONTRACTS else {}),
            **({"part_points": [score // 2, score - score // 2]} if kind == "solution" else {})}


def _short_slots(brief):
    kinds = ("choice", "choice", "choice", "fill", "fill", "solution")
    return [{"no": i, "kind": kind, "score": 6 if kind == "solution" else 3,
             "topic": "focus", "concept": brief, **({"part_points": [3, 3]} if kind == "solution" else {})}
            for i, kind in enumerate(kinds, 1)]


def _texts(value, name, limit, *, maximum=6):
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError(f"{name}须以列表给出，最多 {maximum} 项。")
    return [clean_text(text, name, limit, required=True) for text in value]


def _plain_math(value):
    return normalize_math(value)


def _stem_signature(stem):
    compact = re.sub(r"[\s$。．？?]", "", unicodedata.normalize("NFKC", stem))
    return re.sub(r"(?:\([A-D]?\)|_{2,})$", "", compact)


def _without_repeated_parts(stem, parts):
    pieces = re.split(r"\n\s*[（(]([1-4])[）)]\s*", stem.strip())
    positions = [str(no) for no in range(1, len(parts) + 1)]
    if pieces[1::2] == positions and all(
        _stem_signature(text).rstrip("；;") == _stem_signature(part["text"]).rstrip("；;")
        for text, part in zip(pieces[2::2], parts, strict=True)
    ):
        return pieces[0].rstrip()
    return stem


def validate_item(row, slot, *, locked=None, defer_figure=False):
    kind, score, topic = (slot[key] for key in ("kind", "score", "topic"))
    if not isinstance(row, dict) or type(row.get("no")) is not int or row["no"] != slot["no"]:
        raise ValueError(f"题号未对齐第 {slot['no']} 题。")
    stem = clean_text(row.get("stem"), "数学题干", 1200, required=True)
    options = _texts(row.get("options", []), "选项", 300, maximum=4)
    answers = _texts(row.get("answers"), "答案", 1000 if kind == "solution" else 260)
    if not answers or (kind == "choice" and (len(set(options)) != 4 or len(options) != 4 or answers not in
                                              [["A"], ["B"], ["C"], ["D"]])) or (kind != "choice" and options):
        raise ValueError(f"第 {slot['no']} 题选项或答案结构无效。")
    check = None
    if slot.get("check_kind") and not locked:
        from tutoros.job_progress import record
        record("sympy_checking", f"正在验算数学第 {slot['no']} 题")
        row, check = compile_calculation({**row, "options": options, "answers": answers}, slot)
        stem, options, answers = row["stem"], row["options"], row["answers"]
    content = []
    for expression in _texts(row.get("formulae", []), "公式", 650, maximum=4):
        equation(expression)
        content.append({"type": "math", "format": "latex", "source": expression})
    payload = {"schema_version": 1, "type_id": topic, "content": content}
    errors = clean_text(row.get("pitfall", ""), "易错点", 300)
    core = clean_text(row.get("core", ""), "考点", 100) or TOPIC_NAMES.get(topic, "专项考点")
    payload.update(core=core, pitfall=errors, origin="AI 原创", source_tier="original")
    if isinstance(spec := row.get("verification"), dict) and spec:
        values = [options["ABCD".index(answers[0])]] if kind == "choice" else answers
        if not check:
            from tutoros.job_progress import record
            record("sympy_checking", f"正在验算数学第 {slot['no']} 题")
            check = verify_key(spec, values)
        payload.update(local_check=check, verification={**spec, **({"expected": check["actual"]} if
                       locked and "actual" in check else {})})
        if check["status"] == "mismatch":
            raise ValueError(f"第 {slot['no']} 题：{check['message']}")
    if kind == "solution":
        parts = row.get("parts", [])
        if (not isinstance(parts, list) or not 1 <= len(parts) <= 4
                or not all(isinstance(part, dict) and type(part.get("points")) is int and part["points"] > 0 for part in parts)
                or sum(part["points"] for part in parts) != score):
            raise ValueError(f"第 {slot['no']} 题的小问分值必须合计 {score} 分。")
        payload["subparts"] = [{"text": clean_text(p.get("text"), "小问题干", 600, required=True), "points": p["points"]}
                               for p in parts]
        stem = _without_repeated_parts(stem, payload["subparts"])
        steps = row.get("steps")
        if (not isinstance(steps, list) or not 2 <= len(steps) <= 8
                or not all(isinstance(step, dict) and type(step.get("points")) is int and step["points"] > 0
                           for step in steps) or sum(step["points"] for step in steps) != score):
            raise ValueError(f"第 {slot['no']} 题的采分必须合计 {score} 分。")
        payload["rubric"] = {"max_points": score, "methods": [{"name": "参考解法", "steps": [
            {"id": f"s{i}", "criterion": clean_text(step.get("text"), "采分依据", 350, required=True),
             "points": step["points"]} for i, step in enumerate(steps, 1)]}]}
    if locked:
        payload["content"].extend(locked)
    else:
        diagram, alt = row.get("diagram"), row.get("diagram_alt")
        if slot["no"] == 19 and slot.get("concept") == CONCEPTS[18]:
            from tutoros.subject_diagrams import right_triangle_from_text
            if triangle := right_triangle_from_text(stem + "".join(part["text"] for part in payload.get("subparts", []))):
                diagram, alt = triangle, "直角三角形 ABC，直角在 C，边长标注与题干一致。"
        if diagram is not None:
            payload["diagram_draft"] = {"spec": diagram, "alt": alt}
        elif row.get("diagram_draft"):
            payload["diagram_draft"] = row["diagram_draft"]
    if not (defer_figure or locked or payload.get("diagram_draft")) and any(
        references_figure(text) for text in [stem, *(p["text"] for p in payload.get("subparts", []))]
    ):
        raise ValueError(f"第 {slot['no']} 题引用了未提供的题图。")
    payload = validate_payload(payload, needs_solution=kind == "solution")
    explanation = clean_text(row.get("explanation"), "教师解析", 3000, required=True)
    selected_options = [options["ABCD".index(answers[0])]] if kind == "choice" else []
    signed_text = [stem, *selected_options, *answers, explanation, *(part["text"] for part in payload.get("subparts", [])),
                   *(step["criterion"] for method in payload.get("rubric", {}).get("methods", [])
                     for step in method["steps"])]
    for text in signed_text:
        for span in _MARKUP.finditer(text):
            if span[3] is not None:
                continue
            expression = span[1] or span[2]
            equation(expression)
            sides = normalize_math(expression).split("=")
            if len(sides) > 1 and all(re.fullmatch(r"[0-9.+^*/()-]+", side) for side in sides):
                for left, right in zip(sides, sides[1:]):
                    if verify({"kind": "arithmetic", "expression": left, "expected": right})["status"] == "mismatch":
                        raise ValueError(f"第 {slot['no']} 题出现数值等式矛盾。")
    return {"no": slot["no"], "qtype": kind, "points_value": score, "stem": stem, "options": options,
            "answers": answers, "explanation": explanation,
            "payload": payload}


def student_surface(item):
    payload = item["payload"]
    display = []
    for block in payload.get("content", []):
        kind = block["type"]
        key = {"text": "text", "math": "source", "image": "alt"}[kind]
        display.append({"type": kind, key: block[key]})
    return {"no": item["no"], "kind": item["qtype"], "points": item["points_value"], "stem": item["stem"],
            "content": display, "options": item["options"], "subparts": payload.get("subparts", [])}


def _rules(db_path, stage, slots, reference):
    kinds = {slot["topic"] for slot in slots}
    key = next(iter(kinds)) if len(kinds) == 1 else slots[0]["kind"]
    methods = skill_prompt(resolve_cards(db_path, stage, (key,), subject_id=MATH, reference=reference))
    if stage in {"draft", "swap"}:
        return teaching_guidance(db_path,MATH,[slot["kind"] for slot in slots],reference=reference)+methods
    return methods


_DRAFT = (
    "你为浙江初中数学出题，以教师要求的年级为准。题面条件齐全、用词严密，选项恰有一项正确。"
    "题干完整列出所有必要条件。"
    "考查不同知识点，计算简单但有思维梯度。1–7、11–14、17–20 基础，8–9、15、21–22 中档，10、16、23–24 综合。"
    "辨析图形题要区分‘任意’、‘某一特例’和‘一定’，确保每个选项在给定范围内有唯一真假。"
    "只输出 JSON：{\"questions\":[{\"no\":整数,\"stem\":\"题干\",\"options\":[],\"answers\":[\"简明答案\"],"
    "\"explanation\":\"教师说明\",\"formulae\":[],\"parts\":[{\"text\":\"小问\",\"points\":整数}],"
    "\"steps\":[{\"text\":\"可独立判分的理由和结果\",\"points\":整数}],\"core\":\"考点\",\"pitfall\":\"易错点\","
    "\"verification\":null,\"diagram\":null,\"diagram_alt\":\"\"}]}。"
    "选择题四个选项且答案只用 A–D；填空答案使用无单位的最简值，多个合法解都列出；"
    "解答题题干给共同条件，小问交给 parts，parts 与 steps 分别严格合计指定满分。选填不返回 parts/steps。"
    "先独立推导，再核对答案和采分点引用了同一结果。数位换位明确首位不为零，运动题给出一致的起止条件。"
    "几何角用三个顶点明确，圆周角核对点在弦的哪一侧。第 22 题优先以半径垂直切线或同一点的两条切线为主。"
    "用到延长线时明确点序并检验交点确实在指定射线上。"
    "除第 19 题外优先使用完整文字描述，题面不写如图、图中、见图。"

    "所有数学表达式（含答案、选项、解析、采分、几何表达式）用 $...$，中文在外。使用普通符号及 LaTeX frac、sqrt、le、ge、angle、triangle、perp、parallel。"
    "formulae 填 []。用合法 JSON 转义所有 LaTeX 反斜杠。答案、解析和评分中的公式也使用 $...$。不要写占位词。"
)

_DIAGRAM_DRAFT = (
    "第 19 题写明直角三角形 ABC 的 ∠ACB=90° 和两条已知直角边 AC、BC 的具体长度。"
    "图字段 diagram 与 diagram_alt。几何图优先使用 construct（如 right_triangle）与 derived_points（如 foot/midpoint），"
    "仅标注题干明确给出的 right_angles、equal_segments、parallel_segments 与 edge_labels（如 {edge:'AC',text:'6'}）；"
    "严禁标出待证关系、待求未知量或未给出的辅助线，图说不得泄露答案。"
    "图只作辅助，所有条件写入题干；即使提供图也不写如图、图中、见图。"
)


def _draft(db_path, client, slots, reference, *, focus="", excluded=(), swap=False, error=""):
    def decode(data):
        _, items = question_payload(data)
        by_no = {row["no"]: row for row in items if isinstance(row, dict) and type(row.get("no")) is int}
        seen = {_stem_signature(stem) for stem in excluded}
        validated, failures = [], {}
        for slot in slots:
            no = slot["no"]
            try:
                if no not in by_no:
                    raise ValueError(f"缺少第 {no} 题。")
                item = validate_item(by_no[no], slot)
                signature = _stem_signature(item["stem"])
                if signature in seen:
                    raise ValueError(f"第 {no} 题题干重复。")
            except ValueError as exc:
                if swap:
                    raise
                failures[no] = str(exc)
            else:
                seen.add(signature)
                validated.append(item)
        return validated if swap else (validated, failures)

    stage = "swap" if swap else "draft"
    prompt = {"slots": [{**slot, "topic": TOPIC_NAMES.get(slot["topic"], slot["topic"])} for slot in slots],
              "focus": focus, "上一次错误": error}
    if swap:
        prompt["禁止照抄的原题题干"] = excluded[0]
    if excluded:
        prompt["已用题干，换一组条件或作答动作"] = list(excluded)[-8:]
    requested = "、".join(str(slot["no"]) for slot in slots)
    request = (f"本次只写且必须写满 {len(slots)} 道，题号依次是 {requested}。"
               "每道题按指定 concept 出题，互不重复；如有 part_points，小问 points 严格照该列表。"
               "每道题必须有非空 answers，解答题明确列出所有小问的答案或结论。")
    instructions = _DRAFT + (_DIAGRAM_DRAFT if any(slot["no"] == 19 for slot in slots) else "")
    if swap and slots[0]["kind"] == "choice":
        instructions = ('改成一道同知识点的初中数学单选。只返回合法 JSON，形式为'
                        '{"questions":[{"no":整数,"stem":"题干","options":["四个不同选项"],'
                        '"answers":["A至D中的一项"],"explanation":"50字内的验算"}]}。'
                        '使用具体数值条件，四选一必须唯一；不要用含参条件判断作为干扰项。'
                        '所有公式写成 $...$，JSON 中转义 LaTeX 反斜杠；无需公式数组或 Markdown。'
                        '可验算的代数或函数求值题附 verification，参数使用 Python 风格四则表达式。')
    advanced = any(slot["kind"] == "solution" for slot in slots)
    model = PRO_MODEL if advanced else DEFAULT_MODEL
    instructions += request + FRACTION_PROMPT + CALC_PROMPT + _rules(db_path, stage, slots, reference)
    if swap:
        instructions += ("换题应为可独立作答的纯文字题。几何题在题干写明点、线、角的完整关系和边界。"
                         "题干与小问均不要使用图字。圆周角写出三个顶点及所对弧的位置。")
    if error:
        instructions += ("本次仅补指定题号，出独立的纯文字题。几何题从“在三角形 ABC 中”或“在圆 O 中”"
                         "直接开始，写出点在哪里及其关系。每个题干和小问均不得依赖图。第 19 题仍附有标注的图。"
                         "保留小问分值，写全答案。")
    if advanced:
        instructions += ("每道解答题答案逐问给最终结论；解析约两至三句，采分点约四条。"
                         "优先选能明确计算或证明的短小情形，避免反复推演或篇幅过长。")
    return run_json_task(client, purpose="free_slot_swap" if swap else "math_exam_draft",
                         messages=[{"role": "system", "content": instructions},
                                   {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}],
                         validate=decode, max_repairs=0, max_tokens=18000 if advanced else 6500,
                         timeout=210 if advanced else 90, reasoning=advanced,
                         temperature=.15, model=model,
                         failure_redactions={}).data


def _blind(db_path, client, items, reference):
    slots = [{"no": item["no"], "kind": item["qtype"],
              "topic": item["payload"].get("type_id", "focus")} for item in items]
    numbers = [slot["no"] for slot in slots]

    def decode(data):
        rows = data.get("solutions") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) != len(numbers):
            raise ValueError("盲解未覆盖同批全部题号。")
        result = {}
        for no, row in zip(numbers, rows, strict=True):
            if not isinstance(row, dict) or row.get("no") != no:
                raise ValueError("数学盲解题号不匹配。")
            answer = _texts(row.get("answers", []), "盲解答案", 250)
            notes = _texts(row.get("findings", []), "待核对项", 320, maximum=4)
            reasoning = row.get("reasoning")
            if not isinstance(reasoning, str) or not reasoning.strip():
                raise ValueError(f"第 {no} 题缺少独立盲解依据。")
            result[no] = {"answers": answer, "findings": notes, "reasoning": reasoning.strip()[:900]}
        return result

    instructions = (
        "你独立担任九年级数学盲解员。输入仅有学生卷题面与考生可见的图说明。"
        "逐题从头推导，检查定义域、边界、漏解、选项唯一性、是否只需初中知识。"
        "若确有问题，findings 用一句话写出反例或缺的条件；没有问题填写 []。"
        "选择题答案仅给 A–D，填空按无单位最简值列出全部合法解。"
        "理由、答案与问题说明统一用 Unicode 数学符号，不使用反斜杠或美元符号。"
        '输出 JSON：{"solutions":[{"no":题号,"answers":["简答"],"reasoning":"写关键等式或反例，100 字以内","findings":[]}]}，按原题序。'
    )
    return run_json_task(client, purpose="math_exam_blind",
                         messages=[{"role": "system", "content": instructions + _rules(db_path, "verify", slots, reference)},
                                   {"role": "user", "content": json.dumps([student_surface(item) for item in items], ensure_ascii=False)}],
                         validate=decode, max_repairs=0, max_tokens=14000, timeout=130,
                         model=PRO_MODEL, temperature=.1,
                         failure_redactions={}).data


def _answer_key(answers):
    normalized = []
    for answer in answers:
        item = _plain_math(unicodedata.normalize("NFKC", answer))
        item = re.sub(r"\s+", "", item)
        try:
            item = str(Fraction(item.replace("(", "").replace(")", ""))) if re.fullmatch(r"\(?-?\d+\)?/\(?\d+\)?", item) else str(Fraction(item))
        except (ValueError, ZeroDivisionError):
            pass
        normalized.append(item)
    return set(normalized)


def review_math_items(db_path, client, items, reference, progress, *, batch_size):
    review = []
    for item in sorted(items, key=lambda value: value["no"]):
        checked = item["payload"].get("local_check", {}).get("status") == "checked"
        if checked and item["qtype"] != "solution":
            item["blind"] = {"status": "local", "findings": []}
        elif item["payload"].get("source_tier") != "bank":
            review.append(item)
    for offset in range(0, len(review), batch_size):
        batch = review[offset:offset + batch_size]
        progress(f"数学独立盲解 · 第 {batch[0]['no']}–{batch[-1]['no']} 题")
        try:
            notes = _blind(db_path, client, batch, reference)
        except (AITaskError, LLMError) as exc:
            for item in batch:
                item["blind"] = {"status": "error", "findings": [str(exc)]}
            continue
        for item in batch:
            proof = notes[item["no"]]
            if item["qtype"] != "solution" and _answer_key(item["answers"]) != _answer_key(proof["answers"]):
                proof["findings"].append("客观题键与独立盲解有差异，需要核对。")
            item["blind"] = {**proof, "status": "review" if proof["findings"] else "checked"}


def build_exam(db_path, client, params, progress, preset):
    from tutoros.free_prep import _redactions
    from tutoros.math_sources import fill_from_bank, materialize_figure, source_options
    from tutoros.prep import replace_text

    if preset not in {"full", "short"}:
        raise ValueError("当前包尚未安装数学自动出卷规格。")
    brief = replace_text(clean_text(params.get("brief"), "教学要求", 1000, required=True), _redactions(db_path))
    reference = params.get("pack_ref")
    full = preset == "full"
    slots = [_slot(i) for i in range(1, 25)] if full else _short_slots(brief)
    groups = GROUPS if full else ((1, 2, 3), (4, 5, 6))
    by_no = {slot["no"]: slot for slot in slots}
    sources = source_options(params.get("math_sources"))
    items = {}
    release_errors = []
    failures = {}
    draft_checks = []
    for numbers in groups:
        progress(f"正在出题 · 第 {numbers[0]}–{numbers[-1]} 题")
        remaining = fill_from_bank(db_path, client, [by_no[no] for no in numbers], items, sources, brief)
        if not remaining:
            continue
        if "original" not in sources:
            release_errors.extend(f"第 {slot['no']} 题缺题：所选来源暂无同考点、同题型库存。" for slot in remaining)
            continue
        excluded = tuple(item["stem"] for item in items.values())
        try:
            drafted, invalid = _draft(db_path, client, remaining, reference, focus=brief, excluded=excluded)
        except (AITaskError, LLMError) as exc:
            drafted, invalid = [], {slot["no"]: str(exc) for slot in remaining}
        draft_checks.append({"phase": "draft", "requested": [slot["no"] for slot in remaining], "rejected": invalid})
        failures.update(invalid)
        for item in drafted:
            materialize_figure(db_path, item)
        items.update((item["no"], item) for item in drafted)

    for _ in range(3 if full else 1):
        if not failures:
            break
        first = next(iter(failures))
        solutions = by_no[first]["kind"] == "solution"
        retry = [by_no[no] for no in failures if not full or (by_no[no]["kind"] == "solution") == solutions][
            :2 if solutions and full else 6
        ]
        reasons = {slot["no"]: failures.pop(slot["no"]) for slot in retry}
        progress("正在补齐缺题 · " + "、".join(map(str, reasons)))
        try:
            drafted, still_missing = _draft(db_path, client, retry, reference, focus=brief,
                                            excluded=tuple(item["stem"] for item in items.values()), error=reasons)
        except (AITaskError, LLMError) as exc:
            drafted, still_missing = [], {slot["no"]: str(exc) for slot in retry}
        draft_checks.append({"phase": "retry", "requested": list(reasons), "rejected": still_missing})
        for item in drafted:
            materialize_figure(db_path, item)
            items[item["no"]] = item
        failures.update(still_missing)
    release_errors.extend(f"第 {no} 题未完成。{message}" for no, message in failures.items())

    if params.get("enable_blind_review", False):
        review_math_items(db_path, client, items.values(), reference, progress, batch_size=5 if full else len(slots))
    ordered = [items[index] for index in sorted(items)]
    total = sum(item["points_value"] for item in ordered)
    expected = sum(slot["score"] for slot in slots)
    if not release_errors and (total != expected or len(ordered) != len(slots)):
        release_errors.append("题量或实际总分与卷型不符。")
    return {"kind": "试卷", "title": "九年级数学 · 浙教版模拟卷（120 分）" if full else "初中数学专项练习",
            "minutes": 120 if full else 25, "total_score": total,
            "exam_spec": STANDARD if full else None, "format": preset, "math_slots": slots,
            "math_items": ordered, "sources": sources, "release_errors": release_errors, "draft_checks": draft_checks,
            "sections": SECTIONS if full else {"choice": "一、选择题", "fill": "二、填空题", "solution": "三、解答题"}}


def swap_item(db_path, client, old, others, reference, *, slot=None):
    from tutoros.math_sources import materialize_figure

    slot = dict(slot or _slot(old["no"]))
    slot["concept"] = old["payload"].get("core") or slot["concept"]
    candidate, = _draft(db_path, client, [slot], reference, excluded=[old["stem"], *(row["stem"] for row in others)],
                        focus="只换指定题位，保持年级、题型、分值、难度和相近考点。", swap=True)
    candidate["blind"] = {"status": "unreviewed", "findings": ["独立换题只用 1 次模型请求，新题待教师核对。"]}
    materialize_figure(db_path, candidate)
    return candidate
