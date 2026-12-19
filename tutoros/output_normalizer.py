"""Local, type-preserving normalization. Never invent an answer, material or option."""
import json
import re
from random import Random

from tutoros.ai_task import model_integer, question_body, decode_body
from tutoros.spec_exam import _normalize_answers, _SECTION_QTYPE


def many(value):
    if isinstance(value, dict):
        return [value]
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def texts(value):
    values = value if isinstance(value, list) else [value]
    return [str(x).strip() for x in values if type(x) in (str, int, float) and str(x).strip()]


def text(value):
    s = "\n".join(texts(value))
    s = re.sub(r"\$\s*\^\s*\{?\s*\\circ\s*\}?\s*(?:\\mathrm\s*\{\s*C\s*\}|C)\s*\$", "℃", s)
    return re.sub(r"\$\s*\^\s*\{\s*\\circ\s*\}\s*\$|\$\s*\^\\circ\s*\$", "°", s)


def _options(value):
    """Keep letter positions even when the model omits an option or its text."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return []
    # An option may start with “A、B两地” or “A. Smith”. Do not strip one apparent
    # list marker unless the list actually carries labels.
    labeled = isinstance(value, dict) or (isinstance(value, list) and
        sum(bool(re.match(r"^[A-F][.．、:：)）]", text(x))) for x in value) >= 2)
    pairs = value.items() if isinstance(value, dict) else (
        (None, opt) for opt in (value if isinstance(value, list) else [value]))
    slots, size = {}, 0
    for key, opt in pairs:
        body = text(opt.get("text") if isinstance(opt, dict) else opt)
        label = labeled and re.match(r"^([A-F])[.．、:：)）]\s*", body)
        if label:
            body = body[label.end():]
            while re.match(r"^([A-F])[.．、:：)）]\s*", body):
                body = re.sub(r"^[A-F][.．、:：)）]\s*", "", body, count=1)
        letter = str(key).strip().upper().rstrip(".．、:：)）") if key is not None else ""
        if not re.fullmatch("[A-Z]", letter):
            letter = label[1] if label else ""
        pos = ord(letter) - ord("A") if letter else size
        size = max(size, pos + 1)
        # Conflicting labels cannot be resolved by changing the answer key.
        slots[pos] = "" if pos in slots or (label and label[1] != letter) else body
    return [slots.get(i, "") for i in range(size)]


def question(raw, kind, number):
    row = dict(raw)
    row["stem"] = text(raw.get("stem") or raw.get("question") or raw.get("writing_task"))
    if kind == "choice":
        row["question"] = text(raw.get("question"))
        context, stem, ask = text(raw.get("context")), text(raw.get("stem")), row["question"]
        if context and context not in stem:
            stem = context if stem in context else context + "\n" + stem
        if ask and ask not in stem:
            stem = ask if stem.strip() in ask else stem.rstrip() + "\n" + ask
        row["stem"] = stem.strip()
    row["no"] = model_integer(raw.get("no", raw.get("number", number)))
    if type(row["no"]) is not int:
        row["no"] = number
    row["options"] = _options(raw.get("options"))
    answer = next((raw[k] for k in ("answers", "answer", "key", "sample") if texts(raw.get(k))), None)
    row["answers"] = texts(answer)
    if kind == "choice" and not row["options"] and len(row["answers"]) == 1:
        distractors = raw.get("distractors")
        wrong = [text(x.get("text") if isinstance(x, dict) else x)
                 for x in distractors] if isinstance(distractors, list) else []
        if len(wrong) == 3 and all(wrong):
            row["options"] = row["answers"] + wrong
            row["answers"] = ["A"]
    row.pop("distractors", None)
    row["explanation"] = text(raw.get("explanation") or raw.get("analysis"))
    row["points"] = texts(raw.get("points"))
    row["difficulty"] = model_integer(raw.get("difficulty", 2))
    for key in ("parts", "steps", "rubric"):
        source = raw.get(key) or (raw.get("subparts") if key == "parts" else None)
        if key == "rubric" and isinstance(source, dict):
            continue
        entries = source if isinstance(source, list) else [source]
        normalized = []
        for entry in entries:
            p = entry if isinstance(entry, dict) else {"text": text(entry)}
            body = text(p.get("text") or p.get("question") or p.get("stem") or p.get("criterion"))
            if body or (key == "parts" and isinstance(source, list)):
                score = model_integer(p.get("points", p.get("score")))
                normalized.append({"text": body, "points": score if type(score) in (int, float) else None})
        row[key] = normalized
    # Bind a full answer to a unique option before interpreting an initial "A " as a label.
    if kind in ("choice", "reading") and len(row["answers"]) == 1:
        full = row["answers"][0]
        if len(full) > 1 and row["options"].count(full) == 1:
            row["answers"] = [chr(65 + row["options"].index(full))]
    row["answers"] = _normalize_answers(row, row["options"], _SECTION_QTYPE[kind])
    if isinstance(raw.get("verification"), list):
        row["verification"] = next(iter(many(raw["verification"])), None)
    return row


def _complete_prefix(body):
    """Close containers at the last complete question/group, never invent a field."""
    stack, quoted, escaped = [], False, False
    boundary = None
    for i, char in enumerate(body):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            keep = char == "[" and (i == 0 or re.search(
                r'"(?:questions|items|groups|sections|chapters)"\s*:\s*$', body[max(0,i-80):i]))
            stack.append(("]" if char == "[" else "}", bool(keep)))
        elif char in "]}":
            if not stack or stack.pop()[0] != char:
                break
            if char == "}" and stack and stack[-1][1]:
                boundary = i+1, "".join(x[0] for x in reversed(stack))
    if boundary:
        end, suffix = boundary
        return decode_body(body[:end] + suffix)
    raise ValueError("模型输出中断，未收到完整题目，请补齐缺题。")


def decode(value, *, truncated=False):
    if isinstance(value, str):
        body = question_body(value)
        try:
            value = decode_body(body)
        except json.JSONDecodeError:
            if not truncated:
                raise
            value = _complete_prefix(body)
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    if isinstance(value, dict):
        return many(value.get("sections") or value.get("chapters") or value)
    rows = many(value)
    if rows and any(k in rows[0] for k in ("groups", "questions", "items", "section_type")):
        return rows
    return [{"questions": rows}]


def _inline_blanks(group):
    """Keep the tested word in context until the local renderer creates each blank."""
    passage = group["passage"]
    explanations = texts(group.get("explanations"))
    rows = []
    rng = Random(passage)
    positions = []

    def blank(match):
        choices = [part.strip() for part in match[1].split("|")]
        choices[0] = re.sub(r"^\d+\s*[:：]\s*(?=[A-Za-z])", "", choices[0])
        if not positions:
            positions.extend(range(4))
            rng.shuffle(positions)
        index = positions.pop()
        if len(choices) < 4:
            choices.extend([""] * (4 - len(choices)))
        choices.insert(index, choices.pop(0))
        i = len(rows)
        explanation = explanations[i] if i < len(explanations) else ""
        rows.append(question(dict(options=choices, answers="ABCD"[index], explanation=explanation), "cloze", i+1))
        return f"[[{i+1}]]"

    body = re.sub(r"\[\[([^\[\]]*\|[^\[\]]*)\]\]", blank, passage)
    if rows:
        group.update(passage=body, questions=rows)


_META_TALK = re.compile(
    r"<\/?think(?:ing)?>|\b(?:let me (?:revise|rethink|recalculate|correct myself)|"
    r"none of (?:the|these) options (?:seem|look|is|are) (?:quite )?(?:perfect|correct|right)|"
    r"I (?:need to|should|must) (?:revise|rewrite|fix|rethink) (?:this|the|my)|"
    r"wait,\s*(?:I made|that's wrong|let me))\b|让我重新(?:出题|修改答案|思考一下)", re.I)


def has_meta_talk(value):
    if isinstance(value, dict):
        return any(map(has_meta_talk, value.values()))
    if isinstance(value, (list, tuple)):
        return any(map(has_meta_talk, value))
    return isinstance(value, str) and bool(_META_TALK.search(value))


def _option_key(value):
    from tutoros.math_verify import expression, normalize_math
    raw = str(value).strip()
    source = normalize_math(raw)
    if source.endswith("的相反数"):
        source = "-(" + source[:-4] + ")"
    if (len(source) <= 80 and re.fullmatch(r"[0-9a-z.+*/^()-]+", source)
            and source.count("^") + source.count("**") <= 3):
        import sympy as sp
        names = set(re.findall("[a-z]", re.sub(r"abs|sqrt", "", source)))
        if len(names) <= 3:
            symbols = {v: sp.Symbol(v, real=True) for v in names}
            try:
                expr, denominators = expression(source, symbols.get("x", sp.Symbol("x")), symbols=symbols)
                if not any(d.free_symbols for d in denominators):
                    if any(power.base.has(sp.Pow) for power in expr.atoms(sp.Pow)):
                        return raw
                    result = sp.expand(expr.doit())
                    if not result.has(sp.zoo, sp.nan):
                        return result
            except (ValueError, SyntaxError, ArithmeticError, TypeError):
                pass
    return re.sub(r"\s+", "", raw).casefold()


def has_equivalent_duplicate_options(options):
    seen = set()
    for opt in options or []:
        key = _option_key(opt)
        if key in seen:
            return True
        seen.add(key)
    return False


def task_passage(body, options, questions):
    """Canonicalize a shared sentence pool, including previously labelled copies."""
    label = r"[A-E][.．、:：)）]\s*"
    embedded = re.findall(r"(?m)^\s*(" + label + r"[^\n]+)", body)
    if embedded:
        body = re.sub(r"(?m)^\s*" + label + r"[^\n]+", "", body).strip()
    pool = _options(options or embedded)
    if not body or len(pool) != 5 or not all(pool) or has_equivalent_duplicate_options(pool):
        raise ValueError("任务型阅读须给完整短文和五个不同的 A–E 选句。")
    def key(sentence):
        return " ".join(re.findall(r"\w+", sentence.casefold()))
    context = {key(s) for s in re.split(r"[.!?\n]|\[\[\d+\]\]|_{2,}", body)}
    context.update(key(q.get("stem") or "") for q in questions)
    if any(key(opt) in context for opt in pool):
        raise ValueError("选句与原文或题干重复，请重新设计选句。")
    return body.rstrip() + "\n\n" + "\n".join(f"{chr(65+i)}. {v}" for i, v in enumerate(pool))


def _strip_embedded_subquestions(passage, qs):
    if not passage or not qs:
        return passage
    lines = passage.splitlines()
    stem_prefixes = []
    for q in qs:
        st = re.sub(r"^\s*\d+[.、)）]\s*", "", (q.get("stem") or "")).strip()
        if len(st) >= 8:
            stem_prefixes.append(st[:12])
    if not stem_prefixes:
        return passage
    kept = []
    for line in lines:
        stripped = re.sub(r"^\s*\d+[.、)）]\s*", "", line).strip()
        if any(stripped.startswith(pref) for pref in stem_prefixes):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def normalize_groups(section, kind):
    for group in many(section.get("groups") or section):
        rows = many(group.get("questions") or group.get("items") or group)
        qs = [question(q, kind, n) for n, q in enumerate(rows, 1)]
        passage = text(group.get("passage") or group.get("passage_body") or
                       section.get("passage") or group.get("material"))
        passage = _strip_embedded_subquestions(passage, qs)
        result = {**group, "passage": passage, "questions": qs}
        if kind == "cloze" and "|" in result["passage"]:
            _inline_blanks(result)
        for key in ("word_bank", "task_options"):
            value = group.get(key) or section.get(key)
            result[key] = _options(value) if key == "task_options" else texts(value)
        yield result
