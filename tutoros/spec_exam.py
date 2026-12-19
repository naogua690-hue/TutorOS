"""三层优先级 + 结构化蓝图驱动的全学科组卷执行器（自选专项 1 次调用 / 整卷 2 批 + 至多 1 次缺大题补齐，0 盲审）。"""
from __future__ import annotations

import json
import re
from typing import Literal
from uuid import uuid4

from tutoros.english_stock import FILL_DIRECTIONS, fill_form, inventory, requested_form, stock_ref, take
from tutoros.subject_rules import ENGLISH_TOPICS
from tutoros.ai_task import run_json_task
from tutoros.database import connection
from tutoros.exam_standard import ASSESSMENT_STANDARD_ID
from tutoros.module_export import PASSAGE_BLANK, collapse_duplicate_slot_cues
from tutoros.prep import replace_text
from tutoros.questions import blank_count, save_questions_in_transaction, validate_question
from tutoros.session_prep import _ref, paper_question_view
from tutoros.subject_rules import PRIORITY_IRON_RULE, default_exam_blueprint, read_rules, teaching_guidance
from tutoros.teaching import clean_text
from tutoros.vocabulary import match_vocabulary_from_text
from tutoros.word_bank import bank_words

SLOT_MARKER = re.compile(r"\[\[\s*(\d+)\s*\]\]")
_WORD_BANK_HEADER = re.compile(r"(?im)^[ \t]*(?:词框|Word bank)[ \t]*[:：].*(?:\n|$)")
_FULL_PAPER_HINT = re.compile(r"整卷|全卷|套卷|模拟卷|中考|期[末中]|综合卷")
_CUSTOM_PAPER_HINT = re.compile(
    r"选词填空|段落翻译|词汇运用|语法填空|完形|阅读理解|任务型|写作|作文|专项"
    r"|只[出要考做练]|\d+\s*选\s*\d+|\d+\s*[道题空篇]"
)
_TITLE_PREFIX = re.compile(r"^\s*[一二三四五六七八九十百0-9]+\s*[、.．]\s*")

_SECTION_ALIASES = {
    "reading": "reading",
    "reading_comprehension": "reading",
    "阅读理解": "reading",
    "阅读": "reading",
    "task": "task_reading",
    "task_reading": "task_reading",
    "任务型阅读": "task_reading",
    "cloze": "cloze",
    "完形填空": "cloze",
    "完形": "cloze",
    "word_bank": "word_bank",
    "vocab_bank": "word_bank",
    "vocab_b": "word_bank",
    "选词填空": "word_bank",
    "translation": "translation",
    "chinese_cue": "translation",
    "paragraph_translation": "translation",
    "vocab_a": "translation",
    "段落翻译": "translation",
    "中文提示": "translation",
    "grammar": "grammar",
    "grammar_fill": "grammar",
    "语法填空": "grammar",
    "vocab_dictation": "vocab_dictation",
    "单词默写": "vocab_dictation",
    "词汇默写": "vocab_dictation",
    "默写": "vocab_dictation",
    "writing": "writing",
    "essay": "writing",
    "书面表达": "writing",
    "情境写作": "writing",
    "作文": "writing",
    "choice": "choice",
    "single_choice": "choice",
    "单项选择": "choice",
    "选择题": "choice",
    "单选": "choice",
    "fill": "fill",
    "blank_fill": "fill",
    "填空题": "fill",
    "填空": "fill",
    "short_answer": "short_answer",
    "solution": "short_answer",
    "解答题": "short_answer",
    "解答与材料题": "short_answer",
    "材料分析题": "short_answer",
    "材料题": "short_answer",
    "实验探究题": "short_answer",
    "实验探究与计算题": "short_answer",
    "实验与计算解答题": "short_answer",
    "实验与解答题": "short_answer",
    "计算题": "short_answer",
    "简答题": "short_answer",
    "综合材料题": "short_answer",
    "综合分析题": "short_answer",
    "史料分析题": "short_answer",
    "现代文阅读": "short_answer",
    "古诗文阅读": "short_answer",
    "名著阅读": "short_answer",
}

_SECTION_QTYPE = {
    "reading": "reading",
    "task_reading": "task",
    "cloze": "cloze",
    "word_bank": "fill",
    "translation": "fill",
    "grammar": "fill",
    "vocab_dictation": "fill",
    "writing": "writing",
    "choice": "choice",
    "fill": "fill",
    "short_answer": "solution",
}

_DEFAULT_POINTS = {
    "reading": ["R01.1"],
    "task_reading": ["Q04.1"],
    "cloze": ["Q01.1"],
    "word_bank": ["Q03.1"],
    "translation": ["Q03.1"],
    "grammar": ["Q02.1"],
    "vocab_dictation": ["Q03.1"],
    "writing": ["Q05.1"],
    "choice": ["G01.1"],
    "fill": ["Q02.1"],
    "short_answer": ["Q04.1"],
}

_DEFAULT_DIRECTIONS = {
    "reading": "阅读下列材料，从每题的四个选项中选出最佳答案。",
    "task_reading": "阅读材料，按各小题的要求作答。",
    "cloze": "阅读下面短文，从每题的四个选项中选出最佳答案。",
    "word_bank": "从词框中选词并用其适当形式填空，每词限用一次。",
    "translation": "阅读下面短文，根据括号内的中文提示填写单词的正确形式。",
    "grammar": "阅读下面短文，在空白处填入适当的词，或填入括号中所给词的正确形式。",
    "vocab_dictation": "根据中文提示默写本单元核心词汇。",
    "choice": "从每题所给的四个选项中选出最佳答案。",
    "fill": "根据题目要求在空白处填入正确答案。",
    "short_answer": "阅读下列材料或题目，写出解答与分析过程。",
    "writing": "",
}

_PASSAGE_SECTION_TYPES = frozenset({"reading", "task_reading", "cloze", "word_bank", "translation", "grammar"})


def infer_paper_mode(text: str) -> Literal["full", "custom"]:
    """兼容旧调用未传 paper_mode 时根据要求智能判断整卷或专项。"""
    cleaned = (text or "").strip()
    if _FULL_PAPER_HINT.search(cleaned):
        return "full"
    if _CUSTOM_PAPER_HINT.search(cleaned):
        return "custom"
    return "full"


def _encode(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _normalize_title(title: str) -> str:
    return _TITLE_PREFIX.sub("", (title or "").strip()).strip()


def _canonical_section_type(raw_type: str | None) -> str:
    key = (raw_type or "").strip().casefold()
    if key in _SECTION_ALIASES:
        return _SECTION_ALIASES[key]
    if raw_type and raw_type.strip() in _SECTION_ALIASES:
        return _SECTION_ALIASES[raw_type.strip()]
    return "fill"


def _resolve_section_type(raw_type: str | None, title: str, questions: list[dict], has_word_bank: bool) -> str:
    key = (raw_type or "").strip().casefold()
    if key in _SECTION_ALIASES:
        return _SECTION_ALIASES[key]
    if raw_type and raw_type.strip() in _SECTION_ALIASES:
        return _SECTION_ALIASES[raw_type.strip()]
    if has_word_bank:
        return "word_bank"
    for keyword, mapped in (
        ("选词填空", "word_bank"),
        ("词框", "word_bank"),
        ("段落翻译", "translation"),
        ("中文提示", "translation"),
        ("翻译", "translation"),
        ("语法填空", "grammar"),
        ("完形", "cloze"),
        ("任务型", "task_reading"),
        ("阅读理解", "reading"),
        ("写作", "writing"),
        ("书面表达", "writing"),
        ("作文", "writing"),
        ("单选", "choice"),
        ("单项选择", "choice"),
        ("选择", "choice"),
        ("解答", "short_answer"),
        ("材料分析", "short_answer"),
        ("实验探究", "short_answer"),
        ("计算", "short_answer"),
        ("简答", "short_answer"),
        ("阅读", "short_answer"),
        ("填空", "fill"),
    ):
        if keyword in title:
            return mapped
    first_qtype = (questions[0].get("qtype") or "").strip().lower() if questions else ""
    if first_qtype in _SECTION_ALIASES:
        return _SECTION_ALIASES[first_qtype]
    if questions and any(q.get("options") for q in questions):
        return "choice"
    return "fill"


def _clean_options(raw_options) -> list[str]:
    if not isinstance(raw_options, list):
        return []
    return [re.sub(r"^\s*[A-E][.．、:：)]\s*", "", str(opt)).strip() for opt in raw_options if str(opt).strip()]


def _normalize_answers(raw, options: list[str], qtype: str) -> list[str]:
    answers = raw.get("answers")
    if answers is None and raw.get("key") is not None:
        answers = [raw["key"]]
    if isinstance(answers, str):
        answers = [answers]
    if not isinstance(answers, list):
        answers = []
    cleaned = [str(a).strip() for a in answers if isinstance(a, (str, int, float)) and str(a).strip()]
    if qtype in ("reading", "cloze", "choice") and options:
        letters = [chr(65 + i) for i in range(len(options))]
        normalized = []
        for item in cleaned:
            upper = item.upper()
            if upper in letters:
                normalized.append(upper)
            elif len(upper) >= 2 and upper[0] in letters and upper[1] in ".．、)） ":
                normalized.append(upper[0])
            else:
                matches = [letters[i] for i, opt in enumerate(options) if opt.casefold() == item.casefold()]
                if len(matches) == 1:
                    normalized.append(matches[0])
        if normalized:
            cleaned = list(dict.fromkeys(normalized))
    elif qtype in ("writing", "solution") and not cleaned:
        rubric = raw.get("rubric")
        if isinstance(rubric, list):
            cleaned = [
                f"{r.get('dimension', '评分')} {r['points']:g} 分：{r.get('descriptor', '')}".strip()
                for r in rubric
                if isinstance(r, dict) and type(r.get("points")) in (int, float)
            ]
        steps = raw.get("steps")
        if not cleaned and isinstance(steps, list):
            cleaned = [
                f"{s.get('text', '')}（{s['points']} 分）".strip()
                for s in steps
                if isinstance(s, dict) and str(s.get("text") or "").strip() and type(s.get("points")) in (int, float)
            ]
        if not cleaned and raw.get("sample"):
            cleaned = [str(raw["sample"]).strip()]
        if not cleaned and isinstance(raw.get("samples"), list) and raw["samples"]:
            cleaned = [str(raw["samples"][0]).strip()]
    return cleaned


def _render_passage_blanks(passage: str, questions: list[dict], section_type: str) -> str:
    n_items = len(questions)
    body = passage.strip()
    if SLOT_MARKER.search(body):
        ids = [int(m) for m in SLOT_MARKER.findall(body)]
        if ids != list(range(1, n_items + 1)):
            raise ValueError(f"语篇空位编号应连续为 1～{n_items}，当前为 {ids}。")

        def _replace_marker(match):
            idx = int(match[1])
            cue = str(questions[idx - 1].get("cue") or "").strip()
            if section_type in ("grammar", "translation") and cue:
                space = " " if re.match(r"[A-Za-z]", body[match.end():]) else ""
                return f"({idx}) ____ ({cue}){space}"
            return f"({idx}) ____"

        body = SLOT_MARKER.sub(_replace_marker, body)
        return collapse_duplicate_slot_cues(body)

    matches = list(PASSAGE_BLANK.finditer(body))
    if matches:
        ids = [int(m[1] or m[2]) for m in matches]
        if ids != list(range(1, n_items + 1)):
            raise ValueError(f"语篇空位编号应连续为 1～{n_items}，当前为 {ids}。")
        if section_type in ("grammar", "translation"):
            pieces = []
            cursor = 0
            for idx, m in enumerate(matches):
                pieces.append(body[cursor:m.end()])
                cue = str(questions[idx].get("cue") or "").strip()
                tail = body[m.end():]
                if cue and not re.match(r"\s*[（(]", tail):
                    pieces.append(f" ({cue})")
                cursor = m.end()
            pieces.append(body[cursor:])
            body = "".join(pieces)
        return collapse_duplicate_slot_cues(body)

    plain = list(re.finditer(r"_{2,}", body))
    if len(plain) != n_items:
        raise ValueError(f"语篇空白数量（{len(plain)}）与小题数量（{n_items}）不一致。")
    pieces = []
    cursor = 0
    for idx, m in enumerate(plain, 1):
        pieces.append(body[cursor:m.start()])
        cue = str(questions[idx - 1].get("cue") or "").strip()
        if section_type in ("grammar", "translation") and cue:
            pieces.append(f"({idx}) ____ ({cue})")
        else:
            pieces.append(f"({idx}) ____")
        cursor = m.end()
    pieces.append(body[cursor:])
    return collapse_duplicate_slot_cues("".join(pieces))


def _solution_payload(raw: dict, answers: list[str], score_each: float | None) -> dict:
    from copy import deepcopy
    from tutoros.paper_layout import _scale_math
    payload = deepcopy(raw.get("payload") or {})
    payload.setdefault("schema_version", 1)
    if raw.get("parts"):
        payload["subparts"] = deepcopy(raw["parts"])
    if isinstance(raw.get("rubric"), dict):
        payload["rubric"] = deepcopy(raw["rubric"])
    if not payload.get("rubric") and raw.get("steps"):
        steps = [{"id": f"s{i}", "criterion": s.get("text"), "points": s.get("points")}
                 for i, s in enumerate(raw["steps"], 1) if isinstance(s, dict)]
        if len(steps) != len(raw["steps"]):
            steps = []
        payload["rubric"] = {"max_points": payload.get("points_value", score_each),
                             "methods": [{"name": "参考解答", "steps": steps}]}
    # Only a new, unscored response may inherit the slot's full mark.
    elif (type(score_each) in (int, float) and score_each > 0 and answers
          and not any(k in raw for k in ("payload", "rubric", "steps", "points_value"))
          and not payload.get("subparts")):
        criterion = "；".join(answers)
        payload["rubric"] = {"max_points": score_each, "methods": [{"name": "参考解答", "steps": [
            {"id": "s1", "criterion": criterion, "points": score_each}]}]}
    if score_each:
        _scale_math({"payload": payload}, score_each)
    return payload


def _normalize_group(
    section_type: str,
    raw_group: dict,
    valid_points: dict,
    *,
    subject_id: str = "english",
    score_each: float | None = None,
) -> tuple[list[dict], dict | None]:
    raw_questions = raw_group.get("questions") or raw_group.get("items") or []
    if not raw_questions and any(k in raw_group for k in ("stem", "question", "writing_task")):
        raw_questions = [raw_group]
    if not isinstance(raw_questions, list) or not raw_questions:
        raise ValueError(f"板块缺少题目列表（{section_type}）。")
    qtype = _SECTION_QTYPE[section_type]
    passage_raw = str(raw_group.get("passage") or "").strip()
    is_passage_fill = section_type in ("word_bank", "translation", "grammar")
    needs_passage = section_type in ("reading", "cloze") or is_passage_fill

    task_slots = SLOT_MARKER.findall(passage_raw) if section_type == "task_reading" else []
    if section_type == "task_reading" and (raw_group.get("task_options") or task_slots):
        from tutoros.output_normalizer import task_passage
        passage_raw = task_passage(passage_raw, raw_group.get("task_options"), raw_questions)

    word_bank_list = raw_group.get("word_bank")
    if section_type == "word_bank":
        if not isinstance(word_bank_list, list) or not word_bank_list:
            word_bank_list = bank_words(passage_raw, preserve_case=True)
        if not word_bank_list:
            word_bank_list = [str(q.get("word") or "").strip() for q in raw_questions if str(q.get("word") or "").strip()]
        cleaned_bank = [str(w).strip() for w in word_bank_list if isinstance(w, str) and str(w).strip()]
        if len(cleaned_bank) < len(raw_questions):
            raise ValueError(f"选词填空词框词数（{len(cleaned_bank)}）不能少于空数（{len(raw_questions)}）。")
        if len({w.casefold() for w in cleaned_bank}) != len(cleaned_bank):
            raise ValueError("选词填空词框中存在重复词汇。")
        passage_raw = _WORD_BANK_HEADER.sub("", passage_raw, count=1).strip()
        word_bank_list = cleaned_bank

    if needs_passage and not passage_raw:
        raise ValueError(f"板块（{section_type}）缺少共享语篇。")

    passage_body = ""
    if is_passage_fill or section_type == "cloze":
        passage_body = _render_passage_blanks(passage_raw, raw_questions, section_type)
        if section_type == "word_bank":
            passage_body = "词框：" + " | ".join(word_bank_list) + "\n" + passage_body
    elif passage_raw:
        passage_body = SLOT_MARKER.sub(lambda m: f"({int(m[1])}) ____", passage_raw) if section_type == "task_reading" else passage_raw

    normalized = []
    default_pts = _DEFAULT_POINTS[section_type]
    for idx, raw in enumerate(raw_questions, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"第 {idx} 题结构无效。")
        options = _clean_options(raw.get("options")) if qtype in ("reading", "cloze", "choice") else []
        answers = _normalize_answers(raw, options, qtype)
        if not answers:
            raise ValueError(f"第 {idx} 题缺少参考答案。")
        # normalize_groups supplies task_options even for an embedded pool.
        # Legacy mixed groups without that field retain their original instructions.
        numbered_slot = ("task_options" in raw_group and str(idx) in task_slots
                         and answers[0] in tuple("ABCDE"))
        if is_passage_fill or section_type == "cloze" or numbered_slot:
            stem = f"第{idx}空：____"
        else:
            stem = str(raw.get("stem") or raw.get("question") or "").strip()
            if section_type == "task_reading":
                stem = SLOT_MARKER.sub("____", stem).strip()
                if stem == "____":
                    stem = f"第 {idx} 空：____"
            if not stem and passage_body and section_type == "task_reading":
                stem = f"第 {idx} 空填入正确选项的字母：____"
            if not stem:
                raise ValueError(f"第 {idx} 题题干不能为空。")
            if qtype == "fill" and blank_count(stem) == 0:
                stem = f"{stem} ____"

        raw_points = raw.get("points")
        pts = [p for p in raw_points if p in valid_points] if isinstance(raw_points, list) else []
        if not pts and subject_id == "english":
            pts = [p for p in default_pts if p in valid_points]
        difficulty = raw.get("difficulty")
        difficulty = difficulty if type(difficulty) is int and 1 <= difficulty <= 3 else 2
        explanation = str(raw.get("explanation") or "").strip()
        if qtype == "writing" and not explanation and isinstance(raw.get("samples"), list):
            explanation = "\n\n".join(str(s).strip() for s in raw["samples"] if str(s).strip())
        candidate = {
            "qtype": qtype,
            "stem": stem,
            "options": options,
            "answers": answers,
            "explanation": explanation,
            "difficulty": difficulty,
            "points": pts,
            "no": idx if passage_body else None,
        }
        if qtype == "solution":
            candidate["payload"] = _solution_payload(raw, answers, score_each)
        item = validate_question(candidate, subject_id=subject_id, valid_points=valid_points, allow_unclassified=(subject_id != "english"))
        if section_type == "word_bank":
            root_word = str(raw.get("word") or "").strip().casefold()
            bank_lower = {w.casefold() for w in word_bank_list}
            if root_word and root_word in bank_lower:
                item["answer_roots"] = {a: root_word for a in item["answers"]}
        if qtype in ("reading", "cloze", "choice") and isinstance(raw.get("answer_text"), str):
            item["answer_text"] = raw["answer_text"].strip()
        normalized.append(item)

    passage_meta = {"kind": qtype, "body": passage_body} if passage_body else None
    return normalized, passage_meta


def _parse_chapters_payload(data: dict, valid_points: dict, *, subject_id: str = "english") -> tuple[str, list[dict]]:
    if not isinstance(data, dict):
        raise ValueError("模型输出须为 JSON 对象。")
    raw_chapters = data.get("chapters") or data.get("sections")
    if not isinstance(raw_chapters, list) or not raw_chapters:
        raise ValueError("模型输出缺少 chapters 章节列表。")
    parsed = []
    for ch_idx, raw_ch in enumerate(raw_chapters, 1):
        if not isinstance(raw_ch, dict):
            raise ValueError(f"第 {ch_idx} 章格式无效。")
        title = clean_text(raw_ch.get("title") or f"第 {ch_idx} 部分", "章节名称", 120, True)
        raw_groups = raw_ch.get("groups")
        if not isinstance(raw_groups, list) or not raw_groups:
            raw_groups = [raw_ch]
        first_qs = raw_groups[0].get("questions") or raw_groups[0].get("items") or []
        has_bank = bool(raw_groups[0].get("word_bank") or raw_ch.get("word_bank"))
        section_type = _resolve_section_type(
            raw_ch.get("section_type") or raw_ch.get("type"),
            title,
            first_qs if isinstance(first_qs, list) else [],
            has_bank,
        )
        score_each = raw_ch.get("score_each")
        if score_each is not None:
            try:
                score_each = float(score_each)
            except (TypeError, ValueError):
                score_each = None
            if score_each is not None and score_each <= 0:
                score_each = None
        direction = str(raw_ch.get("student_direction") or "").strip() or _DEFAULT_DIRECTIONS[section_type]
        groups_out = []
        for g in raw_groups:
            if not isinstance(g, dict):
                raise ValueError(f"章节「{title}」包含无效题组。")
            if "word_bank" not in g and raw_ch.get("word_bank"):
                g = {**g, "word_bank": raw_ch["word_bank"]}
            questions, passage_meta = _normalize_group(
                section_type, g, valid_points, subject_id=subject_id, score_each=score_each
            )
            groups_out.append((questions, passage_meta))
        parsed.append({
            "title": title,
            "section_type": section_type,
            "qtype": _SECTION_QTYPE[section_type],
            "student_direction": direction,
            "score_each": score_each,
            "groups": groups_out,
        })
    title = str(data.get("title") or "").strip()
    return title, parsed


def _format_blueprint_lines(sections: list[dict]) -> str:
    lines = []
    for idx, sec in enumerate(sections, 1):
        count = sec["count"]
        score = sec["score_each"]
        subtotal = round(count * score, 2)
        subtotal_str = f"{int(subtotal) if float(subtotal).is_integer() else subtotal}"
        score_str = f"{score:g}" if isinstance(score, (int, float)) else str(score)
        inst = f"：{sec['instruction']}" if sec.get("instruction") else ""
        lines.append(
            f"{idx}. {sec['title']}（section_type={sec['section_type']}，{count} 题 × {score_str} 分 = {subtotal_str} 分）{inst}"
        )
    return "\n".join(lines)


def _spec_prompt_rules(
    mode: Literal["full", "custom", "supplement"],
    part: int | None,
    *,
    subject_name: str,
    target_blueprint: list[dict],
    full_blueprint: list[dict],
    guidance: str,
    has_vocab: bool,
) -> str:
    active_types = {sec["section_type"] for sec in (target_blueprint or full_blueprint)}
    has_passage_sections = bool(active_types & _PASSAGE_SECTION_TYPES) or mode == "custom"
    type_list = "reading|task_reading|cloze|word_bank|translation|grammar|choice|fill|short_answer|writing"
    schema_hint = (
        f'返回顶层 JSON：{{"title":"试卷标题","chapters":[{{"title":"大题标题","section_type":"{type_list}",'
        '"student_direction":"作答说明","score_each":1,'
        '"groups":[{"passage":"共享语篇/阅读材料（独立题留空）","word_bank":["仅选词填空填词框原词，词数>=空数"],'
        '"questions":[{"stem":"题干（语篇填空可简写为空）","options":["A项","B项","C项","D项"],'
        '"answers":["正确答案或A-D字母"],"cue":"语法填空给词原形或段落翻译中文提示","word":"选词填空对应词框原词","explanation":"简明解析","difficulty":2}]}]}]}。'
    )
    vocab_rule = (
        "若输入中包含「优先词池」，请优先从中选用核心词汇命题；"
        if has_vocab else ""
    )
    format_parts = []
    if has_passage_sections:
        format_parts.append(
            "语篇设空题型规则（语篇设空统一用 [[1]]、[[2]]… 连续编号，并在 questions 按顺序提供对应项）："
            "1) 选词填空（word_bank）：提供 word_bank 数组（词数 >= 空数，按本卷蓝图或老师明确指定的题量出题），passage 放 [[1]]..[[N]]，每题 word 写词框原词，answers 写正确词形；"
            "2) 段落翻译（translation）：以一段连贯短文形式设空，每题 cue 写括号内中文提示，answers 写英文答案；"
            "3) 语法填空（grammar）：完整短文放 [[1]]..[[N]]，给词空 cue 写英文原形，无提示空 cue 留空串；"
            "4) 阅读理解（reading）/ 任务型阅读（task_reading）/ 完形填空（cloze）：提供完整共享语篇 passage；阅读/完形每题 4 个不重复选项，answers 给 A-D。"
        )
    format_parts.append(
        "通用题型规则："
        "choice（选择题）每题 4 个不重复选项、answers 给 A-D；"
        "fill（填空题）在 stem 中用 ____ 标出空位，answers 给可接受答案数组；"
        "short_answer（解答与材料题）在 stem 写明完整材料与设问（多个材料题可分组放 passage 或直接放 stem），answers 给参考答案与采分点，explanation 给完整解析；"
        "writing（书面表达）在 stem 写明情境、要点与字数要求，answers 给分项评分标准，explanation 附参考范文。"
    )
    format_rules = "\n".join(format_parts)

    bp_text = _format_blueprint_lines(target_blueprint) if target_blueprint else "（无预设大题，按本卷具体要求设计）"
    if mode == "custom":
        ref_text = _format_blueprint_lines(full_blueprint) if full_blueprint else ""
        mode_rule = (
            f"【自选专项模式（paper_mode=custom）· 学科：{subject_name}】"
            "严格只出老师「本卷具体要求」指定的题型、题量与章节，"
            "绝不擅自扩充为整卷，也不添加老师未要求的其他大题。"
            + (f"\n本学科常规题型参考（仅作格式参考，严禁未要求时补齐整卷）：\n{ref_text}" if ref_text else "")
        )
    elif mode == "supplement":
        mode_rule = (
            f"【完整套卷 · 缺失大题定向补齐 · 学科：{subject_name}】"
            "只生成下面列出的缺失大题，严格按指定 section_type、题量与分值补齐，不要重复已生成的其他大题：\n"
            + bp_text
        )
    elif part == 1:
        mode_rule = (
            f"【完整套卷 · 第 1 批（前半卷）· 学科：{subject_name}】"
            "严格按以下本批蓝图依次生成全部大题（若老师「本卷具体要求」明确修改某项题型、题量或增删，以第一优先级无条件覆盖）：\n"
            + bp_text
            + "\n切勿在本批输出后半卷的大题。"
        )
    elif part == 2:
        mode_rule = (
            f"【完整套卷 · 第 2 批（后半卷）· 学科：{subject_name}】"
            "严格按以下本批蓝图依次生成全部大题（若老师「本卷具体要求」明确修改某项题型、题量或增删，以第一优先级无条件覆盖）：\n"
            + bp_text
        )
    else:
        mode_rule = (
            f"【完整套卷 · 学科：{subject_name}】"
            "严格按以下蓝图依次生成全部大题（若老师「本卷具体要求」明确修改某项题型、题量或增删，以第一优先级无条件覆盖）：\n"
            + bp_text
        )
    return "\n".join([PRIORITY_IRON_RULE, guidance, mode_rule, vocab_rule, format_rules, schema_hint])


def _apply_brief_exclusions(blueprint: list[dict], brief: str) -> list[dict]:
    if not brief:
        return list(blueprint)
    kept = []
    for sec in blueprint:
        title = sec["title"]
        if re.search(rf"(?:不要|不含|去掉|删去|取消|免去)[^。；，\n]{{0,12}}{re.escape(title)}", brief):
            continue
        kept.append(sec)
    return kept or list(blueprint)


def _match_chapter_to_blueprint(expected_bp: list[dict], parsed: list[dict]) -> tuple[list[int | None], list[dict]]:
    """Match parsed chapters to expected blueprint sections by normalized title first, then canonical type."""
    assignments: list[int | None] = [None] * len(parsed)
    used_bp: set[int] = set()

    # Pass 1: title match
    for ch_idx, ch in enumerate(parsed):
        ch_title = _normalize_title(ch["title"])
        for bp_idx, bp in enumerate(expected_bp):
            if bp_idx in used_bp:
                continue
            bp_title = _normalize_title(bp["title"])
            if ch_title and bp_title and (ch_title == bp_title or bp_title in ch_title or ch_title in bp_title):
                assignments[ch_idx] = bp_idx
                used_bp.add(bp_idx)
                break

    # Pass 2: canonical section_type match
    for ch_idx, ch in enumerate(parsed):
        if assignments[ch_idx] is not None:
            continue
        ch_type = _canonical_section_type(ch["section_type"])
        for bp_idx, bp in enumerate(expected_bp):
            if bp_idx in used_bp:
                continue
            if _canonical_section_type(bp["section_type"]) == ch_type:
                assignments[ch_idx] = bp_idx
                used_bp.add(bp_idx)
                break

    missing = [bp for idx, bp in enumerate(expected_bp) if idx not in used_bp]
    return assignments, missing


def _finalize_full_chapters(expected_bp: list[dict], parsed: list[dict], assignments: list[int | None]) -> list[dict]:
    indexed = []
    for ch_idx, ch in enumerate(parsed):
        bp_idx = assignments[ch_idx]
        if bp_idx is not None and ch.get("score_each") is None:
            ch = {**ch, "score_each": expected_bp[bp_idx]["score_each"]}
        order_key = (bp_idx if bp_idx is not None else len(expected_bp) + ch_idx, ch_idx)
        indexed.append((order_key, ch))
    indexed.sort(key=lambda item: item[0])
    return [ch for _, ch in indexed]


def _load_subject_context(db_path, subject_id: str, *, reference=None) -> tuple[dict, str, dict]:
    from backend.app.services.subject_specs import SUBJECTS, _card
    from tutoros.questions import _subject_points
    from tutoros.subjects import ensure_subject

    resolved_id = (subject_id or "english").strip() or "english"
    with connection(db_path) as conn:
        row = conn.execute("SELECT id, name FROM subjects WHERE id=?", (resolved_id,)).fetchone()
        if row is None and resolved_id in SUBJECTS:
            conn.execute("BEGIN IMMEDIATE")
            label = _card(resolved_id)["meta"]["name"]
            ensure_subject(conn, label, subject_id=resolved_id, enable_english=(resolved_id == "english"))
            row = conn.execute("SELECT id, name FROM subjects WHERE id=?", (resolved_id,)).fetchone()
    rules_data = read_rules(db_path, resolved_id, reference=reference)
    subject_name = row["name"] if row else _card(rules_data["base_card_id"])["meta"]["name"]
    with connection(db_path) as conn:
        valid_points = _subject_points(conn, resolved_id)
    return rules_data, subject_name, valid_points


def _save_parsed_chapters(
    db_path,
    client,
    parsed_chapters: list[dict],
    *,
    subject_id: str = "english",
) -> tuple[list[dict], dict[int, dict]]:
    budget = getattr(client, "exam_budget", None)
    scope = str(budget.root) if budget is not None else uuid4().hex
    model_name = getattr(getattr(client, "settings", None), "model", "")
    saved_chapters = []
    by_id = {}
    used_ids: dict[str, int] = {}

    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ch_idx, ch in enumerate(parsed_chapters):
            qtype = ch["qtype"]
            section_type = ch["section_type"]
            base_id = section_type
            count_id = used_ids.get(base_id, 0) + 1
            used_ids[base_id] = count_id
            block_id = base_id if count_id == 1 else f"{base_id}_{count_id}"

            saved_questions = []
            passage_slots = []
            for g_idx, (questions, passage_meta) in enumerate(ch["groups"]):
                stock = all("id" in q for q in questions)
                if stock:
                    ids = [q["id"] for q in questions]
                else:
                    fp_scope = f"{scope}:{ch_idx}:{g_idx}:{uuid4().hex[:8]}"
                    rows = [
                        {
                            **q,
                            "verify_info": {
                                "origin": "paper_candidate",
                                "paper_scope": scope,
                                "model": model_name,
                                **{k: q[k] for k in ("answer_text", "answer_roots") if q.get(k)},
                            },
                        }
                        for q in questions
                    ]
                    res = save_questions_in_transaction(
                        conn, rows, passage=passage_meta, source_kind="ai_original",
                        trust="unverified", fingerprint_scope=fp_scope,
                        subject_id=subject_id, allow_unclassified=(subject_id != "english"),
                    )
                    ids = res["ids"]
                group_saved = []
                for qid in ids:
                    row = conn.execute(
                        """SELECT q.*, p.body AS passage_body FROM questions q
                           LEFT JOIN passages p ON p.id=q.passage_id WHERE q.id=?""",
                        (qid,),
                    ).fetchone()
                    q_dict = {
                        "id": row["id"], "material_id": row["material_id"], "passage_id": row["passage_id"],
                        "no": row["no"], "qtype": row["qtype"], "stem": row["stem"],
                        "options": json.loads(row["options"]), "answers": json.loads(row["answers"]),
                        "explanation": row["explanation"], "difficulty": row["difficulty"],
                        "source_kind": row["source_kind"], "trust": row["trust"],
                        "verify_info": json.loads(row["verify_info"]) if row["verify_info"] else {},
                        "error_tags": json.loads(row["error_tags"]) if row["error_tags"] else {},
                        "revision": row["revision"], "passage_body": row["passage_body"],
                        "payload": json.loads(row["payload"]) if row["payload"] else None,
                        "points": [r[0] for r in conn.execute("SELECT point_id FROM question_points WHERE question_id=?", (qid,))],
                    }
                    q_view = paper_question_view(q_dict, {})
                    if stock:
                        q_view["english_stock"] = True
                    by_id[q_view["id"]] = q_view
                    group_saved.append(q_view)
                    saved_questions.append(q_view)
                if passage_meta and group_saved:
                    passage_slots.append({
                        "passage_slot": len(passage_slots),
                        "passage_id": group_saved[0]["passage_id"],
                        "count": len(group_saved),
                        "actual_items": len(group_saved),
                        "theme": "",
                    })

            item_mode = "word_bank" if section_type == "word_bank" else ("chinese_cue" if section_type == "translation" else "")
            pts = list(dict.fromkeys(p for q in saved_questions for p in q["points"]))
            if not pts and subject_id == "english":
                pts = _DEFAULT_POINTS[section_type]
            block = {
                "id": block_id,
                "type": "题库",
                "title": ch["title"],
                "qtypes": [qtype],
                "points": pts,
                "count": len(saved_questions),
                "actual_items": len(saved_questions),
                "passage_count": len(passage_slots),
                "actual_passages": len(passage_slots),
                "item_mode": item_mode,
                "student_direction": ch["student_direction"],
                "questions": [stock_ref(q) if q.get("english_stock") else _ref(q) for q in saved_questions],
            }
            if ch["score_each"] is not None:
                block["score_each"] = ch["score_each"]
            if section_type == "reading" and passage_slots:
                block["reading_slots"] = passage_slots
            saved_chapters.append({
                "title": ch["title"],
                "methods": ["A06", "A07"] if subject_id == "english" else [],
                "blocks": [block],
            })
    return saved_chapters, by_id


def build_spec_exam(db_path, client, params, progress, redact) -> dict:
    """按三层优先级与学科结构化蓝图生成试卷：custom=1次调用，full=2批+至多1次缺大题补齐，0盲审。"""
    from tutoros.free_prep import require_free_export_ready
    from tutoros.free_student_paper import actual_score

    paper_mode: Literal["full", "custom"] = params.get("paper_mode") or "full"
    subject_id = str(params.get("subject_id") or "english").strip() or "english"
    brief = clean_text(params.get("brief"), "教学要求", 6000, True)
    exam_title = str(params.get("exam_title") or "").strip()
    scope = str(params.get("scope") or "").strip()
    difficulty = str(params.get("difficulty") or "").strip()

    rules_data, subject_name, valid_points = _load_subject_context(db_path, subject_id)
    base_card_id = rules_data["base_card_id"]
    full_blueprint = rules_data.get("exam_blueprint") or default_exam_blueprint(base_card_id)
    effective_bp = _apply_brief_exclusions(full_blueprint, brief)

    vocab_pool = match_vocabulary_from_text(exam_title, scope, brief) if base_card_id == "english" else {"unit_codes": [], "words": []}
    preview = subject_id == "english" and params.get("preview_first")
    kinds = [s["section_type"] for s in effective_bp] if paper_mode == "full" else [
        s["section_type"] for s in full_blueprint if s["title"] in brief] or ["choice", "fill"]
    guidance = "" if preview and paper_mode == "full" else teaching_guidance(db_path, subject_id, kinds)

    base_payload = {
        "学科": subject_name,
        "卷型": "自选专项 (custom)" if paper_mode == "custom" else "完整套卷 (full)",
        "本卷具体要求": brief,
    }
    if exam_title:
        base_payload["试卷标题"] = exam_title
    if scope:
        base_payload["年级与范围"] = scope
    if difficulty:
        base_payload["难度"] = difficulty
    if vocab_pool["words"]:
        base_payload["优先词池"] = {
            "单元": vocab_pool["unit_codes"],
            "词汇": [f"{w['en']}（{w['cn']}）" for w in vocab_pool["words"][:160]],
        }

    def _validate(data):
        return _parse_chapters_payload(data, valid_points, subject_id=subject_id)

    targets = effective_bp if preview and paper_mode == "full" else []
    if preview and paper_mode == "custom":
        from tutoros.free_short import short_practice_spec
        short = short_practice_spec(brief)
        if not short:
            from tutoros.free_prep import _outline_points
            if any("." in k for k in _outline_points(brief, {}, [])):
                short = short_practice_spec(brief + " 独立填空题")
        if isinstance(short, tuple):
            count, kind, _ = short
            targets = [dict(title="填空题" if kind == "fill" else "选择题", section_type=kind,
                            count=count, score_each=1, instruction=brief)]
    if targets:
        llm_title = exam_title
        parsed = _complete_english(db_path, client, params, targets, base_payload, vocab_pool,
                                   valid_points, progress, redact)
    elif paper_mode == "custom":
        progress(f"正在按要求直出{subject_name}专项试卷…")
        system_prompt = _spec_prompt_rules(
            "custom",
            None,
            subject_name=subject_name,
            target_blueprint=[],
            full_blueprint=full_blueprint,
            guidance=guidance,
            has_vocab=bool(vocab_pool["words"]),
        )
        llm_title, parsed = run_json_task(
            client,
            purpose="free_exam_custom",
            max_repairs=0,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": _encode(replace_text(base_payload, redact))},
            ],
            validate=_validate,
        ).data
    else:
        if len(effective_bp) >= 2:
            mid = len(effective_bp) // 2
            part1_bp = effective_bp[:mid]
            part2_bp = effective_bp[mid:]
            p1_names = " / ".join(s["title"] for s in part1_bp)
            progress(f"正在生成{subject_name}整卷前半部分（{p1_names}）…")
            system_p1 = _spec_prompt_rules(
                "full",
                1,
                subject_name=subject_name,
                target_blueprint=part1_bp,
                full_blueprint=effective_bp,
                guidance=guidance,
                has_vocab=bool(vocab_pool["words"]),
            )
            payload_p1 = {**base_payload, "本批目标蓝图": part1_bp}
            title_p1, parsed_p1 = run_json_task(
                client,
                purpose="free_exam_full_part1",
                max_repairs=0,
                messages=[
                    {"role": "system", "content": system_p1},
                    {"role": "user", "content": _encode(replace_text(payload_p1, redact))},
                ],
                validate=_validate,
            ).data

            p2_names = " / ".join(s["title"] for s in part2_bp)
            progress(f"正在生成{subject_name}整卷后半部分（{p2_names}）…")
            system_p2 = _spec_prompt_rules(
                "full",
                2,
                subject_name=subject_name,
                target_blueprint=part2_bp,
                full_blueprint=effective_bp,
                guidance=guidance,
                has_vocab=bool(vocab_pool["words"]),
            )
            payload_p2 = {**base_payload, "本批目标蓝图": part2_bp}
            title_p2, parsed_p2 = run_json_task(
                client,
                purpose="free_exam_full_part2",
                max_repairs=0,
                messages=[
                    {"role": "system", "content": system_p2},
                    {"role": "user", "content": _encode(replace_text(payload_p2, redact))},
                ],
                validate=_validate,
            ).data
            llm_title = title_p1 or title_p2
            parsed = [*parsed_p1, *parsed_p2]
        else:
            progress(f"正在按蓝图生成{subject_name}整卷…")
            system_p1 = _spec_prompt_rules(
                "full",
                None,
                subject_name=subject_name,
                target_blueprint=effective_bp,
                full_blueprint=effective_bp,
                guidance=guidance,
                has_vocab=bool(vocab_pool["words"]),
            )
            payload_p1 = {**base_payload, "本批目标蓝图": effective_bp}
            llm_title, parsed = run_json_task(
                client,
                purpose="free_exam_full_part1",
                max_repairs=0,
                messages=[
                    {"role": "system", "content": system_p1},
                    {"role": "user", "content": _encode(replace_text(payload_p1, redact))},
                ],
                validate=_validate,
            ).data

        assignments, missing_bp = _match_chapter_to_blueprint(effective_bp, parsed)
        budget = getattr(client, "exam_budget", None)
        if missing_bp and (budget is None or budget.remaining() > 0):
            missing_names = " / ".join(s["title"] for s in missing_bp)
            progress(f"检测到缺少大题（{missing_names}），正在定向补齐…")
            system_sup = _spec_prompt_rules(
                "supplement",
                None,
                subject_name=subject_name,
                target_blueprint=missing_bp,
                full_blueprint=effective_bp,
                guidance=guidance,
                has_vocab=bool(vocab_pool["words"]),
            )
            payload_sup = {
                **base_payload,
                "已生成大题": [ch["title"] for ch in parsed],
                "待补齐缺失大题蓝图": missing_bp,
            }
            _, parsed_sup = run_json_task(
                client,
                purpose="free_exam_full_supplement",
                max_repairs=0,
                messages=[
                    {"role": "system", "content": system_sup},
                    {"role": "user", "content": _encode(replace_text(payload_sup, redact))},
                ],
                validate=_validate,
            ).data
            parsed = [*parsed, *parsed_sup]
            assignments, _ = _match_chapter_to_blueprint(effective_bp, parsed)
        parsed = _finalize_full_chapters(effective_bp, parsed, assignments)

    chapters, by_id = _save_parsed_chapters(db_path, client, parsed, subject_id=subject_id)
    final_title = exam_title or llm_title or f"{subject_name}{'专项练习' if paper_mode == 'custom' else '综合试卷'}"
    material = {
        "title": final_title,
        "kind": "试卷",
        "subject_id": subject_id,
        "paper_mode": paper_mode,
        "enable_blind_review": False,
        "matched_vocab_units": vocab_pool["unit_codes"],
        "assessment_standard": ASSESSMENT_STANDARD_ID,
        "exam_spec": {
            "paper_mode": paper_mode,
            "subject_id": subject_id,
            "sections": [
                {
                    "id": block["id"],
                    "title": block["title"],
                    "qtypes": block["qtypes"],
                    "count": block["count"],
                    "passage_count": block["passage_count"],
                }
                for ch in chapters
                for block in ch["blocks"]
            ],
        },
        "chapters": chapters,
        "warnings": [],
        "reviews": [],
        "selections": [],
    }
    if any("score_each" in block for ch in chapters for block in ch["blocks"]):
        total = actual_score(material)
        material["scored_total"] = total
        material["total_score"] = sum(t["count"] * t["score_each"] for t in targets) if targets else total
    if targets:
        for section, target in zip(material["exam_spec"]["sections"], targets, strict=True):
            section["count"] = target["count"]
    require_free_export_ready(material, by_id=by_id, audience="student")
    require_free_export_ready(material, by_id=by_id, audience="teacher")
    return material


def _complete_english(db, client, params, targets, payload, vocab, points, progress, redact):
    """每个共享材料独立补齐，已有库题只引用原版本。"""
    brief = f'{params.get("exam_title", "")} {params["brief"]}'
    pool = inventory(db, params.get("students", []), brief, vocab, points,
                     specialty=params.get("paper_mode") == "custom")
    used, chapters = set(), []
    rules = {}
    topic = 0
    for target in targets:
        kind, count = target["section_type"], target["count"]
        qtype = _SECTION_QTYPE[kind]
        chapter = {**target, "qtype": qtype, "groups": [], "student_direction": _DEFAULT_DIRECTIONS[kind]}
        chapters.append(chapter)
        form = requested_form(brief) if kind == "fill" else None
        reading = kind == "reading" and re.search(r"4\s*篇|四篇|A[-–—]D", target.get("instruction", ""))
        sizes = [count // 4 + int(i >= 4-count % 4) for i in range(4)] if reading and count >= 4 else [count]
        for index, size in enumerate(sizes):
            label = chr(65+index) + "篇" if reading else ""
            theme = ENGLISH_TOPICS[topic % len(ENGLISH_TOPICS)]
            topic += 1
            left = size
            if kind in ("reading", "task_reading", "cloze", "choice", "fill"):
                while left:
                    group = take(pool, qtype, left, used, exact=kind not in ("choice", "fill"), form=form)
                    if not group:
                        break
                    if kind == "fill":
                        form = fill_form(group[0]["stem"])
                        chapter["student_direction"] = FILL_DIRECTIONS[form]
                    passage = {"body": group[0]["passage_body"]} if group[0]["passage_id"] else None
                    chapter["groups"].append((group, passage))
                    left -= len(group)
            if not left:
                continue
            keep_direction = bool(form and chapter["groups"])
            progress(f"{target['title']}{label}还需 {left} 题")
            if kind not in rules:
                rules[kind] = teaching_guidance(db, "english", [kind])
            guidance = rules[kind]
            issue = ""
            for _ in range(2):
                instruction = target.get("instruction", "")
                if reading:
                    instruction += f" 本次只补阅读{label}一篇，按该档篇幅和难度。"
                if form:
                    instruction += " 保持全组同一作答形式：" + FILL_DIRECTIONS[form]
                gap = {**target, "count": left, "instruction": instruction}
                prompt = _spec_prompt_rules("supplement", None, subject_name="英语",
                    target_blueprint=[gap], full_blueprint=[gap], guidance=guidance,
                    has_vocab=bool(vocab["words"]))
                request = {**payload, "本次仅补": gap, "建议独立题材": theme,
                           "执行范围": "仅按本次缺口数量返回一个章节，不要重出已有部分。"}
                if issue:
                    request["上次缺口原因"] = issue
                if kind in ("choice", "fill"):
                    request.pop("建议独立题材")
                if "优先词池" in request:
                    words = request["优先词池"]["词汇"]
                    start = ((topic-1)*16) % len(words)
                    request["优先词池"] = {**request["优先词池"], "词汇": (words+words)[start:start+20]}
                raw = run_json_task(client, purpose="free_exam_custom" if params.get("paper_mode") == "custom"
                                    else "free_exam_full_supplement", max_repairs=0,
                                    messages=[{"role":"system", "content":prompt},
                                              {"role":"user", "content":_encode(replace_text(request, redact))}],
                                    validate=lambda data: data).data
                returned = raw.get("chapters") if isinstance(raw, dict) else None
                if isinstance(returned, dict):
                    returned = [returned]
                issue = "模型未返回指定题型的完整题组。"
                for ch in returned if isinstance(returned, list) else []:
                    if not isinstance(ch, dict) or not isinstance(ch.get("section_type", kind), str) or _canonical_section_type(ch.get("section_type") or kind) != kind:
                        continue
                    groups = ch.get("groups") or [ch]
                    for g in groups if isinstance(groups, list) else [groups]:
                        if not isinstance(g, dict) or not left:
                            continue
                        if "word_bank" in ch and "word_bank" not in g:
                            g = {**g, "word_bank":ch["word_bank"]}
                        if kind in ("choice", "fill") and not g.get("passage"):
                            rows = g.get("questions") or g.get("items") or [g]
                            parts = [{"questions":[q]} for q in (rows if isinstance(rows, list) else [rows])]
                        else:
                            parts = [g]
                        for part in parts:
                            if not left:
                                break
                            try:
                                items, meta = _normalize_group(kind, part, points, subject_id="english",
                                                               score_each=target["score_each"])
                            except ValueError as exc:
                                issue = str(exc)[:180]
                                continue
                            if len(items) > left or (kind in _PASSAGE_SECTION_TYPES and
                                                     (not meta or len(items) != left)):
                                issue = f"需完整材料和 {left} 题，收到 {len(items)} 题。" if meta else "缺少完整的共享材料。"
                                continue
                            key = (meta["body"] if meta else items[0]["stem"]).strip().casefold()
                            if key in used:
                                issue = "题干或原文与本卷已有内容重复，请换用新材料。"
                                continue
                            used.add(key)
                            chapter["groups"].append((items, meta))
                            left -= len(items)
                            issue = f"本组还缺 {left} 题，请仅补缺口。"
                            if ch.get("student_direction") and len(sizes) == 1 and not keep_direction:
                                chapter["student_direction"] = ch["student_direction"]
                if not left:
                    break
                budget = getattr(client, "exam_budget", None)
                if budget and not budget.remaining():
                    break
            if left:
                raise ValueError(f"{target['title']}{label}仍缺 {left} 题。{issue}可将这个板块单独生成，核对题量和材料。")
    return chapters
