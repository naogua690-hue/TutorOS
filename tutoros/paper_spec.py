"""冻结本次组卷的题位、分值与教学规范。后续环节只取快照。"""
from __future__ import annotations

import json
import re
import unicodedata

from backend.app.services.subject_specs import _card, resolve_subject
from tutoros.ai_task import AITaskError, model_integer, run_json_task
from tutoros.free_prep import _teacher_number
from tutoros.prep import replace_text
from tutoros.spec_exam import _PASSAGE_SECTION_TYPES, _SECTION_ALIASES, _SECTION_QTYPE, _load_subject_context, infer_paper_mode
from tutoros.subject_adapters import assessment, resolve_cards
from tutoros.subject_rules import RuleCompiler, default_exam_blueprint, defaults, math_slot_guidance, normalize_exam_blueprint, reading_targets


_NAMES = {**_SECTION_ALIASES, "写作": "writing", "单项选择题": "choice", "单选题": "choice",
          "任务型": "task_reading", "词框": "word_bank", "翻译题": "translation"}
_NUMBER = r"(?:\d+|[一二两三四五六七八九十]+)"
_COUNT = re.compile(rf"({_NUMBER})\s*(?:道(?:小题|题)?|小题|题|个?空|问)")
_SCORE = re.compile(rf"每(?:道|小)?题\s*(?:为|计|[:=])?\s*(\d+(?:\.\d+)?|{_NUMBER})\s*分(?!钟)")
_PASSAGES = re.compile(rf"({_NUMBER})\s*篇")
_TOPIC = re.compile(r"(?:主题|话题)(?:是|为|[：:])?\s*([^，,。；;\n]+)")
_NEGATE = re.compile(r"(?:不要|去掉|取消|删去|删除|不含|不出|排除|省略|去除|不需要|不考|不设|不包括)\s*$")
_COMPLEX = re.compile(r"减半|翻倍|各占|均分|平分|对调|互换|替换为|(?:改成|换成|改为)(?!\s*[\s\d一二两三四五六七八九十])|"
                      rf"(?:增加|减少|加|减)\s*{_NUMBER}\s*(?:题|道|分)|各\s*{_NUMBER}\s*(?:题|道|分)")
_TOTAL = re.compile(r"(?:总分|满分|合计|全卷|整卷|共)\s*[:为]?\s*(\d+)\s*分(?!钟)|(?<!\d)(100|120|150)\s*分(?!钟)")
_HIGH_SCHOOL_RE = re.compile(r"高中|高[一二三]|高考")
_PACK_LAYOUT_OVERRIDES = {
    "primary_grid": {"body_pt": 11.0, "line_spacing": 1.25, "solution_lines": 4},
    "standard_a4": {"solution_lines": 4},
    "dense_a4": {"margin_x_mm": 16.0, "margin_y_mm": 16.0, "solution_lines": 5},
}


def _normalized(rows):
    """Single boundary for teacher fields, installed templates and the optional parser."""
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list) or not rows:
        raise ValueError("本卷没有可出的题型，请指定至少一个大题。")
    converted = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("大题需要题型、题量和分值。")
        raw = row.get("section_type") or row.get("type") or row.get("qtype") or row.get("title")
        kind = _NAMES.get(str(raw).strip(), raw)
        score = row.get("score_each", row.get("score", 1))
        converted.append({**row, "section_type": kind, "count": model_integer(row.get("count")),
                          "score_each": float(score) if isinstance(score, str) and score.strip() else score})
    result = normalize_exam_blueprint(converted)
    for row, source in zip(result, converted):
        if isinstance(source.get("samples"),list):
            row["samples"] = source["samples"][:row["count"]]
        if "lines" in source:
            row["lines"] = model_integer(source["lines"])
        amount = model_integer(source.get("passages"))
        shared = row["section_type"] in _PASSAGE_SECTION_TYPES or (
            row["section_type"] == "short_answer" and "阅读" in row["title"])
        if shared and type(amount) is int and 0 < amount <= row["count"]:
            row["passages"] = amount
    return result


def _parser(client, text, mode, initial, redact):
    """Ambiguous distribution or relative edits need one translation, never a review loop."""
    if client is None:
        raise ValueError("复杂要求将在组卷时解析。")
    system = ('只将教师要求整理为本卷最终规格，禁止出题。整卷只改指定部分，专项只保留指定题型。'
              '准确处理增减、合计、排序和排除项，重算题量与分值。篇数单列为 passages，count 为小题数。'
              '返回 JSON {"sections":[{"title":"大题名","section_type":"题型","count":3,'
              '"score_each":2,"instruction":"本题型作答要求"}]}，题型限 ' + ",".join(_SECTION_QTYPE))
    payload = {"mode": mode, "brief": text, "sections": replace_text(initial, redact)}
    try:
        return run_json_task(
            client, purpose="paper_spec", max_repairs=0, max_tokens=1600, temperature=0,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            validate=lambda obj: _normalized(obj.get("sections", obj) if isinstance(obj, dict) else obj)).data
    except AITaskError as exc:
        raise ValueError("本次卷面要求未能解析，请直接写出每个大题的题数和每题分数。") from exc


def _change_count(row, count):
    if row["count"] == count:
        return
    row["count"] = count
    # Instructions in installed blueprints can encode the old number of blanks.
    kind = row["section_type"]
    if kind == "cloze":
        row["instruction"] = "先写完整短文，再按本节题量挖空，每空四选一。"
    elif kind == "word_bank":
        row["instruction"] = "词框原词用 | 分隔，每词限用一次，按语境适当变形。"
    elif kind == "task_reading":
        row["instruction"] = "提供完整材料，明确各小题作答形式与词数限制。"
    elif kind == "reading" and count < 4:
        row["instruction"] = "提供完整短文，每题四选一。"
    elif re.search(r"\d+\s*(?:道|题|空|小题)", row["instruction"]):
        row["instruction"] = ""


def _edit_sections(client, text, initial, mode, base, redact, template, bank_only=False, consumed=None):
    """Read literal section/count/score operations, not subject or grammar-point heuristics."""
    rows = [dict(item) for item in initial]
    names = {name: kind for name, kind in _NAMES.items() if not name.isascii()}
    if base == "english":
        names["短文填空"] = "grammar"
        if "短文填空" in text:
            names["无词填空"] = "grammar"
    names.update({row["title"]: row["section_type"] for row in rows})
    labels = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    original = text = unicodedata.normalize("NFKC", text)
    text = _TOPIC.sub(" ", text)
    if base == "english" and "语法三大项" in text and not any(
            k in text for k in ("选词填空", "词汇运用", "段落翻译", "语法填空")):
        text = text.replace("语法三大项", "选词填空5题每题1分，段落翻译10题每题1分，语法填空10题每题1分")
    # 题型简称仅在紧邻题量时展开，避免把“计算速度”“选择合适的词”当作大题。
    short = {k[:-1]: k for k in names if k.endswith("题") and len(k) > 2 and k[:-1] not in names}
    abbreviated = "|".join(map(re.escape, sorted(short, key=len, reverse=True)))
    text = re.sub(rf"({abbreviated})(?=\s*{_COUNT.pattern})", lambda m: short[m[1]], text)
    # Accept either “3道选择题” or “选择题3道”.
    # Move a leading quantity past modifiers, stopping at the first label or clause boundary.
    prefix = rf"({_NUMBER})\s*(道(?:题)?|篇)\s*([^，,。;；、+()：:\n]*?)({labels})"
    text = re.sub(prefix, r"\3\4\1\2", text)
    # Also accept colloquial abbreviated labels with leading quantity (e.g. “6道选择”, “4道填空”, “2道解答”)
    # only when terminated by a section boundary and not inside nested clauses like “(其中1道要求选择并说明理由)”.
    short_prefix = rf"({_NUMBER})\s*(道(?:题)?|篇)\s*([^，,。;；、+()：:\n]*?)({abbreviated})(?=$|[，,。;；、+()：:\s]|和|与|及|再加|另加|每(?:道|小)?题)"
    text = re.sub(short_prefix, lambda m: m[0] if "其中" in m[3] else f"{m[3]}{short[m[4]]}{m[1]}{m[2]}", text)
    # “每题一问”“一题一问”等描述组织形式，不是追加题量。保留原文给命题模型。
    text = re.sub(rf"(?:每|一|1)(?:道|小)?题\s*{_NUMBER}\s*(?:问|个?空)", "按题作答", text)
    matches = list(re.finditer(labels, text))
    only = bool(re.search(r"只(?:出|要|考|做|练|保留|包括)", text))
    custom = mode == "custom" and not template or only
    selected, excluded = [], []
    complex_change = bool(_COMPLEX.search(text))
    total = _TOTAL.search(_SCORE.sub("", text))
    for i, match in enumerate(matches):
        name = match.group()
        kind = names[name]
        tail = text[match.end():matches[i+1].start() if i+1 < len(matches) else None]
        before = text[:match.start()].rstrip()
        # A new type mentioned only in commentary after a complete specification
        # does not add an extra section (e.g. a reading instruction after a Chinese blueprint).
        if selected and not (_COUNT.search(tail) or _SCORE.search(tail) or _PASSAGES.search(tail)):
            if (not any(r["section_type"] == kind for r in rows)
                    and not _NEGATE.search(before) and re.search(r"[。;；]", before)
                    and not re.search(r"(?:加|增加|另出|再出|补充)\s*$", before)):
                continue
        target = next((row for row in rows if row["title"] == name), None)
        if _NEGATE.search(before) or re.match(r"\s*(?:不要|取消|删掉|去掉)(?:$|[，,。;])", tail):
            excluded.extend([target] if target else [row for row in rows if row["section_type"] == kind])
            continue
        if not target:
            same = [row for row in rows if row["section_type"] == kind]
            if len(same) > 1 and custom and _COUNT.search(tail):
                # A generic explicit section does not inherit a named passage or its instructions.
                target = _normalized({"section_type": kind, "count": 1, "title": name})[0]
            else:
                if len(same) > 1:
                    complex_change = True
                target = next(iter(same), None)
        count = _COUNT.search(tail)
        passage = _PASSAGES.search(tail)
        score = _SCORE.search(tail)
        if not score and count and _teacher_number(count[1]) == 1:
            score = re.match(rf"\s*(\d+(?:\.\d+)?|{_NUMBER})\s*分(?!钟)", tail[count.end():])
        if not custom and not (count or score or passage or "增" in before[-2:] or "加" in before[-2:]):
            continue
        if kind == "vocab_dictation" and base != "english":
            kind = "fill"
        if not target:
            default_n = 1 if kind == "writing" else (20 if kind == "vocab_dictation" else 10)
            target = _normalized({"section_type": kind, "count": default_n})[0]
            rows.append(target)
        if passage:
            amount = _teacher_number(passage[1])
            target["passages"] = amount
            if kind == "reading":
                target["instruction"] = "提供完整短文，每题四选一。"
            if kind == "writing":
                _change_count(target, amount)
            elif not count:
                _change_count(target, amount * (4 if kind == "reading" else target["count"]))
        if count:
            n = _teacher_number(count[1])
            if passage and "每篇" in tail[:count.start()]:
                n *= target["passages"]
            _change_count(target, n)
        if kind == "choice" and count:
            detail = re.match(r"\s*\((其中[^()]+)\)", tail[count.end():])
            if detail:
                target["instruction"] = target["instruction"] + detail[1] + "。"
        if score:
            target["score_each"] = float(score[1]) if score[1].isascii() else _teacher_number(score[1])
        elif kind == "writing" and target["score_each"] >= 30:
            near = before[-16:] + tail[:24]
            if re.search(r"微写作|小练笔|片[断段]写作", near) or any(
                int(w) <= 250 for w in re.findall(r"(\d+)\s*字", near)
            ):
                target["score_each"] = 10
        if consumed is not None and name not in consumed:
            consumed.append(name)
        if target not in selected:
            selected.append(target)
    if custom and selected:
        rows = selected
    elif custom and not matches:
        if client is not None and not bank_only:
            complex_change = True
        elif bank_only:
            # 仅用题库且未手写题量时，基于学科通用默认规格自适应推演
            pass
        elif base != "math" or _COUNT.search(text):
            default_kind = "fill" if base in {"english", "math"} else "choice"
            row = next((row for row in rows if row["section_type"] == default_kind), None)
            row = row or _normalized({"section_type": default_kind, "count": 10})[0]
            _change_count(row, 10 if base == "english" else 5)
            rows = [row]
    rows = [row for row in rows if row not in excluded and row["count"]]
    counts = _COUNT.findall(text)
    if len(rows) == 1:
        if len(counts) == 1 and "每篇" not in text:
            _change_count(rows[0], _teacher_number(counts[0]))
        if score := _SCORE.search(text):
            rows[0]["score_each"] = float(score[1]) if score[1].isascii() else _teacher_number(score[1])
    elif counts and not selected:
        complex_change = True
    elif counts and len(counts) < len(selected) and re.search(rf"(?:共|总计|合计)\s*{_NUMBER}\s*(?:题|道)", text):
        complex_change = True
    total_score = int(total[1] or total[2]) if total else None
    if total and sum(row["count"] * row["score_each"] for row in rows) != total_score:
        if bank_only and len(rows) == 1 and not _SCORE.search(text) and not template:
            rows[0]["score_each"] = total_score / rows[0]["count"]
        elif bank_only:
            raise ValueError(f"各大题题量与分值未合计为 {total_score} 分，请核对各大题分值。")
        else:
            complex_change = True
    if complex_change:
        if bank_only:
            raise ValueError("仅用题库无法解析相对题量，请写明各大题的题数。")
        else:
            rows = _parser(client, original, mode, initial, redact)
            rows = [row for row in rows if not any(row["section_type"] == item["section_type"]
                    and (row["title"] == item["title"] or base != "chinese") for item in excluded)]
            if total and round(sum(r["count"] * r["score_each"] for r in rows), 2) != total_score:
                raise ValueError(f"解析出的题量和分值未能合计为 {total_score} 分，请指定各大题分值。")
    return _normalized(rows)


def _math_slots(rows, brief, standard):
    from tutoros.math_exam import _slot
    no = 0
    for row in rows:
        slots = []
        kind = _SECTION_QTYPE[row["section_type"]]
        score = row["score_each"]
        for _ in range(row["count"]):
            no += 1
            if standard:
                slots.append(_slot(no))
            else:
                slot = dict(no=no, kind=kind, score=score, topic="focus", concept=brief)
                if kind == "solution" and score >= 2:
                    slot["part_points"] = [score // 2, score - score // 2]
                slots.append(slot)
        row["slots"] = slots


def _relevant(text, kinds, *, partial=False):
    """Scope mixed teacher notes to the current types without re-reading a blueprint."""
    if not text:
        return ""
    clauses = re.split(r"[，,；;。\n、]+", text)
    kept = []
    for clause in clauses:
        if partial and any(pattern.search(clause) for pattern in (_COUNT, _SCORE, _PASSAGES, _TOTAL)):
            continue
        mentions = {_NAMES[m.group()] for m in _KIND_PATTERN.finditer(clause)}
        if not mentions or mentions <= kinds:
            kept.append(clause.strip())
    return "，".join(filter(None, kept))


_KIND_PATTERN = re.compile("|".join(map(re.escape, sorted((s for s in _NAMES if not s.isascii()),
                                                         key=len, reverse=True))))


def _scoped_rules(rules, kind):
    narrowed = dict(rules, custom_notes=_relevant(rules["custom_notes"], {kind}))
    for key in ("block_overrides", "constitution"):
        narrowed[key] = {k: _relevant(v, {kind}) for k, v in rules.get(key, {}).items() if isinstance(v, str)}
    return narrowed


def resolve_spec(db_path, client, params, redact=None):
    """Return a JSON-safe snapshot. Only a genuinely ambiguous edit uses the client."""
    subject = params.get("subject_id") or "english"
    if db_path is None:
        rules = defaults(resolve_subject(subject))
        name = _card(rules["base_card_id"])["meta"]["name"]
    else:
        rules, name, _ = _load_subject_context(db_path, subject, reference=params.get("pack_ref"))
    base = rules["base_card_id"]
    brief = str(params.get("brief") or "").strip()
    unit = params.get("unit") or {}
    for note in (params.get("scope"), params.get("difficulty"), unit.get("title"), params.get("grade")):
        if note and str(note) not in brief:
            brief = (brief + "\n" + str(note)).strip()
    brief = replace_text(brief, redact)
    mode = params.get("paper_mode") or {"short": "custom", "full": "full"}.get(params.get("math_format"))
    mode = mode or infer_paper_mode(brief)
    rows = rules["exam_blueprint"]
    minutes = params.get("minutes")
    explicit = params.get("sections") if params.get("sections") is not None else params.get("exam_blueprint")
    if params.get("section_type"):
        explicit = [params]
    template = params.get("template")
    if explicit is not None:
        rows = _normalized(explicit)
    elif template:
        presets = assessment(db_path, subject, reference=params.get("pack_ref")).presets
        if template not in presets:
            raise ValueError("组卷模板已更新，请重新选择。")
        preset = presets[template]
        minutes = preset.get("minutes", minutes)
        if isinstance(preset["sections"], list):
            rows = _normalized(preset["sections"])
    elif base == "math" and mode == "custom":
        rows = _normalized([{"type": kind, "count": count, "score": score, "title": label}
                            for kind, count, score, label in (("choice", 3, 3, "选择题"), ("fill", 2, 3, "填空题"),
                                                              ("solution", 1, 6, "解答题"))])
    elif ((rules.get("pack_layout") or {}).get("stage") == "高中"
          or any(_HIGH_SCHOOL_RE.search(str(v)) for v in (params.get("grade") or "", name, brief) if v)) and rows == default_exam_blueprint(base):
        rows = _normalized(default_exam_blueprint(base, stage="高中"))
    consumed = []
    if explicit is None:
        rows = _edit_sections(client, brief, _normalized(rows), mode, base, redact, template,
                              bank_only=params.get("source_mode") == "only", consumed=consumed)
    if params.get("source_mode") == "only" and params.get("total_score"):
        total_score = float(params["total_score"])
        if round(sum(s["count"] * s["score_each"] for s in rows), 2) != total_score:
            raise ValueError(f"各大题题量与分值未合计为 {total_score:g} 分，请核对各大题分值。")
    if base == "math":
        _math_slots(rows, brief, explicit is None and rows == default_exam_blueprint("math"))
    for row in rows:
        if base == "english" and row["section_type"] == "reading":
            row["word_ranges"] = reading_targets(brief)
        if row["section_type"] == "reading" and "passages" not in row:
            prescribed = _PASSAGES.search(row["instruction"])
            row["passages"] = min(row["count"], _teacher_number(prescribed[1]) if prescribed else
                                  max(1, (row["count"] + 3) // 4))

    guidance, methods = {}, {}
    for kind in dict.fromkeys(row["section_type"] for row in rows):
        cards = resolve_cards(db_path, "draft", [_SECTION_QTYPE[kind]], subject_id=subject,
                              reference=params.get("pack_ref"), short=mode == "custom")
        methods[kind] = [{k: item[k] for k in ("id", "version", "package")} for item in cards]
        guidance[kind] = RuleCompiler.section(_scoped_rules(rules, kind), kind, cards)
    if name == subject or not name:
        name = _card(base)["meta"]["name"]
    raw_title = str(params.get("exam_title") or params.get("title") or "").strip()
    if not raw_title or raw_title == "课堂练习":
        grade_label = str(params.get("grade") or "").strip()
        if not grade_label:
            m_grade = re.search(r"[七八九]年级|初[一二三]", brief)
            grade_label = m_grade[0] if m_grade else ""
        unit_title = str(unit.get("title") or "").strip()
        suffix = "试卷" if mode == "full" else "专项练习"
        head = f"{grade_label}{name}" if grade_label and grade_label not in name else name
        title = f"{head} · {unit_title}{suffix}" if unit_title and unit_title not in head else f"{head}{suffix}"
    else:
        title = raw_title
    from tutoros.print_rules import print_profile
    pack_layout = rules.get("pack_layout") or {}
    merged_profile = {**print_profile(base), **_PACK_LAYOUT_OVERRIDES.get(pack_layout.get("preset"), {})}
    spec = dict(print_profile=merged_profile, subject_id=subject, subject_name=name, base_card_id=base, title=title, brief=brief,
                paper_mode=mode, minutes=minutes, sections=rows, guidance=guidance, methods=methods,
                pack_ref=params.get("pack_ref") or rules.get("pack_ref"),
                pack_layout=pack_layout,
                check_switches=rules["check_switches"], total=round(sum(sum(t["score"] for t in s["slots"]) if s.get("slots") else s["count"]*s["score_each"] for s in rows), 2))
    constraints = params.get("bank_constraints") or {}
    grade = str(params.get("grade") or constraints.get("grade") or "")
    if not grade and (match := re.search(r"[七八九789](?:年级[上下]?|[上下])|初[一二三]", brief)):
        grade = match[0]
    term = params.get("semester") or params.get("term") or ""
    if not term and (match := re.search(r"([上下])(?:册|学期)?", grade) or re.search(r"([上下])(?:册|学期)", brief)):
        term = match[1]
    topic = _TOPIC.search(brief)
    spec.update(grade=grade, semester=term, topic=topic[1].strip(" “”。") if topic else "",
                section_labels=consumed, edition=params.get("edition") or params.get("textbook_edition")
                or constraints.get("edition") or "", scope=params.get("scope") or "",
                strict_scope=bool(params.get("strict_scope") or re.search("同步|严格限定", brief)),
                flexible_stock=bool(params.get("source_mode") == "only" and explicit is None and not template
                                    and not any(p.search(brief) for p in (_COUNT, _PASSAGES, _TOTAL))
                                    and not params.get("total_score")))
    return replace_text(spec, redact)


def _describe(section):
    score = f"每题{section['score_each']}分"
    if slots := section.get("slots"):
        scores = [slot["score"] for slot in slots]
        score = f"每题{scores[0]}分" if len(set(scores)) == 1 else "逐题分值 " + "、".join(map(str, scores))
    passages = f"{section['passages']}篇，" if section.get("passages") else ""
    return f"{section['title']}，{passages}{section['count']}题，{score}。" + section.get("instruction", "")


def section_brief(spec, sections):
    """Remove constraints targeting a different named chapter, even of the same internal type."""
    kinds = {s["section_type"] for s in sections}
    partial = any("index" in s and s["count"] != spec["sections"][s["index"]]["count"] for s in sections)
    brief = _relevant(spec["brief"], kinds, partial=partial)
    titles = {s["title"] for s in sections}
    other = set()
    for s in spec["sections"]:
        title = s["title"]
        if title in titles:
            continue
        other.add(title)
        if title.endswith("阅读") and len(title) >= 4:
            other.add(title[:-2])
        if s["section_type"] == "writing":
            other.update(("作文", "写作"))
        if "古诗文" in title:
            other.update(("古诗", "诗名"))
    return "，".join(c for c in brief.split("，") if not any(t and t in c for t in other))


def batch_prompt(spec, sections):
    """Compile only this batch from the frozen snapshot; no DB, cards or default lookup."""
    kinds = dict.fromkeys(section["section_type"] for section in sections)
    lines = dict.fromkeys(line for kind in kinds for line in spec["guidance"][kind].splitlines())
    brief = section_brief(spec, sections)
    return "\n".join(filter(None, (
        *lines, math_slot_guidance(sections) if spec["base_card_id"] == "math" else "", f"本次规格：{spec['subject_name']}，仅生成下列题目。",
        *(_describe(section) for section in sections),
        "教师要求（题量和分值以本次规格为准）：" + brief if brief else "")))


def section_prompt(spec, section):
    return batch_prompt(spec, [section])


def precheck_pack_effect(db_path, subject_id, *, brief="单元综合练习", reference=None, paper_mode="full"):
    """Zero-LLM-call precheck comparing compiled spec with pack vs bare base card."""
    with_pack = resolve_spec(db_path, None, {
        "subject_id": subject_id, "brief": brief, "paper_mode": paper_mode,
        **({"pack_ref": reference} if reference is not None else {}),
    })
    bare = resolve_spec(None, None, {
        "subject_id": with_pack["base_card_id"], "brief": brief, "paper_mode": paper_mode,
    })
    pack_guidance = "\n".join(with_pack["guidance"].values())
    bare_guidance = "\n".join(bare["guidance"].values())
    retained_methods = [m["id"] for items in with_pack["methods"].values() for m in items]
    core_redline = "先解题再命题，条件与材料自足，无图不引图，学生题面不泄露答案。"
    return {
        "subject_id": subject_id,
        "pack_ref": with_pack.get("pack_ref"),
        "stage": (with_pack.get("pack_layout") or {}).get("stage", ""),
        "retained_methods": list(dict.fromkeys(retained_methods)),
        "guidance_delta_chars": len(pack_guidance) - len(bare_guidance),
        "has_delta": (pack_guidance != bare_guidance) or bool(retained_methods) or (with_pack["sections"] != bare["sections"]),
        "blueprint_sections": len(with_pack["sections"]),
        "core_redlines_intact": all(core_redline in g for g in with_pack["guidance"].values()),
    }
