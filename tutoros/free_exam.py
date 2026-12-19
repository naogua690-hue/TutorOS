"""初中英语整卷的规格、局部编排和实题验收。"""
from copy import deepcopy
from itertools import combinations, groupby
import json
import re
from unicodedata import normalize as unicode_normalize

from tutoros.subject_rules import teaching_guidance
from tutoros.ai_task import AITaskError, question_payload, run_json_task
from tutoros.exam_standard import ASSESSMENT_STANDARD_ID, BLIND_STANDARD, EXAM_STANDARD
from tutoros.llm import LLMError, PRO_MODEL
from tutoros.prompts.objective_review import OBJECTIVE_AUTHOR_RULE, OBJECTIVE_REVIEW_PROTOCOL
from tutoros.questions import blank_count, normalize, validate_question
from tutoros.qgen import verification_models
from tutoros.teaching import clean_text
from tutoros.teaching_methods import skill_prompt, stage_context
from tutoros.word_bank import bank_words, uses_word_bank


SECTIONS = (
    ("reading", "阅读理解", "reading", 4, 15, 2, ("R01.1", "R01.2", "R01.3", "R01.4"),
     r"(?<!任务型)阅读理解|阅读选择|reading(?:.?comprehension|.?mcq)?", "完整阅读，每题四选一。四篇由易至难，至少有跨句推断和主旨或结构题。"),
    ("task", "任务型阅读", "task", 1, 5, 2, ("Q04.1", "Q04.2"),
     r"任务型(?:阅读|短答)?|阅读任务|task(?:.?based.?reading|.?reading)?", "同一份完整材料。含至少一道基于材料举证的开放短答，教师给可接受答案、证据和部分给分边界。"),
    ("cloze", "完形填空", "cloze", 1, 15, 1, ("Q01.1", "Q01.2", "Q01.3"),
     r"完形(?:填空)?|cloze", "同一篇完整语篇；正文用 (1) ____ 依次挖空，每空四选一，由易至难。"),
    ("vocab_a", "词汇运用 A", "fill", 0, 5, 1, ("Q03.1", "Q03.2", "Q03.3"),
     r"词汇(?:运用|填空)?\s*A\b|中文提示|vocab(?:ulary)?[ _-]?a\b", "每题一个空，句中有中文词义提示，学生按语境写出正确词形。"),
    ("vocab_b", "词汇运用 B", "fill", 1, 10, 1, ("Q03.1", "Q03.2", "Q03.3"),
     r"词汇(?:运用|填空)?\s*B\b|词框选词|vocab(?:ulary)?[ _-]?b\b", "完整语篇。首行写词框：单词用 | 分隔，词数与空数一致，各用一次，可按需要变形。正文用 (1) ____ 依次挖空。"),
    ("grammar", "语法填空", "fill", 1, 10, 1, ("Q02.1", "Q02.2"),
     r"语法填空|grammar(?:.?gap|.?fill(?:ing)?|.?cloze)?", "完整语篇，正文用 (1) ____ 依次挖空，混合无提示空与英文括号给词空。"),
    ("writing", "情境写作", "writing", 0, 1, 20, ("Q05.1", "Q05.2", "Q05.3", "Q05.4"),
     r"情境写作|书面表达|作文|应用文写作|^写作$|writing", "写清写作目的、对象、要点和词数。参考答案给分档及各档可观察表现、总分和字数边界，并附可评分的参考作答。"),
)
NUM = r"(\d{1,3}|[一二两三四五六七八九十]{1,3})"
WHOLE_PAPER = r"(?:整卷|全卷|期[末中]\s*(?:(?:英语|综合|练习|考试|测试|复习|训练)\s*)*试?卷|模拟卷|考卷)"
COMPACT_PAPER_SCORE = re.compile(
    rf"(?<!\d)(?P<before>\d{{1,4}}\s*分)\s*(?:的\s*)?(?={WHOLE_PAPER})"
    rf"|{WHOLE_PAPER}\s*[,，:：]?\s*(?P<after>\d{{1,4}}\s*分)(?=\s*(?:$|[，,。；;\n]))"
)
DIRECTIONS = {
    "reading": "阅读下列材料，从每题的四个选项中选出最佳答案。",
    "cloze": "阅读下面短文，从每题的四个选项中选出最佳答案。",
    "task": "阅读材料，按各小题的要求作答。",
    "vocab_a": "根据句意和中文提示，用适当的词形填空。每空限填一个英文单词。",
    "vocab_b": "从词框中选词并用其适当形式填空，每词限用一次。",
    "grammar": "阅读短文。无括号的空填一个适当的词，有括号的空填所给词的正确形式。",
}
READING_WORDS = ((130, 210), (210, 300), (230, 320), (250, 350))
SLOT_MARKER = re.compile(r"\[\[\s*(\d+)\s*\]\]")
THEME_SECTIONS = {"阅读": "reading", "阅读理解": "reading", "任务型阅读": "task",
                  "完形": "cloze", "完形填空": "cloze", "语法填空": "grammar",
                  "作文": "writing", "情境写作": "writing", "写作": "writing", "书面表达": "writing"}
READING_LABEL = r"(?:阅读(?:理解)?\s*)?[A-Da-dＡ-Ｄａ-ｄ]\s*篇"
THEME_LABEL = READING_LABEL + "|" + "|".join(sorted(THEME_SECTIONS, key=len, reverse=True))
THEME_CLAUSE = re.compile(rf"(?P<parts>(?:{THEME_LABEL})(?:\s*(?:和|与|及|、)\s*(?:{THEME_LABEL}))*)"
                          r"\s*(?:都|均|也)?\s*(?:最好\s*(?:是|跟|用|写)|希望\s*(?:是|用|写)|围绕|用|以|给|(?:就)?写(?=\s*(?:[给向封]|一封|一篇|邮件|短文|留言|回信|报道|日记)))"
                          r"\s*[「“]?(?P<theme>[^。，,；;！？\n」”]{2,70}"
                          r"(?:[，,]\s*(?:或者|或是|也可以)\s*[^。，,；;！？\n」”]{1,50})*)")
EMAIL_TASK = re.compile(
    r"(?:写|回复)\s*(?:(?:给|向)[^\r\n。；，]{1,16}?)?(?:一?封)?(?:英语|英文|电子|英语电子|英文电子)?\s*邮件"
    r"|(?:以|用|按)(?:电子)?邮件(?:的)?(?:形式|格式)"
    r"|\bwrite\s+(?:[\w'-]+\s+){0,3}(?:an?|the|your)\s+e-?mail\b"
    r"|\breply\s+(?:to\s+(?:this|the|his|her|their)\s+e-?mail|by\s+e-?mail)\b", re.I)
EMAIL_RULE = " 学生题令须明确要求写一封邮件，教师评分与样答按邮件任务设计。"


def _number(value):
    from tutoros.free_prep import _teacher_number

    return _teacher_number(value)


def exam_grades(conn, students):
    return list(dict.fromkeys(row[0] for ident in students
                              for row in conn.execute("SELECT grade FROM students WHERE id=?", (ident,))))


def job_exam_spec(conn, params):
    if params.get("scope_only") or params.get("exam_practice_points"):
        return None
    grades = params.get("_exam_grades")
    if grades is None:
        grades = exam_grades(conn, params.get("students", ()))
    from tutoros.subject_adapters import assessment
    return assessment(subject_id=params.get("subject_id", "english")).parse_brief(
        params.get("brief", ""), minutes=(params.get("anchor") or {}).get("分钟"), grades=grades)


def exam_themes(brief):
    sections, slots = {}, {}
    for match in THEME_CLAUSE.finditer(brief):
        theme = match["theme"].strip()
        theme = re.sub(r"^(?:[跟与和]\s*|(?:一个|一篇|一份)?类似于)", "", theme)
        theme = re.sub(r"(?:为主题|作题材|为题材|这个题材|题材的?|相关的?|之类的讨论)$", "", theme).strip()
        if (brief[match.start():match.start("theme")].rstrip("「“ ").endswith("写")
                and not theme.startswith(("给", "向"))):
            theme = "写" + theme
        if theme:
            for label in re.split(r"\s*(?:和|与|及|、)\s*", match["parts"]):
                if re.fullmatch(READING_LABEL, label):
                    letter = re.search(r"[A-D]", unicode_normalize("NFKC", label).upper())[0]
                    slots[str(ord(letter) - ord("A"))] = theme
                else:
                    sections[THEME_SECTIONS[label]] = theme
    return sections, slots


def _reading_plan(section):
    quotient, remainder = divmod(section["count"], section["passage_count"])
    return [{"passage_slot": slot, "count": quotient + (slot >= section["passage_count"] - remainder),
             "theme": section.get("slot_themes", {}).get(str(slot), section.get("theme", ""))}
            for slot in range(section["passage_count"])]


def exam_spec(brief, *, minutes=None, grades=()):
    if re.search(r"数学|语文|物理|化学|历史|道法", brief):
        return None
    grade_patterns = {7: r"七年级|初一|7\s*年级", 8: r"八年级|初二|8\s*年级", 9: r"九年级|初三|9\s*年级"}
    written_grade = next((g for g, pattern in grade_patterns.items() if re.search(pattern, brief)), None)
    linked_grades = {g for label in grades for g, pattern in grade_patterns.items()
                     if re.search(pattern, str(label))}
    unmistakable_mock = bool(re.search(r"中考\s*(?:模拟\s*卷|(?:真题)?卷|笔试)|(?<!第)[一二]模(?!块)", brief))
    grade = written_grade or (next(iter(linked_grades)) if len(linked_grades) == 1 else
                              9 if unmistakable_mock or ("中考" in brief and "模拟卷" in brief) else None)
    if grade is None or not (unmistakable_mock or re.search(WHOLE_PAPER, brief)):
        return None
    mock_exam = grade == 9 and bool(re.search(r"中考|(?<!第)[一二]模(?!块)|模拟卷", brief))
    zhejiang_written = "2026" in brief and "浙江" in brief and "中考" in brief and "笔试" in brief
    # Year-specific paper and regional mock have different vocab order/counts.
    regional_mock = grade == 9 and mock_exam and not zhejiang_written
    minutes_match = re.search(r"(\d{1,3})\s*分钟", brief)
    score_match = re.search(r"(?:满分|总分)\s*[:：]?\s*(\d{1,4})", brief)
    total = int(score_match[1]) if score_match else None
    section_brief = brief
    if compact_score := COMPACT_PAPER_SCORE.search(brief):
        field = compact_score.lastgroup
        start, end = compact_score.span(field)
        if total is None:
            total = int(compact_score[field].partition("分")[0].strip())
        section_brief = brief[:start] + brief[end:]
    words = re.search(r"(\d{2,3})\s*(?:至|到|[-–—~～])\s*(\d{2,3})\s*(?:词|words)", brief, re.I)
    expected = {"minutes": int(minutes_match[1]) if minutes_match else minutes or 85,
                "total": total, "sections": [], "constraints": [],
                "mock_exam": mock_exam}
    themes, slot_themes = exam_themes(brief)
    for key, title, qtype, passages, count, per, points, alias, rule in SECTIONS:
        mode = None
        if zhejiang_written and key in {"vocab_a", "vocab_b"}:
            count = 6 if key == "vocab_a" else 9
            mode = "chinese_cue" if key == "vocab_a" else "word_bank"
        if regional_mock and key in {"vocab_a", "vocab_b"}:
            mode = "word_bank" if key == "vocab_a" else "chinese_cue"
        if mode:
            passages = 1
            rule = (SECTIONS[4][-1] if mode == "word_bank" else
                    "一篇连贯短文，每空后附括号内的中文词义提示，学生按语境填写一个英文单词的正确形式。")
        if grade < 9:
            rule += f" 按{grade}年级已学语言水平编排，优先校园与日常语境。"
        clauses = re.split(r"[；;。\n]|(?=[和与、，,]\s*(?:词汇运用\s*[AB]|语法填空|情境写作))", section_brief)
        clauses = [part for clause in clauses for part in re.split(r"(?<=[）)])\s*[，,]", clause)]
        clause = next((part for part in clauses if re.search(alias, part, re.I)), "")
        match = re.search(NUM + r"\s*(?:小题|道(?:题)?|题|个空|空)", clause)
        if match is None and key.startswith("vocab"):
            pair = re.search(r"(\d{1,3})\s*[+＋]\s*(\d{1,3})\s*(?:空|题)", brief)
            match = [None, pair[1 if key == "vocab_a" else 2]] if pair else None
        if match and not regional_mock:
            count = _number(match[1])
        match = re.search(NUM + r"\s*篇", clause)
        if match and passages and not regional_mock:
            passages = _number(match[1])
        match = re.search(r"每\s*(?:小题|题|空)\s*(\d+(?:\.\d+)?)\s*分", clause)
        section_score = re.search(r"(?:共|计|满分)?\s*(\d+(?:\.\d+)?)\s*分(?!钟|之)", clause)
        if match and not regional_mock:
            per = float(match[1])
        elif section_score and count and not regional_mock:
            per = float(section_score[1]) / count
        if key == "writing":
            if regional_mock:
                title = "书面表达"
            low, high = (int(words[1]), int(words[2])) if words else ((60, 80) if grade < 9 else (80, 100))
            rule += f" 作答 {low} 至 {high} 词。"
            if "议论文" in brief:
                rule += " 写议论文，围绕明确观点给出有据的理由和具体事例。"
        email = key == "writing" and EMAIL_TASK.search(clause or brief)
        if email:
            rule += EMAIL_RULE
        task_selection = (zhejiang_written or regional_mock) and key == "task"
        if task_selection:
            rule = "同一篇语篇，四空五选（多一项），再加一道依据材料回答的开放题，限15词。"
        expected["sections"].append({"id": key, "title": title, "type": "题库", "qtypes": [qtype],
                                     "count": count, "passage_count": passages, "score_each": per,
                                     "points": list(points), "rule": rule, "grade": grade,
                                     **({"item_mode": mode} if mode else {}),
                                     **({"slot_themes": slot_themes} if key == "reading" else {}),
                                     **({"writing_format": "email"} if email else {}),
                                     **({"writing_genre": "议论文"} if key == "writing" and "议论文" in brief else {}),
                                     **({"writing_words": [low, high]} if key == "writing" else {}),
                                     **({"zhejiang_task": True} if task_selection else {}),
                                     **({"theme": themes[key]} if key in themes else {})})
        if key == "reading" and passages > 0:
            section = expected["sections"][-1]
            section["reading_slots"] = _reading_plan(section)
    named_term = re.search(r"期[末中]", brief)
    if named_term:
        expected["title"] = f"{'七八九'[grade - 7]}年级英语{named_term[0]}练习卷"
    elif grade < 9:
        expected["title"] = f"{'七八'[grade - 7]}年级英语综合练习卷"
    elif zhejiang_written:
        expected.update(title="九年级英语笔试练习卷", reference="2026 浙江中考笔试题面")
    elif regional_mock:
        expected["title"] = "九年级英语中考模拟卷（不含听力）"
    else:
        expected["title"] = "九年级英语综合练习卷"
    expected["original"] = bool(re.search(r"原创|变题|换一套|另(?:做|出)?一套|换(?:新)?材料|不要重复", brief))
    if re.search(r"(?:含|加入|考查|包含)(?:英语)?(?:听力|口语|听说)", brief) and not re.search(r"不(?:含|加|考)", brief):
        expected["constraints"].append("本次要求含听力或口语，请先明确音频或独立任务范围。")
    if not zhejiang_written and re.search(r"真题|原卷|(?:温州|浙江|杭州|宁波|金华|台州)(?:市|省)?(?:.{0,8})(?:仿真|原样|官方)", brief):
        expected["constraints"].append("指定真题或地方仿真需先提供可核对的年份与原卷；当前只支持难度训练卷。")
    sum_score = sum(s["count"] * s["score_each"] for s in expected["sections"])
    if expected["total"] is None:
        expected["total"] = sum_score
    if abs(sum_score - expected["total"]) > 5:
        expected["constraints"].append(f"要求满分 {expected['total']:g} 分，各部分合计 {sum_score:g} 分，请修改要求。")
    if any(not 1 <= s["count"] <= 60 or s["passage_count"] > min(s["count"], 12) for s in expected["sections"]):
        expected["constraints"].append("章节题量超出可编排范围，请调整每块题量和篇数。")
    return expected


def plan_exam(spec):
    task_direction = "阅读短文，从 A–E 中选句填入四处空白。每项限用一次，有一项多余。第 5 题用英语简答，限 15 词。"
    chapters = [
        {"title": section["title"], "methods": ["A06", "A07", "Q09"],
         "blocks": [{**section, "questions": [], "student_direction": task_direction if section.get("zhejiang_task")
                     else student_direction(section)}]}
        for section in spec["sections"]
    ]
    return {"title": spec.get("title", "九年级英语一模难度练习卷"), "kind": "试卷", "exam_spec": spec, "total_score": spec["total"],
            "assessment_standard": ASSESSMENT_STANDARD_ID,
            "minutes": spec["minutes"], "chapters": chapters, "warnings": [], "reviews": [],
            "unfulfilled_no_cue": [], "unfulfilled_range": []}


def _shape_problem(section, group):
    """核学生实际拿到的题面。审题与盲解仍单独进行。"""
    ident = section["id"]
    body = (group[0].get("passage_body") or "") if group else ""
    if bool(body) != bool(section["passage_count"]) or any(q["qtype"] not in section["qtypes"] for q in group):
        return "题型错误，或共享语篇与板块要求不符。"
    if not group:
        return "板块无作答题。"
    if ident == "task":
        from tutoros.free_student_paper import missing_question_stem
        if any(missing_question_stem(q) for q in group):
            return "任务型阅读有小题缺题干。"
        if section.get("zhejiang_task") and (
            len(group) != 5 or not all(q["answers"] and q["answers"][0] in tuple("ABCDE") for q in group[:4])
            or len({q["answers"][0] for q in group[:4]}) != 4 or not all(f"{letter}. " in body for letter in "ABCDE")
            or blank_count(body) != 4 or "15" not in group[4]["stem"]
        ):
            return "任务型阅读需要四个空位、同一组五个选句和一道限15词的短答。"
    if any(not q["answers"] for q in group):
        return "题目缺答案。"
    if ident in {"reading", "cloze"}:
        if any(len(q["options"]) != 4 for q in group):
            return "阅读和完形每题须有四个选项。"
    word_bank = uses_word_bank(section)
    chinese_cue = section.get("item_mode") == "chinese_cue"
    chinese_hint = r"\s*[（(][^）)]*[\u4e00-\u9fff][^）)]*[）)]"
    if ident in {"cloze", "grammar"} or word_bank or chinese_cue:
        from tutoros.module_export import PASSAGE_BLANK

        matches = list(PASSAGE_BLANK.finditer(body))
        nos = [int(m[1] or m[2]) for m in matches]
        if nos != [q["no"] for q in group] or blank_count(body) != len(group):
            return f"语篇空位与小题未对齐。找到空号 {nos}，应为 {[q['no'] for q in group]}。"
        if ident == "grammar":
            for number, (question, cue) in enumerate(zip(group, [_grammar_cue(body[m.end():]) for m in matches]), 1):
                if not cue and re.match(r"\s*(?:[（(]|[A-Za-z]_)", body[matches[number-1].end():]):
                    return f"第 {number} 空是无提示空，不应附带括号提示。"
        if word_bank:
            header = body[:matches[0].start()] if matches else ""
            entries = bank_words(header)
            if len(entries) < len(group) or len(set(entries)) != len(entries) or not all(entries):
                return f"词框须有至少 {len(group)} 个非空且不同的词项，以 | 分隔。"
        if chinese_cue and any(not re.match(chinese_hint, body[m.end():]) for m in matches):
            return "中文提示填空的每个语篇空位须对应一个中文提示。"
    if ident.startswith("vocab") or ident == "grammar":
        if any(q["options"] or blank_count(q["stem"]) != 1 for q in group):
            return "每小题必须恰有一个答案空，不能另设选项。"
    legacy_chinese = ident == "vocab_a" and not section.get("item_mode")
    if legacy_chinese and any(not re.search(chinese_hint, q["stem"]) for q in group):
        return "词汇运用 A 的每小题须有含义相符的中文提示。"
    if ident == "writing":
        if problem := _writing_format_problem(section, group[0]):
            return problem
        bounds = re.search(r"(\d+) 至 (\d+) 词", section["rule"])
        if not all(re.search(rf"(?<!\d){count}(?!\d)", group[0]["stem"]) for count in bounds.groups()):
            return "写作题面须同时写明规定字数的上下限。"
        rubric = r"(?:^|(?<=[。；;\n]))\s*((?:内容|任务|语言|组织|格式|规范|交际)[^\d\n。；：:]{0,15}?)\s*(\d+(?:\.\d+)?)\s*分\s*[：:]"
        criteria = re.findall(rubric, "\n".join(group[0]["answers"]))
        if not criteria:
            criteria = re.findall(rubric, group[0]["explanation"])
        if (len({label.strip() for label, _ in criteria}) != len(criteria) or len(criteria) < 2
                or abs(sum(float(score) for _, score in criteria) - section["score_each"]) > 0.001):
            return "写作评分至少含两项，分项合计须等于本题总分。"
    return ""


def _writing_format_problem(section, question):
    if section.get("writing_format") == "email" and not EMAIL_TASK.search(question["stem"]):
        return "写作题令须明确要求写一封邮件。"
    return ""


def formal_writing_example_problem(question):
    """Verify explicit count and zero-score claims without guessing a sample's purpose."""
    for line in question["explanation"].splitlines():
        example = re.match(r"\s*【([^】]+(?:示例|样答)[^】]*)】\s*(.+)", line)
        if not example:
            continue
        label, text = example.groups()
        if label.startswith(("不得分", "零分")) and re.search(r"总分\s*[1-9]\d*(?:\.\d+)?\s*分", text):
            return f"{label}与标出的非零总分不一致。"
        claim = re.search(r"[（(]\s*正文\s*(\d+)\s*词", text)
        if not claim:
            continue
        actual = _writing_body_count(text[:claim.start()], question["stem"])
        if actual != int(claim[1]):
            return f"{label}正文实际 {actual} 词，与标出的 {claim[1]} 词不一致。"
    return ""


_GRAMMAR_CUE = re.compile(r"\s*[（(]([A-Za-z][A-Za-z '’-]*)[）)]")


def _grammar_cue(tail):
    match = _GRAMMAR_CUE.match(tail)
    return match[1].strip() if match else ""


def _has_word_answer(answers):
    return bool(answers) and all(re.fullmatch(r"[A-Za-z]+(?:[ '’-][A-Za-z]+)*", a.strip()) for a in answers)


def repair_grammar_slots(client, questions, body, redact):
    """One bounded repair for confirmed answer defects in a shared grammar passage."""
    from tutoros.free_prep import encode
    from tutoros.module_export import PASSAGE_BLANK
    from tutoros.prep import replace_text

    slots = list(PASSAGE_BLANK.finditer(body))
    by_number = {q["no"]: q for q in questions}
    targets = {}
    for index, slot in enumerate(slots):
        number = int(slot[1] or slot[2])
        if not (row := by_number.get(number)):
            continue
        cue = _grammar_cue(body[slot.end():])
        requires_repair = not _has_word_answer(row["answers"])
        if not requires_repair:
            continue
        left = max(body.rfind(mark, 0, slot.start()) for mark in ".!?\n") + 1
        right = re.search(r"[.!?\n]", body[slot.end():])
        right = slot.end() + right.end() if right else len(body)
        if index and slots[index - 1].end() > left:
            previous = slots[index - 1].end()
            previous_cue = _GRAMMAR_CUE.match(body[previous:])
            left = previous + (previous_cue.end() if previous_cue else 0)
        if index + 1 < len(slots):
            right = min(right, slots[index + 1].start())
        fragment = body[left:right]
        left += len(fragment) - len(fragment.lstrip())
        right -= len(fragment) - len(fragment.rstrip())
        targets[number] = (left, right, cue, slot.group())
    if not targets:
        return questions, body, []
    if any(first[1] > second[0] for first, second in zip(targets.values(), list(targets.values())[1:])):
        raise ValueError("同一句内待修空位重叠，已保留原稿供教师核对。")

    def validate(data):
        if (not isinstance(data, dict) or not isinstance(patches := data.get("patches"), dict)
                or set(patches) != {str(number) for number in targets}):
            raise ValueError("须只返回指定空号的局部改写。")
        edits, changed = [], {}
        for number, (left, right, cue, marker) in targets.items():
            patch = patches[str(number)]
            fragment = (patch.get("fragment") if isinstance(patch, dict) else None)
            keys = (patch.get("answers") if isinstance(patch, dict) else None)
            if not isinstance(fragment, str) or not isinstance(keys, list) or not keys or any(
                    not isinstance(k, str) or not re.fullmatch(r"[A-Za-z]+(?:[ '’-][A-Za-z]+)*", k.strip()) for k in keys):
                raise ValueError(f"第 {number} 空局部改写缺题面或有效答案。")
            marker_match = PASSAGE_BLANK.search(fragment) if blank_count(fragment) == 1 else None
            if (not marker_match or marker_match.group() != marker
                    or normalize(_grammar_cue(fragment[marker_match.end():])) != normalize(cue)):
                raise ValueError(f"第 {number} 空须保留原空号和提示词类型。")
            if not _has_word_answer(keys):
                raise ValueError(f"第 {number} 空须提供有效英文答案。")
            edits.append((left, right, fragment.strip()))
            old = by_number[number]
            changed[number] = validate_question({
                **old, "answers": keys, "explanation": clean_text(patch.get("explanation") or "", "解析", 2000)})
        patched = body
        for left, right, fragment in sorted(edits, reverse=True):
            patched = patched[:left] + fragment + patched[right:]
        return [{**q, **changed.get(q["no"], {}), "passage_body": patched} for q in questions], patched, list(targets)

    source = {number: {"fragment": body[left:right], "cue": cue, "marker": marker,
                       "problem": "评分键缺少有效英文词"}
              for number, (left, right, cue, marker) in targets.items()}
    return run_json_task(client, purpose="free_exam_grammar_repair", max_repairs=0, max_tokens=2000,
        messages=[{"role": "system", "content":
            "只修复语法填空中指定的空。修改所给 fragment 的英文语境，保持全文时态逻辑，不碰其他空。"
            "逐字保留空号标记。给词空保留括号原词，让它必须变化；无提示空不添括号，"
            "每条答案必须实际填入一个英文词，不能用斜线、空串或不填。"
            '只返回 JSON {"patches":{"空号":{"fragment":"改写后的完整局部片段","answers":["唯一或合理变体"],"explanation":"题面依据"}}}。'},
            {"role": "user", "content": encode(replace_text({"完整语篇": body, "待修空": source}, redact))}],
        validate=validate, failure_redactions=redact).data


def _shape(section, group):
    return not _shape_problem(section, group)


def student_direction(section):
    custom = section.get("student_direction")
    if section.get("item_mode") == "word_bank":
        return DIRECTIONS["vocab_b"]
    if section.get("item_mode") == "chinese_cue":
        return "阅读短文，根据括号内的中文提示填写单词的正确形式，每空一词。"
    if section.get("id") == "vocab_a" and custom == "根据句意和中文提示，用适当的词形填空。":
        custom = ""
    return custom or DIRECTIONS.get(section.get("id"), "")


def _pick_groups(section, groups, reserved, original, count, passages):
    available = []
    module = section["points"][0].split(".")[0]
    grade = section.get("grade")
    for group in groups:
        if grade is not None and any(
            (recommended := (q.get("verify_info") or {}).get("recommended_grade")) is not None
            and recommended != grade for q in group
        ):
            continue
        if section.get("items_per_passage") and len(group) != section["items_per_passage"]:
            continue
        if any(q.get("trust") == "unverified" and (q.get("verify_info") or {}).get("origin") == "free_exam"
               and q["verify_info"].get("section") != section["id"] for q in group):
            continue
        if len(group) > count or any(q["id"] in reserved for q in group) or original:
            continue
        if all(not any(p.startswith(module + ".") for p in q["points"]) for q in group):
            continue
        if uses_word_bank(section):
            from tutoros.word_bank import scoring_view
            if any(q.get("word_bank_pending") or q["answers"] != old["answers"]
                   for old, q in zip(group, scoring_view(group))):
                continue
        if _shape(section, group):
            available.append(group)
    if not passages:
        return available[:count]
    # Keep complete groups and reserve room for each still-missing passage.
    # The best exact combination is found with one state per (passages, questions).
    choices = {(0, 0): []}
    for group in available:
        for (used, items), picked in list(choices.items()):
            step = used + 1, items + len(group)
            if step[0] <= passages and step[1] + (passages - step[0]) <= count and step not in choices:
                choices[step] = [*picked, group]
    return choices.get((passages, count), max((chosen for (p, n), chosen in choices.items() if p < passages),
                                              key=lambda chosen: (len(chosen), sum(map(len, chosen))), default=[]))


def _exam_surface(section, body, rows):
    """Use one slot number per question and derive display syntax and known point IDs."""
    from tutoros.module_export import PASSAGE_BLANK, collapse_duplicate_slot_cues

    ident = section["id"]
    if ident not in {"cloze", "grammar"} and not (uses_word_bank(section) or section.get("item_mode") == "chinese_cue"):
        return body
    if not SLOT_MARKER.search(body):
        if not PASSAGE_BLANK.search(body) and blank_count(body) == len(rows):
            numbers = iter(range(1, len(rows) + 1))
            body = re.sub(r"_{2,}", lambda _: f"[[{next(numbers)}]]", body)
    if (marker_ids := [int(x) for x in SLOT_MARKER.findall(body)]):
        if marker_ids != sorted(set(marker_ids)) or marker_ids[0] < 1:
            raise ValueError(f"语篇占位符按顺序应为 {list(range(1, len(rows) + 1))}，当前为 {marker_ids}。")
        def render_slot(match):
            index = int(match[1])
            row = rows[index - 1] if index <= len(rows) else {}
            cue = row.get("cue") or "" if isinstance(row, dict) else ""
            if section.get("item_mode") == "chinese_cue" and cue:
                return f"({index}) ____ ({cue})"
            if ident == "grammar" and cue:
                if not isinstance(cue, str) or not re.fullmatch(r"[A-Za-z][A-Za-z '’-]*", cue):
                    raise ValueError(f"第 {index} 空的给词须为英文原形，勿带括号。")
                return f"({index}) ____ ({cue})"
            return f"({index}) ____"

        body = SLOT_MARKER.sub(render_slot, body)
    return collapse_duplicate_slot_cues(body)


def _render_writing_contract(raw, section):
    task = raw.get("writing_task")
    bounds = section.get("writing_words")
    if not isinstance(task, dict) or not bounds or not isinstance(raw.get("rubric"), list):
        return
    reader = clean_text(task.get("reader"), "写作对象", 100, True)
    purpose = clean_text(task.get("purpose"), "写作目的", 220, True)
    actions = task.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 4:
        raise ValueError("写作须列出老师要求的具体内容。")
    actions = [clean_text(action, "写作要点", 160, True) for action in actions]
    low, high = bounds
    format_name = ("一封邮件" if section.get("writing_format") == "email" else
                   "一篇议论文" if section.get("writing_genre") == "议论文" else
                   clean_text(task.get("format") or "一段短文", "写作文体", 60, True))
    opening = clean_text(task.get("opening", ""), "写作开头", 500)
    context = task.get("context")
    context_lines = (["情境资料：" + clean_text(text, "情境资料", 200) for text in context[:4]
                      if isinstance(text, str) and text.strip()] if isinstance(context, list) else [])
    closing = clean_text(task.get("closing", ""), "写作落款", 120)
    exclusions = "、".join(label for label, supplied in (
        ("称呼", format_name == "一封邮件"), ("给定开头", opening),
        ("落款" if format_name == "一封邮件" else "给定结尾", closing or format_name == "一封邮件")
    ) if supplied)
    scope = f"{exclusions}不计入正文。" if exclusions else ""
    stem = [f"请给{reader}写{format_name}，{purpose}。", *context_lines,
            *[f"（{i}）{action}" for i, action in enumerate(actions, 1)],
            f"词数 {low}–{high} 词。{scope}"]
    if opening:
        stem.append("开头：" + opening)
    if closing:
        stem.append(("落款：" if format_name == "一封邮件" else "结尾：") + closing)
    raw["stem"] = "\n".join(stem)
    samples = raw.get("samples")
    if isinstance(samples, list) and samples and all(isinstance(sample, str) and sample.strip() for sample in samples):
        raw["explanation"] = "\n\n".join(
            f"【参考作答{i}】\n{sample.strip()}\n（正文 {_writing_body_count(sample, raw['stem'])} 词）"
            for i, sample in enumerate(samples[:2], 1))
    for dimension in raw["rubric"]:
        if not isinstance(dimension, dict):
            continue
        name = str(dimension.get("dimension", ""))
        if re.search("内容|任务|要点", name):
            dimension["descriptor"] = ("完成对" + reader + "的任务。全部覆盖以下要求得满分："
                                       + "；".join(actions) + "。按实际覆盖的要点比例给部分分，全部缺失为0分。")
        elif re.search("词数|规范", name):
            dimension["descriptor"] = (f"只统计续写正文。{low}–{high}词得满分；偏离不超过5词得该项一半；"
                                       f"其余0分。{scope}")


def _draft_group(db_path, client, brief, section, count, prior, redact, *, rejection="", rejected_draft=None):
    from tutoros.free_prep import encode
    from tutoros.module_export import PASSAGE_BLANK
    from tutoros.prep import replace_text

    grouped = bool(section["passage_count"])
    qtype = section["qtypes"][0]
    word_bank = uses_word_bank(section)
    chinese_cue = section.get("item_mode") == "chinese_cue"
    passage_number = section.get("passage_number", 1)
    words = (READING_WORDS[min(passage_number, 4) - 1] if qtype == "reading"
             else (260, 340) if qtype == "cloze" else (170, 250) if qtype == "task" else None)
    if section.get("grade", 9) < 9 and words:
        words = tuple(int(bound * 0.8) for bound in words)
    lock_writing_prompt = (section["id"] == "writing" and rejected_draft
                           and re.search(r"(?:样答|示例).{0,30}(?:词|满分)|(?:满分|正文).{0,30}(?:样答|示例)", rejection)
                           and len(rejected_draft.get("questions", [])) == 1)

    def validate(data):
        data, rows = question_payload(data)
        if not rows:
            raise ValueError(f"本部分须提供 {count} 道完整小题。")
        rows = rows[:count]
        body = data.get("passage", "")
        cloze_rows = section["id"] == "cloze" and any(isinstance(row, dict) and "text" in row for row in rows)
        if cloze_rows:
            parts = [row.get("text") if isinstance(row, dict) else None for row in rows]
            if len(parts) != count or any(not isinstance(part, str) or part.count("<gap>") != 1 for part in parts):
                raise ValueError(f"完形须提供 {count} 道题，每道原文片段含一个 <gap>。")
            body = "".join(("\n\n" if part.startswith("\n") else " ") +
                           part.strip().replace("<gap>", f"[[{i}]]") for i, part in enumerate(parts, 1)).strip()
        body = clean_text(body, "完整材料", 6000, grouped)
        if section.get("zhejiang_task"):
            options = data.get("task_options")
            if (not isinstance(options, list) or len(options) != 5 or not all(isinstance(x, str) and x.strip() for x in options)
                    or len(set(options)) != 5 or SLOT_MARKER.findall(body) != ["1", "2", "3", "4"]):
                raise ValueError("须提供四个任务型阅读占位符和五个共同备选句。")
            body = SLOT_MARKER.sub(lambda m: f"({m[1]}) ____", body) + "\n" + "\n".join(
                f"{letter}. " + re.sub(r"^[A-E][.)、]\s+", "", " ".join(option.split()))
                for letter, option in zip("ABCDE", options))
        if word_bank and ("word_bank" in data or any(
                isinstance(row, dict) and "word" in row for row in rows)):
            linked_words = "word_bank" not in data
            words = [row.get("word") if isinstance(row, dict) else None for row in rows] if linked_words else data["word_bank"]
            if not isinstance(words, list) or len(words) < count or any(
                    not isinstance(word, str) or not re.fullmatch(r"[A-Za-z][A-Za-z '-]*", word.strip()) for word in words):
                raise ValueError(f"词框必须包含至少 {count} 个英文词项。")
            words = [word.strip().casefold() for word in words]
            if len(set(words)) < count or len(set(words)) != len(words):
                raise ValueError("词框中的原词必须各不相同。")
            if linked_words:
                rows = [{**row, "answer_roots": {a: word for a in (row["answers"] if isinstance(row.get("answers"), list) else [])
                                                if isinstance(a, str)}}
                        for row, word in zip(rows, words)]
                words.sort()
            body = "词框：" + " | ".join(words) + "\n" + body
        body = _exam_surface(section, body, rows)
        if not grouped and body:
            raise ValueError("本部分为独立题，无共享材料。")
        questions = []
        slots = {int(m[1] or m[2]): m.end() for m in PASSAGE_BLANK.finditer(body)}
        def item_at(n, row):
            if not isinstance(row, dict):
                raise ValueError("题目字段不完整。")
            if (section["id"] in {"cloze", "grammar"} or word_bank or chinese_cue) and n not in slots:
                raise ValueError(f"原文没有第 {n} 空。")
            raw = row.copy()
            if cloze_rows:
                raw["stem"] = f"第 {n} 空"
            if section.get("zhejiang_task") and n <= 4:
                raw["stem"] = f"第 {n} 空填入正确选项的字母：____"
                raw["options"] = []
            elif section.get("zhejiang_task"):
                stem = str(raw.get("stem") or "").strip()
                if not stem:
                    raise ValueError("任务型阅读缺少最后一道简答题。")
                if "15" not in stem:
                    raw["stem"] = stem + " (No more than 15 words.)"
            if lock_writing_prompt:
                raw["stem"] = rejected_draft["questions"][0]["stem"]
            elif section["id"] == "writing":
                _render_writing_contract(raw, section)
            if qtype in {"cloze", "choice", "reading"} and isinstance(raw.get("options"), list):
                from tutoros.qgen import answers_match

                possible = [key for key in "ABCD" if answers_match(
                    {"qtype": qtype, "options": raw["options"], "answers": [key]}, raw.get("answers", []))]
                if len(possible) == 1:
                    raw["answers"] = possible
            if section["id"] == "writing" and "rubric" in raw:
                rubric = raw.pop("rubric")
                if not isinstance(rubric, list) or not all(
                        isinstance(r, dict) and isinstance(r.get("dimension"), str)
                        and type(r.get("points")) in (int, float) and 0 < r["points"] <= section["score_each"]
                        and isinstance(r.get("descriptor"), str) and r["descriptor"].strip() for r in rubric):
                    raise ValueError("写作每个评分维度须有名称、正分值与具体给分描述。")
                raw["answers"] = [f"{r['dimension']} {r['points']:g} 分：{r['descriptor']}" for r in rubric]
            if section["id"] == "grammar" or word_bank or chinese_cue:
                raw["stem"] = f"第{n}空：____"
                if section["id"] == "grammar" and n in slots:
                    raw["points"] = ["Q02.1" if _grammar_cue(body[slots[n]:]) else "Q02.2"]
            if section["id"] == "task" and not raw.get("options"):
                raw["points"] = ["Q04.2"]
            if section["id"] == "writing":
                # The author supplies the communicative task; the teacher's scoring contract
                # determines its bank tags. A model need not reproduce internal identifiers.
                supplied = raw.get("points")
                points = [p for p in supplied if p in section["points"]] if isinstance(supplied, list) else []
                if not points and isinstance(raw.get("stem"), str) and raw.get("answers"):
                    rubric_text = " ".join(str(a) for a in raw["answers"])
                    points = [p for p, pattern in (
                        ("Q05.1", "内容|任务|要点|交际"),
                        ("Q05.2", "组织|结构|条理"),
                        ("Q05.3", "连接词|衔接词|高级表达"),
                        ("Q05.4", "规范|拼写|标点|书写"),
                    ) if p in section["points"] and re.search(pattern, rubric_text)]
                raw["points"] = list(dict.fromkeys(points))
            tags = raw.get("points")
            raw["points"] = [p for p in tags if p in section["points"]] if isinstance(tags, list) else []
            if not raw["points"]:
                raw["points"] = [section["points"][0]]
            # Difficulty is a planning label. A missing or malformed label should preserve a usable question.
            difficulty = raw.get("difficulty")
            raw["difficulty"] = difficulty if type(difficulty) is int and 1 <= difficulty <= 3 else 2
            item = validate_question({**raw, "qtype": qtype, "no": n if grouped else None})
            if word_bank and isinstance(raw.get("answer_roots"), dict):
                roots = bank_words(body)
                item["answer_roots"] = {a: w.strip().casefold() for a, w in raw["answer_roots"].items()
                    if a in item["answers"] and isinstance(w, str) and w.strip().casefold() in roots}
            if qtype in {"reading", "cloze", "choice"} and isinstance(raw.get("answer_text"), str):
                item["answer_text"] = raw["answer_text"].strip()
            return {**item, "passage_body": body, "id": n}

        errors = []
        for n, row in enumerate(rows, 1):
            try:
                questions.append(item_at(n, row))
            except ValueError as exc:
                errors.append(str(exc))
        if not questions:
            raise ValueError(errors[0] if errors else "本组没有可用小题。")
        if cloze_rows:
            from tutoros.free_supply import _vary_correct_positions
            _vary_correct_positions(questions)
        if word_bank and len(questions) == count:
            from tutoros.word_bank import scoring_view
            scored = scoring_view(questions)
            if any(not q["answers"] or q["answers"] == ["待核准"] for q in scored):
                raise ValueError("词框答案无法形成每词限用一次的完整分配。")
            for item, key in zip(questions, scored):
                if item["answers"] != key["answers"]:
                    item.update(answers=key["answers"], explanation="")
        return questions, body

    methods = stage_context(db_path, "draft", section["qtypes"])
    guidance = teaching_guidance(db_path,"english",section["qtypes"])
    format_rules = {
        "task": "每个 stem 写可直接作答的具体英文问题或明确设空的句子；禁止输出‘第N空’。最后一题要学生在一句话里给判断或回应和一条原文证据。"
                "逐小题的 explanation 以给出的每题分值为满分；开放题列两个不同满分答、一个部分分答、一个零分答及其确切分值，明示格式限制如何评分。",
        "writing": ("writing_task 给 reader、purpose、format、actions（每项一条具体内容）、context（2–4 项场景事实、活动信息或可选例子）、"
                    "opening（给定的英文开头）和 closing（文体适用时给定的英文落款）。资料框不提供可照抄的范文，模拟数据须注明。"
                    "需保留老师限定的对象、任务及要点数量。程序由这些字段生成学生题令与内容、词数评分。"
                    "每个 question 另给 rubric 数组，每项含 dimension（内容、语言、组织或规范）、points（数字）"
                    "和 descriptor（针对本任务的满分、部分分与零分依据）。"
                    + ("四维分值依次为 8、7、3、2。" if section["score_each"] == 20 else f"各项合计 {section['score_each']:g} 分。")
                    + "samples 给两份不同的合规英文正文，省去给定开头、称呼、落款和计词标签。正文按空格计词，"
                      "至少比下限多 5 个词。语言和组织的部分分与零分写在 rubric，不在样答后重复加总分档。"
                    + ("本次只返回教师评分及样答。程序沿用原题令，可省略 stem。" if lock_writing_prompt else "")),
        "vocab_a": "每空限填一个英文单词，例如 Two ____（图书馆）are open on Sundays。中文提示用括号，与空格一起放 stem。"
                   "优先选含义具体、需要词形变化的词。避免易与其他英文词交换的泛义动词；仍成立的同义答案须列入评分键。",
        "cloze": f"用恰好 {count} 个按顺序排列的原文片段讲一篇连贯完整的故事。"
                 "每题 text 是带标点的一个或两个完整句子，只留一个 <gap>，不另写空号。"
                 "片段从句首开始，在句末结束，可用换行标记段落。前后片段叙述自然衔接，开头交代情境，结尾收束故事。"
                 "例如 The bus was late, so I <gap> to walk home. 选项 decided, refused, escaped, noticed。"
                 "answers 写一个 A/B/C/D 字母。定稿前把四个选项分别原样填回句中，"
                 "连读前后文；另一项若在语法和意思上也成立，就换掉该干扰项。教师解析须指明实际区分它们的线索。",
        "grammar": "正文空位只写 [[1]]、[[2]] 等连续占位符，不写括号、下划线或空号重复。"
                   "每行 questions 补 cue 字段：给词空填写英文原形，如 visit；无提示填空串。"
                   "无提示空须填入有效英文答案，不能用斜线或不填。"
                   "有同义答案分别列出。程序排空号、词根和考点。",
        "vocab_b": f"只写一篇符合初中水平的完整短文，passage 连续放 [[1]] 到 [[{count}]]，每个编号一次。"
                   f"先选 {count} 个不同的英文词根，再分别写进一个空位，每个词根只用一次。"
                   f"按空位顺序写 {count} 道 questions，word 记录原词，answers 为该词符合空位的词形。"
                   "词框由程序生成，原文不重复列词。换词后也能成立时，改写上下文给出约束。"
                   "返回 JSON {\"passage\":\"正文\",\"questions\":[{\"word\":\"visit\",\"answers\":[\"visited\"],"
                   "\"explanation\":\"简短依据\",\"difficulty\":2}]}。",
    }
    format_key = "vocab_b" if word_bank else section["id"]
    if chinese_cue:
        format_key = "chinese_cue"
        format_rules[format_key] = (
            f"只写一篇完整连贯的英文短文，passage 连续放 [[1]] 至 [[{count}]]，每个编号一次。"
            "对应 questions 给 cue（仅写中文词义，不带括号）、answers（合理的单词词形）、explanation 和 difficulty。"
            "括号和提示由程序嵌入正文。不要返回孤立单句或者英文词框。")
    if section.get("zhejiang_task"):
        format_rules["task"] = ("passage 写完整短文，在四处插入 [[1]] 到 [[4]]。顶层 task_options 给五个不同的完整英文句子，"
                                 "依次对应 A–E。其中四个各用一次。questions 前四题 answers 只给对应字母，并在 explanation 标证据。"
                                 "第5题给一条基于材料的开放问题，限15词，并给可接受答案与0/1/2分依据。")
    response_shape = ('{"passage":"","questions":[{"writing_task":{"reader":"写作对象","purpose":"交际目的",'
                      '"format":"议论文/邮件等","actions":["要点"],"context":["场景资料"],"opening":"","closing":""},"points":["Q05.1"],'
                      '"rubric":[{"dimension":"内容","points":8,"descriptor":"具体评分依据"}],'
                      '"samples":["正文一","正文二"],"difficulty":2}]}。示例仅展示字段，rubric 须列全各维。'
                      if qtype == "writing" else
                      '{"passage":"完整正文，独立题留空","questions":[{"stem":"","points":[],"options":[],"answers":[],"explanation":"","difficulty":2}]}')
    if chinese_cue or section["id"] == "grammar":
        response_shape = response_shape.replace('"stem":""', '"stem":"","cue":""')
    if section.get("zhejiang_task"):
        response_shape = response_shape.replace('"questions":', '"task_options":["五个共用选句"],"questions":', 1)
    avoid = [passage_context(body)["topic_keywords"]
             for body in dict.fromkeys(q["passage_body"] for q in prior if q.get("passage_body"))]
    section_brief = THEME_CLAUSE.sub("", brief)
    if (section["id"] == "cloze" or word_bank) and not rejected_draft:
        rule = format_rules[format_key]
        if qtype == "cloze":
            rule += (f"故事回填后 {words[0]} 至 {words[1]} 词，片段合起来只是一篇。"
                     '返回 JSON {"questions":[{"text":"完整句子，含一个 <gap>。",'
                     '"options":["A项","B项","C项","D项"],"answers":["A"],"answer_text":"A项","explanation":"一条证据","difficulty":2}]}。')
        return run_json_task(client, purpose="free_exam_section", max_repairs=0, max_tokens=3400,
            messages=[{"role": "system", "content": guidance + "只编写本部分英语原创新题。用虚构人名和地点。"
                       "avoid 是本卷其他板块已用的主题词。换角色、核心事件与目的。"
                       "教师解析用一句话，题面不得提示答案。" + rule + skill_prompt(methods)},
                      {"role": "user", "content": encode(replace_text({"题数": count,
                       "学段": f"{section.get('grade', 9)}年级",
                       "题材": section.get("theme", ""), "avoid": avoid, "上次缺失": rejection}, redact))}],
            validate=validate, failure_redactions=redact).data
    return run_json_task(client, purpose="free_exam_section", max_repairs=0, max_tokens=9500,
        reasoning=True if qtype == "writing" else None,
        messages=[{"role": "system", "content": guidance + EXAM_STANDARD
                   + (OBJECTIVE_AUTHOR_RULE if qtype != "writing" else "")
                   + "只原创当前缺的这个题组。材料、人名和数据使用虚构内容。"
                   "不写其他部分。阅读按篇号递增难度，须覆盖 required_points，R01.3 必须结合彼此分开的证据，并在教师解析点明。"
                   "共享材料完整放 passage，题干只放学生要读或做的事。"
                   "选择题同时返回 answers 字母及 answer_text（正确选项完整原文）。答案为数组；同一空列出合理变体。开放短答给合规样答、其他可接受答案和得分边界。"
                   + ("每道选择题给 distractor_check，用一句话说明其他三个选项为何均不成立。"
                      if qtype in {"choice", "cloze", "reading"} else "")
                   + ("avoid_topics_and_passages 是已用语篇的主题词。用不同角色、目的和核心情境。"
                      if grouped else "")
                   + format_rules.get(format_key, "")
                   + (f"材料英语正文目标 {words[0]} 至 {words[1]} 词。填空按回填后计；禁止凑字数。" if words else "")
                   + "只返回一个顶层 JSON 对象，按以下一行示例填写实际正文和小题，不再加外层包装。\n" + response_shape},
                  {"role": "user", "content": encode(replace_text({"通用教学要求": section_brief, "当前部分": section, "本组题数": count,
                     "学生统一题令": student_direction(section),
                     "上次该组退修原因": rejection, "本组指定题材": section.get("theme", ""),
                     **({"待局部修订原稿": rejected_draft, "修订要求": "按退回证据只改有问题的内容，保留其他题，返回完整题组。"} if rejected_draft else {}),
                     "avoid_topics_and_passages": avoid,
                     "教学方法": methods}, redact))}], validate=validate, failure_redactions=redact).data


def passage_context(body):
    opening = " ".join(re.split(r"(?<=[.!?。！？])\s+", " ".join(body.split()), maxsplit=2)[:2])[:320]
    subjects = list(dict.fromkeys(re.findall(r"\b[a-z]{6,}\b", opening.lower())))[:5]
    return {"topic_keywords": subjects, "opening": opening}


def _repeated_material(body, other):
    if " ".join(body.casefold().split()) == " ".join(other.casefold().split()):
        return True
    def opening(text):
        text = "\n".join(line for line in text.splitlines() if not line.startswith(("词框", "Word bank")))
        return re.findall(r"[a-z]+", text.casefold())[:20]
    left, right = opening(body), opening(other)
    return len(left) == 20 and left == right


def _check_theme(client, section, questions, body, redact):
    from tutoros.free_prep import encode
    from tutoros.prep import replace_text

    theme = section.get("theme", "")
    if theme or section.get("grade") == 8:
        def theme_check(data):
            if not isinstance(data, dict) or type(data.get("match")) is not bool:
                raise ValueError("须提供题材匹配结论。")
            if not data["match"]:
                raise ValueError(f"本题组不符合{theme or '八年级语言水平'}要求：{str(data.get('reason', ''))[:110]}")
            return True

        run_json_task(client, purpose="free_exam_theme", model=client.settings.review_model, max_repairs=0,
                      temperature=0, validate=theme_check, messages=[
            {"role": "system", "content": "如有指定题材，核对它是否构成材料或任务的中心。可用英文同义表达。"
                                          "如指定年级，核对完成任务所必需的词汇、语法和推理负担是否适龄；"
                                          '有可从上下文理解的生词可以通过。返回 JSON {"match":true,"reason":"题面依据"}。'},
            {"role": "user", "content": encode(replace_text({"指定题材": theme, "年级": section.get("grade"),
                "学生题面": body or questions[0]["stem"], "学生题目": [q["stem"] for q in questions]}, redact))},
        ])


def _check_group(client, section, questions, body, redact, *, evidence=None):
    from tutoros.free_supply import _verify
    from tutoros.prep import replace_text

    _check_theme(client, section, questions, body, redact)
    section_type = section["qtypes"][0]
    if section_type in {"reading", "cloze", "fill", "choice"}:
        closed, opened = list(enumerate(questions)), []
    else:
        closed = [(i, {**q, "qtype": "reading"}) for i, q in enumerate(questions)
                  if section_type == "task" and q["options"]]
        closed_indices = {i for i, _ in closed}
        opened = [(i, q) for i, q in enumerate(questions) if i not in closed_indices]
    receipts = {}
    used_models = []
    if closed:
        models = verification_models(client)
        surface = replace_text([q for _, q in closed], redact)
        proofs = {}
        _verify(client, surface, replace_text({"body": body}, redact) if body else None,
                models, direction=student_direction(section), proofs=proofs)
        receipts.update((index, proofs[id(q)]) for (index, _), q in zip(closed, surface))
        used_models.extend(models)
    if opened:
        open_evidence = []
        models = _check_open_group(client, section, [q for _, q in opened], body, redact, evidence=open_evidence)
        receipts.update((index, proof) for (index, _), proof in zip(opened, open_evidence))
        used_models.extend(models)
    if evidence is not None:
        evidence.extend(receipts[i] for i in range(len(questions)))
    return list(dict.fromkeys(used_models))


def _check_open_group(client, section, questions, body, redact, *, evidence):
    from tutoros.free_prep import encode
    from tutoros.prep import replace_text

    model = client.settings.review_model
    grader = client.settings.model
    if grader == model:
        _, model = verification_models(client)
    surface = [{k: q[k] for k in ("id", "stem", "options")} for q in questions]
    writing = section["qtypes"][0] == "writing"
    limits = re.search(r"(\d+) 至 (\d+) 词", section["rule"]) if writing else None
    def responses(data):
        if not isinstance(data, dict) or set(data) != {str(q["id"]) for q in questions} or any(
                not isinstance(v, list) or len(v) < 2 or any(not isinstance(a, str) or not a.strip() for a in v)
                for v in data.values()):
            raise ValueError("每题须返回两份作答或证据及边界。")
        if writing and any(re.search(r"[\u3400-\u9fff]|\b(?:scoring note|partial credit|would score|"
                                     r"this (?:answer|response) (?:would|fails|scores)|boundary (?:sample|response))\b",
                                     answer, re.I)
                           for attempts in data.values() for answer in attempts):
            raise ValueError("写作试答只给学生能写出的英文正文，去掉评分说明、边界标签和中文分析。")
        if writing:
            for question in questions:
                attempts = data[str(question["id"])]
                if len(attempts) != 3 or len({" ".join(a.casefold().split()) for a in attempts}) != 3:
                    raise ValueError("写作须给两份不同的合规作答及一份边界作答。")
                if limits and all(re.search(rf"(?<!\d){n}(?!\d)", question["stem"]) for n in limits.groups()):
                    low, high = map(int, limits.groups())
                    if any(not low <= len(answer.split()) <= high for answer in attempts[:2]):
                        raise ValueError(f"前两份写作试答正文须分别为 {low}–{high} 词，第三份单独作边界试评分。")
        return data
    blind = run_json_task(client, purpose="free_exam_open_blind", model=model, max_repairs=1, temperature=0,
        messages=[{"role": "system", "content": BLIND_STANDARD + "每题给一个合规作答和另一个可接受作答或关键证据；写作另给一个边界作答。"
                   "每题只给两至三项，不输出分析过程。写作只给会影响评分的边界片段，不另写一篇边界文章。"
                   "写作固定三项。前两项分别写成满足全部题令的两份不同正文，并让实际词数在题令区间中段。第三项才是边界片段。"
                   "写作数组的每一项只写学生可能交出的英文正文，不含点评、翻译、分数或样本名称。"
                   '按题面的 id 返回 JSON，例如 {"14":["首答","另一作答或证据"]}，以实际 id 替换示例。'
                   + f"只使用这些键：{', '.join(str(q['id']) for q in questions)}。"
                   + skill_prompt(stage_context(None, "verify"))},
                  {"role": "user", "content": encode(replace_text({"本组学生题令": student_direction(section),
                                                                    "材料": body, "题面": surface}, redact))}],
        validate=responses).data
    packet = replace_text({"完整材料": body, "本组学生题令": student_direction(section), "题组": [
        {"id": q["id"], "stem": q["stem"], "options": q["options"], "answers": q["answers"],
         "评分说明": q.get("explanation", "")} for q in questions],
        "独立作答": blind, "每题分值": section["score_each"], "预期作答": section["rule"]}, redact)
    if section["qtypes"][0] == "writing":
        for item in packet["题组"]:
            samples = _marked_sample_lengths("\n".join([item["评分说明"], *item["answers"]]))
            if samples:
                item["程序实数正文词数"] = samples
    examine = (EXAM_STANDARD + "用题面证据复核独立作答、参考答案和评分边界。分别看题目、答案与评分规则。"
               "题面明确允许的格式优先，不能另加标题、固定人称等未要求条件。"
               "开放题可接受不同表达和内容，只要满足题面。独立试答是待评分样本，漏项、短答或低分按实际核算。"
               "只有教师版规则、示例或其给分本身不成立时，才据此退回。"
               "教师版自身标为满分的样答必须逐项满足题令，引用材料的证据须与原文一致。"
               "有「程序实数正文词数」时按其中给出的逐篇词数核对边界，不要估计或计入标题。"
               "逐项比对学生必须完成的事项与给分口径，不能遗漏题面明确要求。"
               "写作评分的内容和语言单独判断，样答的分数必须能在分档中找到对应条件。"
               "词数范围是学生的作答目标。除非题令明定越界不得分，教师可对轻微越界在规范维度给部分分，"
               "其余维度照评。仅因越界仍得部分分不能判冲突。"
               "例如学生题令 60–80 词，55–59 词在规范项只给 1 分，这是允许的分档。"
               "若主张题令和评分冲突，逐字给出 student_quote（学生题令）和 rubric_quote（教师评分），"
               "说清两条规则对哪一种作答给出了不同后果。满分样答越界须指出实际词数。"
               "只报确实破坏作答或评分的错误，给题号、原文短引和原因。")
    contract = (' 返回 JSON {"pass":true,"issues":[]}，或 {"pass":false,"issues":'
                '[{"id":题号,"evidence":"题面或评分的原文短引","problem":"可核对问题"}]}。')
    trial_contract = (' 作文另含 scores，按题号映射到三个试评分，依独立作答顺序。每项含 score（数字总分）、'
                      'quote（来自该份试答的逐字短引）、rubric_quote（教师评分依据逐字短引）、'
                      'reason（据此给分或扣分的理由）。即使发现规则问题也尽可能按现有规则评分。')
    if writing:
        grading_sources = {}
        for question in packet["题组"]:
            qid = str(question["id"])
            grading_sources[qid] = {
                "rubric": [text for text in question["answers"] if text.strip()],
                "samples": [[part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", sample) if part.strip()]
                            for sample in packet["独立作答"][qid]]}
        packet["试评分引用编号从1起"] = grading_sources
        trial_contract += (' scores 必须和 pass、issues 同级。唯一题号为 ' + str(questions[0]["id"])
                           + '。scores 的这个键对应含三个对象的数组。每份可用 sample_index 和 rubric_index'
                           ' 代替两段逐字引文。编号从1起，只能引用该份独立作答自己的句子和本题评分维度。'
                           ' 对象格式为 {"score":数字,"sample_index":句号编号,"rubric_index":维度编号,"reason":"具体评分理由"}。')
    def read_scores(data):
        issues = _open_issues(data, packet)
        scores = _writing_trial_scores(data, packet) if writing else {}
        return issues, scores

    issues, scores = run_json_task(client, purpose="free_exam_open_score", model=grader, max_repairs=1, temperature=0,
        messages=[{"role": "system", "content": examine + contract + (trial_contract if writing else "")},
                  {"role": "user", "content": encode(packet)}],
        validate=read_scores).data
    if evidence is not None:
        evidence.extend({"solver": model, "responses": blind[str(q["id"])], "grader": grader,
                         **({"scores": scores[str(q["id"])]} if writing else {})} for q in questions)
    if not issues:
        return list(dict.fromkeys((model, grader)))

    quote_sources = []
    for issue in issues:
        turn = next(q for q in packet["题组"] if q["id"] == issue["id"])
        values = {"student": [packet["完整材料"], packet["本组学生题令"], turn["stem"], *turn["options"]],
                  "rubric": [turn["评分说明"], *turn["answers"]],
                  "sample": packet["独立作答"].get(str(turn["id"]), [])}
        for surface, texts in values.items():
            for value in texts:
                for line in re.split(r"\n+|(?<=[.!?。！？])\s+", value):
                    if len(line.strip()) >= 2:
                        quote_sources.append({"number": len(quote_sources) + 1, "id": turn["id"],
                                              "surface": surface, "text": line.strip()})

    def adjudicate(data):
        if isinstance(data, dict) and isinstance(data.get("issues"), list):
            for issue in data["issues"]:
                if not isinstance(issue, dict) or "source" not in issue:
                    continue
                source = issue["source"]
                numbers = {str(value) for value in (source if isinstance(source, list) else [source])}
                citations = [s for s in quote_sources if str(s["number"]) in numbers
                             and str(s["id"]) == str(issue.get("id"))]
                if not citations or len(citations) != len(numbers):
                    raise ValueError("复判引用须来自当前题目所列片段。")
                if issue.get("conflict") and not {"student", "rubric"} <= {s["surface"] for s in citations}:
                    raise ValueError("复判声称题令与评分冲突，须各引用一处片段。")
                issue["evidence"] = citations[0]["text"]
        confirmed = _open_issues(data, packet)
        if confirmed:
            if any(not issue["evidence"] for issue in confirmed):
                raise ValueError("复判确认缺陷须逐字引用本题学生题令或教师评分原文；引用无法定位，请重新核对。")
            return confirmed
        dispositions = data.get("dismissed")
        if not isinstance(dispositions, list) or len(dispositions) != len(issues):
            raise ValueError("须逐项给出可核对的反证，或保留仍成立的退回项。")
        by_number = {str(d.get("issue")): d for d in dispositions if isinstance(d, dict)}
        for number, issue in enumerate(issues, 1):
            disposition = by_number.get(str(number), {})
            issue_id = issue["id"]
            source = disposition.get("source")
            sources = source if isinstance(source, list) else [source]
            available = {str(item["number"]) for item in quote_sources if item["id"] == issue_id}
            source_match = bool(sources) and all(str(value) in available for value in sources)
            if (not (source_match or _open_source(packet, issue_id, disposition.get("evidence")))
                    or not str(disposition.get("reason") or "").strip()):
                raise ValueError(f"第 {number} 项缺原文反证或结论说明。")
        return []

    confirmed = run_json_task(client, purpose="free_exam_open_adjudicate", model=model, max_repairs=1, temperature=0,
        messages=[{"role": "system", "content": examine + "独立复判前次问题。直接核题面是否回答了投诉。"
                   "能引用原文反证才取消该项；证据不足仍退回。其他真实缺陷也应报告。"
                   '确认退回时可在该项给 "source":[片段编号]，由程序逐字取回证据。'
                   '确认题令与评分冲突请加 "conflict":true 并同时引用 student、rubric 的片段。'
                   '如全部不成立，再增加 "dismissed":[{"issue":前次问题序号,"source":可引用片段的编号,"reason":"反证说明"}]。'
                   '可引用同一题的单个片段编号或多个编号的数组，也可用 "evidence" 提供逐字原文短引。'
                   + contract},
                  {"role": "user", "content": encode({**packet, "前次问题": issues, "可引用片段": quote_sources})}],
        validate=adjudicate).data
    if confirmed:
        raise ValueError("；".join(f"第 {issue['id']} 题：{issue['problem']}（证据：{issue['evidence'] or '尚待复核'}）"
                                  for issue in confirmed[:5]))
    return list(dict.fromkeys((model, grader)))


def _marked_sample_lengths(text):
    samples = []
    pattern = (r"(?ms)^[ \t]*(?:【)?满分(?:样答|示例)[一二12](?:[（(][^\n）)]*[）)])?(?:】)?[ \t]*[：:]?[ \t]*"
               r"(.*?)(?=^[ \t]*(?:【|满分|部分分|评分补充|评分边界|不得分|低分|零分)|\Z)")
    for sample in re.findall(pattern, text):
        lines = [re.split(r"[（(]\s*正文", line)[0].strip() for line in sample.strip().splitlines()]
        lines = [line for line in lines if line and not re.search(r"[\u3400-\u9fff]", line)]
        if lines and re.fullmatch(r"Dear .+[,，]", lines[0].strip(), re.I):
            lines.pop(0)
        if lines and lines[-1].strip().casefold() == "li hua":
            lines.pop()
        if lines:
            samples.append(len(" ".join(lines).split()))
    return samples


_SALUTATION = re.compile(r"^Dear [^,，\n]+[,，]\s*", re.I)
_SIGNOFF = re.compile(r"(?mi)^(?:Yours(?: sincerely| truly| faithfully)?|Best(?: wishes| regards)?|"
                      r"Sincerely|Love)[,，]?[ \t]*$")
_WRITING_MARKER = re.compile(r"(?m)^(开头|落款|结尾)[：:][ \t]*")


def _writing_body_count(sample, stem):
    markers = list(_WRITING_MARKER.finditer(stem))
    fixed = {m[1]: stem[m.end():(markers[i + 1].start() if i + 1 < len(markers) else len(stem))].strip()
             for i, m in enumerate(markers)}
    fixed = {kind: "\n".join(line for line in text.splitlines() if not re.search(r"[\u3400-\u9fff]", line))
             for kind, text in fixed.items()}
    clean = _SALUTATION.sub("", sample.strip())
    opening = " ".join(_SALUTATION.sub("", fixed.get("开头", "")).split())
    body = " ".join(clean.split())
    closing = " ".join((fixed.get("落款") or fixed.get("结尾", "")).split())
    if closing and (body == closing or body.endswith(" " + closing)):
        body = body[:-len(closing)].strip()
    elif signoff := _SIGNOFF.search(clean):
        body = " ".join(clean[:signoff.start()].split())
    if opening and (body == opening or body.startswith(opening + " ")):
        body = body[len(opening):].strip()
    return len(body.split())


def writing_sample_counts(question):
    """教师示例有明确边界时重算正文词数，排除题面给定开头与邮件首尾。"""
    text = question.get("explanation") or ""
    claim = re.compile(r"(?m)^[ \t]*[（(]正文(?:约|共|计)?\s*\d+\s*词[）)][ \t]*$")
    if not claim.search(text):
        return question
    pieces = re.split(r"(?m)(^【[^】]*(?:参考作答|样答|示例)[^】]*】[^\n]*\n)", text)
    for i in range(2, len(pieces), 2):
        chunk = pieces[i]
        marker = claim.search(chunk)
        if not marker:
            continue
        sample = chunk[:marker.start()].strip()
        actual = (f"（正文 {_writing_body_count(sample, question['stem'])} 词）"
                  if not re.search(r"[\u3400-\u9fff]", sample) else "")
        pieces[i] = chunk[:marker.start()] + actual + chunk[marker.end():]
    corrected = "".join(pieces)
    corrected = re.sub(r"(?m)^[-•*]?\s*(?:满分示例|满分样答|参考作答)(?:正文)?均[^\n]*词[^\n]*[。.]\s*$", "", corrected)
    return {**question, "explanation": corrected.rstrip()}


def _open_source(packet, question_id, evidence):
    if not isinstance(evidence, str) or len(evidence.strip()) < 2:
        return False
    turn = next((q for q in packet["题组"] if q["id"] == question_id), {})
    values = [packet["完整材料"], packet.get("本组学生题令", ""), turn.get("stem", ""), turn.get("评分说明", ""),
              *turn.get("answers", []), *turn.get("options", []),
              *packet["独立作答"].get(str(question_id), [])]
    key = " ".join(evidence.casefold().split())
    return any(key in " ".join(text.casefold().split()) for text in values if text)


def _open_issues(data, packet):
    ids = {str(item["id"]): item["id"] for item in packet["题组"]}
    if not isinstance(data, dict) or type(data.get("pass")) is not bool or not isinstance(data.get("issues"), list):
        raise ValueError("审阅须明确返回 pass 和 issues。")
    issues = data["issues"]
    if data["pass"] == bool(issues):
        raise ValueError("审阅结果不能同时通过并保留退回项，也不能无理由退回。")
    result = []
    for issue in issues:
        if (not isinstance(issue, dict) or str(issue.get("id")) not in ids
                or not str(issue.get("problem") or "").strip()):
            raise ValueError("每项退回须有本题组题号及可检查问题。")
        ident = ids[str(issue["id"])]
        evidence = issue.get("evidence")
        if "student_quote" in issue or "rubric_quote" in issue:
            item = next(q for q in packet["题组"] if q["id"] == ident)
            snippets = [issue.get("student_quote"), issue.get("rubric_quote")]
            originals = [packet["本组学生题令"] + " " + item["stem"],
                         " ".join([item["评分说明"], *item["answers"]])]
            if not all(isinstance(quote, str) and len(quote.strip()) >= 4 and
                       " ".join(quote.casefold().split()) in " ".join(original.casefold().split())
                       for quote, original in zip(snippets, originals)):
                evidence = ""
        result.append({"id": ident, "problem": str(issue["problem"])[:300],
                       "evidence": evidence[:250] if _open_source(packet, ident, evidence) else ""})
    return result


def _writing_trial_scores(data, packet):
    scores = data.get("scores")
    if isinstance(scores, list) and len(packet["独立作答"]) == 1:
        # A single-question packet has only one possible owner. All three quotations
        # must still match the corresponding independent answers in order.
        scores = {next(iter(packet["独立作答"])): scores}
    if not isinstance(scores, dict) or set(scores) != set(packet["独立作答"]):
        raise ValueError("作文须按实际题号逐份试评两份合规作答和一份边界作答。")
    for question in packet["题组"]:
        key = str(question["id"])
        rows = scores[key]
        if not isinstance(rows, list) or len(rows) != 3:
            raise ValueError("作文须提供三份独立作答各自的试评分。")
        rubric = [question["评分说明"], *question["answers"]]
        for index, (row, answer) in enumerate(zip(rows, packet["独立作答"][key]), 1):
            if not isinstance(row, dict):
                raise ValueError(f"第 {index} 份试评分须包含分数和依据。")
            sources = packet.get("试评分引用编号从1起", {}).get(key)
            if sources:
                for field, ref, choices in (("quote", "sample_index", sources["samples"][index-1]),
                                            ("rubric_quote", "rubric_index", sources["rubric"])):
                    choice = row.get(ref)
                    if field not in row and type(choice) is int and 1 <= choice <= len(choices):
                        row[field] = choices[choice-1]
            score, quote, rule, reason = (row.get(k) for k in ("score", "quote", "rubric_quote", "reason"))
            if type(score) not in (int, float) or not 0 <= score <= packet["每题分值"]:
                raise ValueError(f"第 {index} 份的 score 须为 0 到 {packet['每题分值']} 的数字。")
            if not isinstance(quote, str) or not quote.strip() or quote.strip() not in answer:
                raise ValueError(f"第 {index} 份的 quote 须逐字复制该份独立作答中的一小段连续原文。")
            if not isinstance(rule, str) or not rule.strip() or not any(rule.strip() in value for value in rubric):
                raise ValueError(f"第 {index} 份的 rubric_quote 须逐字复制该题教师 answers 或评分说明中的连续原文。")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError(f"第 {index} 份的 reason 须说明该分数的给分依据。")
    return scores


def _reserve_contract(section):
    return {"review_protocol": 3, "score": section["score_each"], "rule": section["rule"],
            "direction": student_direction(section),
            "required_points": section.get("required_points", []), "theme": section.get("theme", ""),
            **({"objective_review_protocol": OBJECTIVE_REVIEW_PROTOCOL}
               if section["qtypes"][0] != "writing" else {"writing_trial_protocol": 1})}


def _exam_receipt(section, group):
    return {"standard": ASSESSMENT_STANDARD_ID, "section": section["id"], "contract": _reserve_contract(section),
            "versions": [[q["id"], q["revision"]] for q in group]}


def _already_reviewed(section, group):
    receipt = _exam_receipt(section, group)
    for q in group:
        record = (q.get("verify_info") or {}).get("exam_review") or {}
        if record.get("receipt") != receipt or len(set(record.get("models", []))) < 2:
            return False
    return True


def _complete_cloze(db_path, client, brief, section, items, redact):
    from tutoros.module_export import PASSAGE_BLANK
    from tutoros.free_supply import save_paper_candidates
    from tutoros.prep import replace_text

    body = items[0]["passage_body"]
    present = {q["no"] for q in items}
    blanks = {int(m[1] or m[2]) for m in PASSAGE_BLANK.finditer(body)}
    target = set(range(1, section["count"] + 1))
    missing = sorted(target - present)
    append = sorted(target - blanks)
    if not missing or not present <= blanks or append and append != list(range(max(blanks) + 1, section["count"] + 1)):
        raise ValueError("原文空位顺序无法与题号对应，已保留原稿。")

    def validate(data):
        if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
            raise ValueError("未获得缺位对应的选项。")
        tail = str(data.get("continuation") or "").strip()
        if append:
            if [int(m[1] or m[2]) for m in PASSAGE_BLANK.finditer(tail)] != append:
                raise ValueError("续段空号须与待补位置一一对应。")
        else:
            tail = ""
        rows = {}
        for raw in data["questions"]:
            if not isinstance(raw, dict) or raw.get("no") not in missing:
                continue
            no = raw["no"]
            tags = raw.get("points")
            tags = [p for p in tags if p in section["points"]] if isinstance(tags, list) else []
            q = validate_question({**raw, "qtype": "cloze", "stem": f"第{no}空", "points": tags or section["points"][:1]})
            if isinstance(raw.get("answer_text"), str):
                q["answer_text"] = raw["answer_text"]
            rows[no] = q
        if set(rows) != set(missing):
            raise ValueError("新选项未填齐指定缺位，保留原版。")
        return [rows[n] for n in missing], tail

    packet = {"教学要求": brief, "已有全文": body, "已有选项": [[q["no"], q["options"]] for q in items],
              "需补选项的空号": missing, "只在续段新增的空号": append, "可用知识点": section["points"]}
    rows, tail = run_json_task(client, purpose="free_exam_section", max_repairs=0, messages=[
        {"role": "system", "content": "保留原篇原文和原空。只为指定空提供四个选项、正确字母及原文依据。"
         "需要新增空位时，在 continuation 写一个自然衔接原故事的简短续段，按给定编号标 (13) ____ 等，不复制原文。"
         "无需新空则 continuation 为空。仅返回 JSON {continuation, questions:[{no,options,answers,answer_text,points,explanation}]}。"
         + teaching_guidance(db_path,"english",["cloze"]) + skill_prompt(stage_context(db_path, "draft", ("cloze",)))},
        {"role": "user", "content": json.dumps(replace_text(packet, redact), ensure_ascii=False)}],
        validate=validate).data
    extra = save_paper_candidates(db_path, client, rows, {"kind": "cloze", "body": body},
                                  shared_with=items[0]["passage_id"], continuation=tail)
    return sorted([*items, *extra], key=lambda q: q["no"])


def _reading_groups(items):
    groups = {}
    for question in items:
        groups.setdefault(question["passage_id"], []).append(question)
    return groups


def resolve_reading_slots(section, items, *, brief=""):
    """Attach existing passage IDs to the plan. An incomplete legacy layout can be inferred only uniquely."""
    _, requested = exam_themes(brief)
    legacy = {str(int(number) - 1): theme for number, theme in section.get("passage_themes", {}).items()}
    section["slot_themes"] = {**legacy, **requested, **section.get("slot_themes", {})}
    plan = _reading_plan(section)
    saved = {slot["passage_slot"]: slot.get("passage_id") for slot in section.get("reading_slots", [])}
    grouped = _reading_groups(items)
    swapped = {q["swap_from_passage_id"]: q["passage_id"] for q in items if q.get("swap_from_passage_id")}
    bindings = {slot: swapped.get(pid, pid) for slot, pid in saved.items() if swapped.get(pid, pid) in grouped}
    if not bindings and grouped and not any(saved.values()):
        if len(grouped) == len(plan):
            placements = [range(len(plan))]
        else:
            placements = [indices for indices in combinations(range(len(plan)), len(grouped))
                          if all(len(grouped[pid]) <= plan[slot]["count"]
                                 for slot, pid in zip(indices, grouped))]
        if len(placements) == 1:
            bindings = dict(zip(placements[0], grouped))
    unresolved = len(bindings) != len(grouped)
    section["reading_slots_unresolved"] = unresolved
    section["reading_slots"] = [
        {**slot, "passage_id": pid, "actual_items": len(grouped.get(pid, ()))}
        for slot in plan for pid in (bindings.get(slot["passage_slot"]),)
    ]
    return section["reading_slots"]


def reading_slot_label(slot):
    return f"阅读 {chr(ord('A') + slot)} 篇"


def fill_section(db_path, client, brief, section, items, groups, reserved, prior, progress, redact, *, original=False,
                 revision_evidence="", reserve_after=1, attempts=2):
    from tutoros.free_supply import complete_reading_passage, save_paper_candidates
    from tutoros.session_prep import _ref

    items = list(items)
    references = {ref["id"]: ref for ref in section.get("questions", [])}
    count = section["count"] - len(items)
    passages = section["passage_count"] - len({q["passage_id"] for q in items if q.get("passage_id")})
    bank = []
    reading = section["id"] == "reading"
    history = section.setdefault("recovery", [])
    section["reason"] = ""
    if reading:
        slots = resolve_reading_slots(section, items, brief=brief)
        grouped = _reading_groups(items)
        if section["reading_slots_unresolved"]:
            section["reason"] = "旧稿中的现有语篇无法唯一对应篇号，已保留原题。"
            history.append({"step": "确认阅读槽位", "reason": section["reason"]})
            return items
        for slot in slots:
            if slot["passage_id"] is not None:
                continue
            size = slot["count"]
            target = {**section, "count": size, "passage_count": 1, "theme": slot["theme"]}
            eligible = groups if not slot["theme"] else [g for g in groups if _already_reviewed(target, g)]
            matched = _pick_groups(target, eligible, reserved, original, size, 1)
            if matched:
                rows = matched[0]
                slot.update(passage_id=rows[0]["passage_id"], actual_items=len(rows))
                grouped[rows[0]["passage_id"]] = rows
                reserved.update(q["id"] for q in rows)
                bank.append(rows)
    else:
        eligible = groups if not section.get("theme") else [g for g in groups if _already_reviewed(section, g)]
        bank = _pick_groups(section, eligible, reserved, original, count, passages) if count > 0 else []
    picked = [q for group in bank for q in group]
    section["bank_items"] = section.get("bank_items", 0) + len(picked)
    if section["passage_count"]:
        section["bank_passages"] = section.get("bank_passages", 0) + len(bank)
    items.extend(picked)
    count -= len(picked)
    passages -= len(bank) if section["passage_count"] else 0
    if section["id"] == "cloze" and count > 0 and items and not passages:
        try:
            items = _complete_cloze(db_path, client, brief, section, items, redact)
        except (AITaskError, LLMError, ValueError) as exc:
            section["reason"] = str(exc)[:480]
            history.append({"step": "补原篇缺空", "reason": section["reason"]})
    if reading:
        work = [(slot, slot["count"] - slot["actual_items"]) for slot in slots if slot["actual_items"] < slot["count"]]
    elif section["passage_count"]:
        work = [(None, count // passages + (n >= passages - count % passages)) for n in range(passages)]
    else:
        work = [(None, count)] if count > 0 else []
    for index, (slot, size) in enumerate(work, 1):
        target = {**section, "questions": []}
        group_note = {}
        title = section["title"]
        if slot:
            number = slot["passage_slot"]
            title = reading_slot_label(number)
            group_note = {"passage_slot": number}
            target.update(passage_slot=number, passage_number=number + 1, theme=slot["theme"],
                          passage_count=1, count=slot["count"], items_per_passage=slot["count"])
            for key in ("reading_slots", "slot_themes", "passage_themes", "recovery"):
                target.pop(key, None)
            covered = {p for q in items for p in q["points"]}
            target["required_points"] = sorted({"R01.2", "R01.3"} - covered) if index == len(work) else []
        progress(f"正在编写 · {title}（{index}/{len(work)}）")
        if slot and (pid := slot["passage_id"]) is not None:
            original_group = grouped[pid]
            try:
                added = complete_reading_passage(db_path, client, brief, target, original_group, redact)
                original_group.extend(added)
                items.extend(added)
                slot["actual_items"] = len(original_group)
                history.append({"step": "补原篇缺问", "result": f"新增 {len(added)} 题。", **group_note})
            except (AITaskError, LLMError, ValueError) as exc:
                section["reason"] = str(exc)[:480]
                history.append({"step": "补原篇缺问", "reason": section["reason"], **group_note})
            continue
        draft, body = [], ""
        for attempt in range(attempts):
            if attempt and section["id"] == "cloze" and draft:
                # Spend the existing repair attempt on the missing slots of the retained story.
                try:
                    saved = save_paper_candidates(db_path, client, draft, {"kind": "cloze", "body": body})
                    if saved:
                        items.extend(saved)
                        draft = []
                        items = _complete_cloze(db_path, client, brief, section, items, redact)
                        if len(items) == section["count"]:
                            section["reason"] = ""
                except (AITaskError, LLMError, ValueError) as exc:
                    section["reason"] = str(exc)[:480]
                    history.append({"step": "补原篇缺空", "reason": section["reason"]})
                break
            try:
                candidate, text = _draft_group(db_path, client, brief, target, size, [*prior, *items], redact,
                                               rejection=section["reason"] if attempt else revision_evidence)
                if len(candidate) > len(draft):
                    draft, body = candidate, text
                if len(draft) >= size:
                    section["reason"] = ""
                    break
                section["reason"] = f"本组应有 {size} 题，实际取得 {len(draft)} 题。只补足这一组。"
            except (AITaskError, LLMError, ValueError) as exc:
                section["reason"] = str(exc)[:480]
                cause = exc.__cause__
                if not isinstance(cause, json.JSONDecodeError) and not any(marker in section["reason"] for marker in (
                        "须提供", "占位符", "原文没有第", "词框中的原词",
                        "词框答案无法形成", "未取得完整输出", "被截断")):
                    history.append({"step": "补编", "reason": section["reason"], **group_note})
                    break
            history.append({"step": "补编" if not attempt else "单组结构补修", "reason": section["reason"], **group_note})
            budget = getattr(client, "exam_budget", None)
            if budget is None or budget.remaining() <= reserve_after + len(work) - index:
                break
        if draft:
            if target["id"] == "grammar" and body:
                budget = getattr(client, "exam_budget", None)
                if budget is None or budget.remaining() > reserve_after + len(work) - index:
                    try:
                        draft, body, repaired = repair_grammar_slots(client, draft, body, redact)
                    except (AITaskError, LLMError, ValueError) as exc:
                        history.append({"step": "语法填空局部修订", "reason": str(exc)[:480]})
                    else:
                        if repaired:
                            history.append({"step": "语法填空局部修订",
                                            "result": "已修第 " + "、".join(map(str, repaired)) + " 空。"})
            if body and any(_repeated_material(body, text) for text in
                            dict.fromkeys(q.get("passage_body") for q in [*prior, *items]) if text):
                history.append({"step": "材料复核提示", "result": "与其他语篇有重复，请老师核对。"})
            passage = {"kind": section["qtypes"][0], "body": body} if body else None
            try:
                saved = save_paper_candidates(db_path, client, draft, passage)
                items.extend(saved)
                if slot and saved:
                    pid = saved[0]["passage_id"]
                    slot.update(passage_id=pid, actual_items=len(saved))
                    grouped[pid] = saved
            except ValueError as exc:
                section["reason"] = str(exc)[:480]
                history.append({"step": "保存卷内候选", "reason": section["reason"]})
    if reading:
        items = [q for slot in slots for q in grouped.get(slot["passage_id"], ())]
    reserved.update(q["id"] for q in items)
    section["questions"] = [(references[q["id"]] if q["id"] in references else
                            {**_ref(q), "free_exam": section["id"]}
                             if (q.get("verify_info") or {}).get("origin") == "free_exam" else _ref(q)) for q in items]
    section["actual_items"] = len(items)
    section["actual_passages"] = len({q["passage_id"] for q in items if q.get("passage_id")})
    return items


def exam_gaps(material):
    if "exam_spec" not in material:
        return []
    returned = {f["question_id"] for f in material.get("quality_findings", [])}
    return [b for c in material["chapters"] for b in c["blocks"]
            if b.get("id") and (len({r["id"] for r in b["questions"]} - returned) < b["count"]
                                or b.get("actual_passages", 0) < b["passage_count"]
                                or any(s.get("actual_items", s["count"]) < s["count"]
                                       for s in b.get("reading_slots", []))
                                or exam_teacher_returns(material, b))]



def exam_teacher_returns(material, block):
    if block.get("id") not in ("reading", "cloze"):
        return []
    ids = {ref["id"] for ref in block["questions"]}
    returns = [(int(match[1]), issue) for review in material.get("reviews", [])
               for issue in review.get("release_issues", [])
               if (match := re.match(r"^题库 #(\d+)：(?:教师解析或举证评分待修|同步修订选项 [A-H] 与教师解析)。", issue))
               and int(match[1]) in ids]
    if block.get("id") == "cloze":
        refs = {r["id"]: r for r in block["questions"]}
        for f in material.get("quality_findings", []):
            qid = f["question_id"]
            if qid not in refs or f.get("scope") != "question" or f.get("alternative") not in list("ABCD"):
                continue
            index = ord(f["alternative"]) - 65
            if order := refs[qid].get("option_order"):
                index = order.index(index)
            returns.append((qid, f"题库 #{qid}：同步修订选项 {chr(65+index)} 与教师解析。{f['reason']}。证据：{f['evidence']}"))
    return returns


def require_exam_contract(material, by_id=None):
    spec = material.get("exam_spec", {})
    if not (sections := spec.get("sections")):
        return
    blocks = [block for chapter in material["chapters"] for block in chapter["blocks"]]
    required = {section["id"]: section for section in sections}
    actual = {block.get("id"): block for block in blocks}
    seen = set()
    for ident, section in required.items():
        block = actual.get(ident)
        if not block or len({r["id"] for r in block.get("questions", [])}) < section["count"]:
            raise ValueError(f"试卷未配齐：{section['title']}需要 {section['count']} 题。")
        ids = {r["id"] for r in block.get("questions", [])}
        if len(ids - seen) < section["count"]:
            raise ValueError(f"试卷未配齐：{section['title']}重复使用前一板块的题。")
        seen.update(ids)
        if section["passage_count"] and block.get("actual_passages", 0) < section["passage_count"] and by_id is None:
            raise ValueError(f"试卷未配齐：{section['title']}缺共享材料。")
        if by_id is not None:
            items = [by_id.get(r["id"], {}) for r in block["questions"]]
            if len({q["passage_id"] for q in items if q.get("passage_id")}) < section["passage_count"]:
                raise ValueError(f"试卷未配齐：{section['title']}的共享材料与原要求不符。")


def attach_exam_themes(material, brief):
    if not material.get("exam_spec") or not (spec := exam_spec(brief, minutes=material.get("minutes"))):
        return
    themes = {s["id"]: s["theme"] for s in spec["sections"] if s.get("theme")}
    require_email = spec["sections"][-1].get("writing_format") == "email"
    if require_email:
        for section in material["exam_spec"]["sections"]:
            if section["id"] == "writing" and section.get("writing_format") != "email":
                section.update(writing_format="email", rule=section["rule"] + EMAIL_RULE)
    for chapter in material["chapters"]:
        for block in chapter["blocks"]:
            if block.get("id") == "vocab_a":
                block["student_direction"] = student_direction(block)
            if (theme := themes.get(block.get("id"))) and block.get("theme") != theme:
                block.update(theme=theme, theme_needs_review=True,
                             reason=f"既有题组尚未按指定题材「{theme}」复核。")
            if require_email and block.get("id") == "writing" and block.get("writing_format") != "email":
                block.update(writing_format="email", rule=block["rule"] + EMAIL_RULE, theme_needs_review=True,
                             reason="既有写作题组尚未按邮件任务复核。")


def gap_line(block):
    actual = block.get("actual_items", 0)
    count = block["count"]
    score = block["score_each"]
    part = f"{block.get('actual_passages', 0)}/{block['passage_count']} 篇，" if block["passage_count"] else ""
    return f"{block['title']} · {part}{actual}/{count} 题，{actual * score:g}/{count * score:g} 分"


def _finish(material, by_id):
    for chapter in material["chapters"]:
        block = chapter["blocks"][0]
        block.pop("content_gap", None)
        if block["id"] == "reading" and block.get("actual_items") == block["count"]:
            questions = [by_id[q["id"]] for q in block["questions"]]
            required = {"R01.2", "R01.3"}
            if not required <= {p for q in questions for p in q["points"]}:
                block["content_gap"] = "阅读还缺主旨或结构题、跨句推断题中的至少一类。"
    material["scored_total"] = sum(b.get("score_each", 0) * b.get("actual_items", 0)
                                   for c in material["chapters"] for b in c["blocks"])
    return material


def build_exam(db_path, client, brief, spec, groups, progress, redact):
    material = plan_exam(spec)
    reserved, prior, section_items = set(), [], {}
    if not spec["constraints"]:
        blocks = [chapter["blocks"][0] for chapter in material["chapters"]]
        for index, block in enumerate(blocks):
            planned = 1 + sum(later["passage_count"] or 1 for later in blocks[index + 1:])
            items = fill_section(db_path, client, brief, block, [], groups, reserved, prior, progress, redact,
                                 original=spec["original"], reserve_after=planned)
            section_items[block["id"]] = items
            prior.extend(items)
        budget = getattr(client, "exam_budget", None)
        for block in blocks:
            if budget is None or budget.remaining() <= 1:
                break
            if block["questions"]:
                continue
            reason = "只补这一缺失的板块。" + block.get("reason", "")
            items = fill_section(db_path, client, brief, block, [], groups, reserved, prior, progress, redact,
                                 original=spec["original"], revision_evidence=reason, attempts=1)
            section_items[block["id"]] = items
            prior.extend(items)
    from tutoros.free_prep import review_paper

    by_id = {q["id"]: q for items in section_items.values() for q in items}
    review_paper(client, material, by_id, redact, progress, db_path=db_path)
    return _finish(material, by_id)


def revise_exam(db_path, client, brief, material, target, by_id, groups, progress, redact):
    from tutoros.free_revision import (_active_findings, _chapter_findings, _finding_target, _findings_text,
                                      _POSITION, _repair_choice_positions, _repair_reading_ref, _repair_named_options)
    from tutoros.session_prep import paper_question_view

    revised = deepcopy(material)
    chapter = next((c for c in revised["chapters"] if c["blocks"] and c["blocks"][0].get("id") == target), None)
    if not chapter:
        raise ValueError("这份稿件没有指定板块。")
    block = chapter["blocks"][0]
    old = [by_id[ref["id"]] for ref in block["questions"]]
    if target == "reading":
        resolve_reading_slots(block, old, brief=brief)
    # Legacy papers may only have saved one of the teacher's theme preferences.
    themes, slot_themes = exam_themes(brief)
    for plan in revised["exam_spec"].get("sections", ()):
        ident = plan["id"]
        if theme := themes.get(ident):
            plan.setdefault("theme", theme)
        if ident == "reading" and plan["passage_count"]:
            saved_themes = plan.get("slot_themes", {})
            if target == ident:
                saved_themes = {**saved_themes, **block["slot_themes"]}
            plan["slot_themes"] = {**slot_themes, **saved_themes}
            plan["reading_slots"] = _reading_plan(plan)
        if ident == target and plan.get("theme"):
            block.setdefault("theme", plan["theme"])
    previous = deepcopy(block)
    findings = _chapter_findings(revised, chapter)
    block.pop("revision_failure", None)
    if teacher_returns := exam_teacher_returns(revised, block):
        accepted = set()
        by_id = dict(by_id)
        grouped_options = {}
        if target == "cloze":
            for qid, issue in teacher_returns:
                match = re.match(r"题库 #\d+：同步修订选项 ([A-D]) 与教师解析。", issue)
                if match and match[1] not in by_id[qid]["answers"]:
                    grouped_options[qid] = (by_id[qid], ord(match[1]) - 65, issue)
            try:
                patches, pending = _repair_named_options(client, grouped_options, redact) if grouped_options else ({}, {})
            except (AITaskError, LLMError, ValueError) as exc:
                patches = {}
                pending = {qid: str(exc)[:250] for qid in grouped_options}
            block["option_repair_results"] = [{"id": qid, "status": "已改" if qid in patches else pending[qid]}
                                              for qid in grouped_options]
            if pending:
                block["revision_failure"] = "；".join(f"题库 #{qid}：{note}" for qid, note in pending.items())
        for ref in block["questions"]:
            qid = ref["id"]
            issues = [issue for ident, issue in teacher_returns if ident == qid]
            if not issues:
                continue
            try:
                if target == "cloze":
                    if qid not in patches:
                        continue
                    patch = patches[qid]
                    if receipt := next((f for f in findings if f["scope"] == "question" and f["question_id"] == qid), None):
                        patch["resolved_return"] = receipt["created_at"]
                    issues = [grouped_options[qid][2]]
                else:
                    patch = _repair_reading_ref(client, by_id[qid], issues, redact)
            except (AITaskError, LLMError, ValueError) as exc:
                block["revision_failure"] = f"题库 #{qid} 仍待修订。{str(exc)[:250]}"
                continue
            ref.update(patch)
            by_id[qid] = paper_question_view(by_id[qid], ref)
            accepted.update(issues)
        for row in revised["reviews"]:
            for field in ("issues", "release_issues"):
                if field in row:
                    row[field] = [i for i in row[field] if i not in accepted]
        if "quality_findings" in revised:
            revised["quality_findings"] = _active_findings(revised["quality_findings"], revised)
        return _finish(revised, by_id)
    if not findings and block not in exam_gaps(revised):
        raise ValueError("指定板块没有待补缺位或教师退回记录。")

    budget = getattr(client, "exam_budget", None)
    remaining_before = budget.remaining() if budget is not None else None
    missed = [reading_slot_label(slot["passage_slot"]) for slot in previous.get("reading_slots", [])
              if slot["actual_items"] < slot["count"]] if not previous.get("reading_slots_unresolved") else []

    def report_no_progress():
        remaining = budget.remaining() if budget is not None else None
        revised.setdefault("exam_repair_failures", []).append({
            "target": "、".join(missed) or block["title"],
            "used": remaining_before - remaining if remaining is not None else None,
            "remaining": remaining, "added": 0,
        })

    def retain_previous(reason):
        recovery = [*block.get("recovery", []), {"step": "保留上一版", "reason": reason}]
        pending_writing = block.get("pending_writing")
        block.clear()
        block.update(previous, recovery=recovery, revision_failure=reason, reason=reason)
        if pending_writing:
            block["pending_writing"] = pending_writing
        report_no_progress()
        return _finish(revised, by_id)

    if findings and all(f["scope"] == "combination" and _POSITION.search(f["reason"]) for f in findings):
        reordered = dict(by_id)
        if not _repair_choice_positions(chapter, reordered, [{"release_issues": _findings_text(findings)}]):
            return retain_previous("未能在保持原选项语义的前提下打破位置规律，已保留上一版待复核。")
        revised["quality_findings"] = [f for f in revised["quality_findings"] if f not in findings]
        return _finish(revised, reordered)

    rejected = {_finding_target(f)[0] for f in findings}
    rejected_groups = {q["passage_id"] or -q["id"] for q in old if q["id"] in rejected}
    kept = [q for q in old if (q["passage_id"] or -q["id"]) not in rejected_groups]
    try:
        items = fill_section(db_path, client, brief, block, kept, groups, set(by_id), list(by_id.values()), progress, redact,
                             original=material["exam_spec"]["original"], revision_evidence="；".join(_findings_text(findings))[:520])
    except (AITaskError, LLMError, ValueError) as exc:
        return retain_previous(f"替题未完成，已保留上一版。{str(exc)[:420]}")
    fresh_items = {q["id"]: q for q in items}
    added = fresh_items.keys() - {q["id"] for q in old}
    newly_removed = {q["id"] for q in old} - fresh_items.keys()
    if rejected & fresh_items.keys() or (newly_removed and (
            len(items) < len(old) or block["actual_passages"] < previous.get("actual_passages", 0))):
        return retain_previous("已退回题组尚无同规格合格替题，已保留上一版。" + block["reason"])
    if not added:
        report_no_progress()

    if rejected_groups and target != "reading":
        # Replace a rejected group in its original slot when there is an equivalent-sized group.
        kept_ids = {q["id"] for q in kept}
        additions = [list(rows) for _, rows in groupby((q for q in items if q["id"] not in kept_ids),
                                                     key=lambda q: q["passage_id"] or -q["id"])]
        ordered = []
        for _, rows in groupby(old, key=lambda q: q["passage_id"] or -q["id"]):
            group = list(rows)
            if all(q["id"] in kept_ids for q in group):
                ordered.extend(group)
            elif (index := next((i for i, part in enumerate(additions) if len(part) == len(group)), None)) is not None:
                ordered.extend(additions.pop(index))
        ordered.extend(q for group in additions for q in group)
        refs = {ref["id"]: ref for ref in block["questions"]}
        block["questions"] = [refs[q["id"]] for q in ordered]
    revised_items = {**by_id, **fresh_items}
    if "quality_findings" in revised:
        revised["quality_findings"] = _active_findings(revised["quality_findings"], revised)
    if len(items) > len(old) and not exam_gaps(revised):
        from tutoros.free_prep import review_paper

        revised["reviews"] = [row for row in revised["reviews"] if row["chapter"] != "整卷核键"]
        review_paper(client, revised, revised_items, redact, progress, db_path=db_path)
    return _finish(revised, revised_items)
