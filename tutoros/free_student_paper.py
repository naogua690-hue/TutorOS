"""Release checks for a new independent written practice draft."""
from collections import defaultdict
import re

from tutoros.exam_standard import item_gives_grammar_away
from tutoros.free_form_constraints import (agreement_choice_needed, agreement_cross_format_repeats, form_group_issues,
                                           form_task_problem, lock_form_constraints)


WRITTEN_PRACTICE_RULE = (
    "老师要的是学生独立完成的书面练习。教材单元是内容范围，除非老师要求，不增加词语默写、"
    "课堂导入、同伴口语、展示、离堂活动。需要单元内容和语法复习时各自有有效书面练习。"
    "“带一点复习”用一个紧凑题组，避免把同一语法拆成多节。普通单元练习未要求写作时不另加作文。"
    "综合辨析用中性组首题令，例如“用括号中所给词的适当形式填空”。不要按时态分组暗示答案。"
    "把真正作答所需的事实写入英文，保留翻译题的中文原文和必要词根。依赖语篇的题须把完整语篇和配套题一起放入。"
    "写作应给出交际角色、读者、目的、要传达的信息和合理篇幅，并写教师评分条件及可接受的不同作答。"
)
_EDITORIAL_GRAMMAR_CUE = re.compile(
    r"^(?:用(?:一般现在时|一般过去时|过去进行时|现在完成时)(?:补全|填写|完成)"
    r"|用括号内动词表达所标过去时刻正在进行的动作"
    r"|这是[^。\n]{1,25}(?:固定安排|日常安排|日常习惯)"
    r"|介绍[^。\n]{1,25}(?:日常安排|日常习惯))"
)
_WRITING = re.compile(r"小写作|书面表达|写作|作文")
_ONE_WORD_PER_BLANK = re.compile(r"每空(?:限|只)?(?:填(?:写)?)?(?:一|1)(?:个)?(?:英文|英语)?(?:单词|词)")
_PAST_FORM_CUE = re.compile(r"填(?:入)?括号(?:中|内)?(?:动词|所给词)(?:的)?过去式")
GIVEN_WORD_DIRECTION = "用括号中所给词的适当形式填空。"
MIXED_TENSE_DIRECTION = "阅读短文，用括号中所给词的适当形式填空。只用一般现在时、一般过去时或过去进行时。"
_AMOUNT = r"([1-9]\d?|[一二两三四五六七八九十])"
_READING_AMOUNT = re.compile(_AMOUNT + r"\s*篇\s*(?:的\s*)?(?:英语\s*)?(阅读(?:理解)?|完形(?:填空)?)")
_QUESTIONS_PER_PASSAGE = re.compile(r"(?:每(?:一)?篇|各)\s*" + _AMOUNT + r"\s*(?:道|小|个)?(?:题|空|问)")


def has_given_word(stem):
    return bool(re.search(r"_{2,}\s*[（(][A-Za-z]+(?:[ -][A-Za-z]+)*[）)]", stem))


def lock_given_word_direction(block):
    if (block.get("qtypes") == ["fill"]
            and re.search(r"括号(?:中|内)?(?:的)?(?:所给|给出|动词|词根)",
                          block["title"] + " " + block.get("student_direction", ""))):
        block["given_words_only"] = True
        block.pop("completion", None)


def independent_request(brief):
    text = _positive_requirements(brief)
    if re.search(r"两人(?:一组|对话|互动|练习)|同桌|搭档|口语(?:展示|练习|对话|活动)|"
                 r"课堂导入|离堂检测|课上展示", text):
        return False
    return bool(task_passage_size(text) or (_READING_AMOUNT.search(text) and _QUESTIONS_PER_PASSAGE.search(text))
                or re.search(r"(?:来|给|练|出|做)[^。；，\n]{0,8}\d+\s*(?:道|小?题)|独立(?:完成|作答|书面)|书面|笔试|试卷|整卷|(?:课内|教材)?单元(?:练习|训练|小测)|"
                          r"(?:综合)?语法(?:练习|训练)|(?:出|给|做|布置)[^。；\n]{0,35}(?:练习|小测|测试)|"
                          r"综合(?:练习|填空)|小写作|(?:时态|Unit\s*\d+)[^。；\n]{0,18}(?:练习|复习)|"
                          r"(?:课内|教材)[^。]{0,18}单元[^。]{0,20}(?:复习|练习)", text))


def asked_for_word_quiz(brief):
    return bool(re.search(r"词测|默写|听写|单词(?:检测|小测)|词汇(?:检测|小测)|看中写英|看英写中|拼写练习",
                          _positive_requirements(brief)))


def compact_unit_review(plan, brief, anchor):
    """Keep a small requested review from becoming a second independent worksheet."""
    if not (anchor.get("单元编号") and re.search(r"(?:带|加|顺带)一点|少量复习", brief)
            and re.search(r"人称代词", brief) and re.search(r"\bbe\b", brief, re.I)):
        return
    requested_writing = bool(_WRITING.search(_positive_requirements(brief)))
    seen = set()
    chapters = []
    for chapter in plan["chapters"]:
        blocks = []
        for block in chapter["blocks"]:
            title = block["title"]
            qtypes = block.get("qtypes", [])
            if not requested_writing and ("writing" in qtypes or _WRITING.search(title)):
                continue
            label = chapter["title"] + " " + title
            targets = set()
            if block["type"] == "题库":
                points = block.get("points", [])
                if "人称代词" in label and "G05.1" in points:
                    targets.add("G05.1")
                if re.search(r"\bbe\b", label, re.I) and "G07.1" in points:
                    targets.add("G07.1")
            if targets:
                if targets <= seen:
                    continue
                block["count"] = min(block["count"], 10)
                seen.update(targets)
            blocks.append(block)
        if blocks:
            chapters.append({**chapter, "blocks": blocks})
    if chapters:
        plan["chapters"] = chapters


def _positive_requirements(brief):
    return re.sub(r"(?:不(?:要|用|需要|加)|无须|无需|别加)[^。；，、\n]{0,30}", "", brief)


def incompatible_activity(block):
    if block["type"] != "活动":
        return False
    text = block["title"] + "\n" + block["instruction"]
    return bool(re.search(r"两人一组|同桌|搭档|互相(?:介绍|问答)|口头展示|全班展示|课堂导入|离堂检测", text))


def writing_topic(brief):
    text = _positive_requirements(brief)
    relative = re.search(r"[表堂][兄弟姐妹]", text)
    if relative and re.search(r"推荐.{0,8}(?:去处|地方|景点|目的地)", text):
        return f"给{relative[0]}推荐去处"
    if "雨天运动会" in text:
        return "雨天运动会"
    if re.search(r"停电.{0,4}校园活动|校园活动.{0,12}停电", text):
        return "停电的校园活动"
    match = re.search(r"(?:用|围绕|关于)\s*([^，,。；;\n]{2,30}?)(?:做|出|写|编)(?:一|[1-9一二两三四五六七八九十])", text)
    if match and re.search(r"篇.{0,12}(?:填空|短文|练习)", text[match.end():]):
        return match[1].removesuffix("的场景").strip()
    return ""


def topic_visible(topic, text):
    if cousin_recommendation(topic):
        relative = topic[1:3]
        recipient = re.search(r"(?:给|向|告诉|回复)(?:你的?|自己(?:的)?)?" + relative +
                              r"|(?:to|tell|advise|email|reply to)\s+(?:your |my |a )?cousin\b"
                              r"|\byour cousin (?:wants to know|asks|is asking)", text, re.I)
        if not recipient:
            recipient = re.search(relative + r".{0,100}?(?:给|向|告诉|回复)[他她]|相约" + relative, text, re.S)
        return bool(recipient and not _different_writing_recipient(text)
                    and re.search(r"推荐|建议.{0,8}去|recommend|suggest|where to (?:go|visit)", text, re.I)
                    and re.search(r"去处|地方|地点|景点|目的地|去哪里|\bplace\b|where to (?:go|visit)|destination", text, re.I))
    if topic == "雨天运动会":
        return bool(re.search(r"雨|\brain(?:s|y|ed|ing)?\b", text, re.I)
                    and re.search(r"运动会|sports (?:day|meet(?:ing)?)", text, re.I))
    if topic == "停电的校园活动":
        return bool(re.search(r"停电|power (?:outage|cut|went out|failed)|lights went out|blackout", text, re.I)
                    and re.search(r"学校|校园|同学|school|campus|classmate", text, re.I))
    if topic and "跳蚤市场" in topic:
        return bool(re.search(r"跳蚤市场|\bflea market\b|second[- ]hand (?:market|sale)|\b(?:swap|reuse) fair\b", text, re.I))
    if topic and "义卖" in topic:
        return bool(re.search(r"义卖|charity (?:sale|fair|stall)|fundrais(?:er|ing)|donation (?:box|jar|table)|"
                              r"second[- ]hand books?|handmade cards?|sales? stall|our stall", text, re.I))
    return True


def cousin_recommendation(topic):
    return bool(topic and re.fullmatch(r"给[表堂][兄弟姐妹]推荐去处", topic))


def _different_writing_recipient(text):
    return bool(re.search(
        r"\b(?:write|reply|send (?:an? )?(?:email|message))\s+to\s+(?:Ms|Mr|Mrs|Dr)\b"
        r"|(?:给|向|写给)\s*(?:Ms|Mr|Mrs|Dr)\b", text, re.I))


def writing_matches(topic, instruction, material=""):
    if cousin_recommendation(topic):
        return topic_visible(topic, instruction) and not _different_writing_recipient(material)
    return topic_visible(topic, instruction + " " + material)


def standalone_theme(brief):
    if re.search(r"多少[钱元]|how much", brief, re.I) and re.search(r"多少个|how many", brief, re.I) and re.search(r"买东西|购物|买卖", brief):
        return "购物问价与数量"
    if not re.search(r"(?:每题|各题)独立作答", brief):
        return ""
    match = re.search(r"(?:^|[，,；;。])\s*(?:用|设在)?([^。，,；;\n]{2,24}?)的场景(?:[，,；;。]|$)", brief)
    return match[1].strip() if match else ""


def in_standalone_theme(block, question):
    if form_task_problem(block, question):
        return False
    if question.get("qtype") == "writing" and block.get("writing_topic"):
        return writing_matches(block["writing_topic"], question["stem"], question.get("passage_body") or "")
    if block.get("standalone_theme") == "购物问价与数量":
        stem = question["stem"]
        price = re.search(r"多少钱|价格|\d\s*元|[¥￥$£€]\s*\d|"
                          r"\b(?:yuan|dollars?|cents?|pounds?|prices?|costs?|pay|paid|afford)\b", stem, re.I)
        if not price and not re.search(r"购物|买|卖|顾客|商店|\b(?:buy|buys|buying|bought|sell|sells|selling|sold|shop|"
                                       r"shopping|shopkeeper|store|order|cashier|customer|market|for sale)\b", stem, re.I):
            return False
        options = question.get("options") or []
        expected = r"(?:much|many)" if price else "many"
        blank_after_how = re.search(r"\bhow\s+_{2,}", stem, re.I)
        blank_before_modifier = re.search(r"_{2,}\s+(much|many)\b", stem, re.I)
        for answer in question.get("answers", []):
            key = answer.strip().upper()
            if options and re.fullmatch("[A-E]", key) and (index := ord(key) - ord("A")) < len(options):
                answer = options[index]
            answer = answer.strip()
            if blank_after_how:
                if re.fullmatch(expected, answer, re.I):
                    return True
            elif blank_before_modifier:
                if answer.casefold() == "how" and re.fullmatch(expected, blank_before_modifier[1], re.I):
                    return True
            elif re.match(r"how\s+" + expected + r"\b", answer, re.I):
                return True
        return False
    return topic_visible(block.get("standalone_theme"), question["stem"])


def set_shopping_direction(block, *, rename=False):
    block["scoped_request"] = "给出买卖情境。学生根据题面判断如何用 How much 问价格，或用 How many 问可数数量。"
    if block.get("qtypes") == ["fill"]:
        block["student_direction"] = "根据购物情境补全问句。"
        if rename:
            block["title"] = "补全问句"


def requested_exercise_count(brief):
    text = _positive_requirements(brief)
    counts = re.findall(r"(?:给我来|再练|练|来|出|做)\s*([1-9]\d{0,2})\s*(?:道(?:小?题)?|小?题)", text)
    if len(counts) == 1 and len(re.findall(r"\d+\s*(?:道|小?题|空|篇)", text)) == 1:
        return int(counts[0])


def apply_reading_quota(material, brief, by_id=None):
    evidence_requested = re.search("依据|举证|证据", brief)
    separate_sheet = re.search(r"先.{0,30}(?:再|后)|分开发|分两页", brief)
    if evidence_requested and not separate_sheet:
        for chapter in material["chapters"]:
            for block in chapter["blocks"]:
                if block.get("evidence_first") and block.get("evidence_task"):
                    block.update(evidence_first=False, evidence_inline=True,
                                 student_direction="选择最佳答案，并在每题后写出原文依据。")
    numbers = "一二三四五六七八九十"
    matches = _READING_AMOUNT.findall(brief)
    per = _QUESTIONS_PER_PASSAGE.search(brief)
    if len(matches) != 1 or not per or "任务型" in brief or ("阅读" in brief and "完形" in brief):
        return
    def number(text):
        return int(text) if text.isdigit() else numbers.index(text.replace("两", "二")) + 1
    total, size = number(matches[0][0]), number(per[1])
    cloze = matches[0][1].startswith("完形")
    blocks = [b for c in material["chapters"] for b in c["blocks"] if b["type"] == "题库"
              and (("cloze" in b.get("qtypes", [])) if cloze else
                   (set(b.get("qtypes", [])) & {"reading", "choice"} and
                    ("reading" in b["qtypes"] or b.get("passage_count") or "阅读" in c["title"] + b["title"])))]
    if not blocks or len(blocks) > total:
        msg = f"请把{matches[0][1]}规划成全卷 {total} 篇，每篇 {size} 题。"
        if by_id is None:
            raise ValueError(msg)
        material["reading_quota_gap"] = msg
        return
    material.pop("reading_quota_gap", None)
    seen = set()
    for index, block in enumerate(blocks):
        target = total // len(blocks) + int(index < total % len(blocks))
        block.update(passage_count=target, items_per_passage=size, count=target * size)
        if not cloze and evidence_requested and not separate_sheet:
            block.update(evidence_first=False, evidence_inline=True,
                         student_direction="选择最佳答案，并在每题后写出原文依据。")
        if by_id is not None:
            refs = block.get("questions", [])
            counts = passage_item_counts((r["id"], by_id.get(r["id"], {})) for r in refs)
            valid = {p for p,n in counts.items() if p and n == size}
            block["actual_passages"] = len(valid)
            if len(valid) != target or len(refs) != target * size or seen & valid:
                block["topic_gap"] = f"{block['title']}应有 {target} 篇不同材料、每篇 {size} 题，实际 {len(counts)} 篇、{len(refs)} 题。"
            else:
                block.pop("topic_gap", None)
            seen.update(valid)


def passage_item_counts(questions):
    groups = defaultdict(set)
    for question_id, question in questions:
        groups[question.get("passage_id")].add(question_id)
    return {pid: len(ids) for pid, ids in groups.items()}


def task_passage_size(brief):
    size = r"([1-9]\d?|[一二三四五六七八九十])\s*(?:道|小)?题"
    match = re.search(size + r"的?任务型阅读", brief) or re.search(r"任务型阅读[，,（(：:\s]*(?:每篇|共|含)?\s*" + size, brief)
    if match:
        return int(match[1]) if match[1].isdigit() else "一二三四五六七八九十".index(match[1]) + 1


def reading_evidence_problem(question):
    body = question.get("passage_body")
    if not body or question.get("qtype") not in ("choice", "reading", "task"):
        return ""
    from tutoros.module_export import split_passage_notes
    paragraphs, _ = split_passage_notes(body)
    explanation = question.get("explanation") or ""
    for match in re.finditer(r"第\s*([1-9]\d*|[一二三四五六七八九十])\s*(?:自然)?段", explanation):
        text = match[1]
        number = int(text) if text.isdigit() else "一二三四五六七八九十".index(text) + 1
        if number > len(paragraphs):
            return f"解析引用第 {number} 段，学生正文只有 {len(paragraphs)} 段。"
    options = question.get("options", [])
    answers = question.get("answers", [])
    if len(answers) == 1 and re.fullmatch("[A-E]", answers[0]):
        pos = ord(answers[0]) - ord("A")
        if pos < len(options):
            comparison = re.search(r"\b(?:more effective|worked better) than ([a-z]+ing)\b", options[pos], re.I)
            if comparison:
                alternative = re.escape(comparison[1])
                mentions = list(re.finditer(r"\b" + alternative + r"\b", body, re.I))
                if len(mentions) == 1 and re.search(r"(?:instead of|rather than)\s*$",
                        body[:mentions[0].start()], re.I) and not re.search(r"compar(?:ed|ison)|control group|"
                        r"more effective|worked better|previous (?:policy|system)|under the (?:old|previous)", body, re.I):
                    return "答案比较两种办法的效果，原文只把另一办法作为未采用的选项。请核实两边的效果依据。"
    return ""


def _copied_answer_sentences(material, by_id):
    """Locate a standalone grammar answer printed verbatim by another item."""
    visible = defaultdict(set)
    completed = []
    for chapter in material["chapters"]:
        for block in chapter["blocks"]:
            for ref in block.get("questions", []):
                q = by_id.get(ref["id"], {})
                if q.get("qtype") not in ("choice", "fill") or q.get("passage_id"):
                    continue
                stem = q.get("stem", "")
                options = q.get("options", [])
                answers = q.get("answers", [])
                for value in [stem, *options]:
                    words = tuple(re.findall(r"[a-z]+", value.lower()))
                    if len(words) >= 6 and "_" not in value:
                        visible[words].add(ref["id"])
                if len(re.findall(r"_{2,}", stem)) != 1:
                    continue
                if options:
                    answers = [options[ord(a)-65] for a in answers if a in list("ABCDEFGH"[:len(options)])]
                for answer in answers:
                    filled = re.sub(r"_{2,}(?:\s*[(（][a-zA-Z'-]+[）)])?", lambda _: answer, stem)
                    completed.append((ref["id"], tuple(re.findall(r"[a-z]+", filled.lower()))))
    return {other: f"题面完整印出了题库 #{qid} 的作答句，请局部替换泄露答案的题。"
            for qid, words in completed for other in visible.get(words, ()) if other != qid}


def check_standalone_theme(material, brief, by_id):
    if not material.get("exam_spec"):
        apply_reading_quota(material, brief, by_id)
    if material.get("exam_spec") or not (material.get("independent_written") or independent_request(brief)):
        return
    lock_form_constraints(material, brief)
    material["independent_written"] = True
    if group_issues := form_group_issues(material, by_id):
        material["form_group_issues"] = group_issues
    else:
        material.pop("form_group_issues", None)
    theme = standalone_theme(brief)
    topic = writing_topic(brief)
    task_size = task_passage_size(_positive_requirements(brief))
    if cousin_recommendation(topic):
        material["writing_topic"] = topic
    task_blocks = []
    objective = []
    copied = _copied_answer_sentences(material, by_id)
    repeated = agreement_cross_format_repeats(material, by_id)
    for chapter in material["chapters"]:
        for block in chapter["blocks"]:
            if block["type"] != "题库":
                continue
            lock_given_word_direction(block)
            if "writing" not in block.get("qtypes", []) and not block.get("scope_practice"):
                objective.append(block)
            evidence = {ref["id"]: reason for ref in block["questions"] if ref["id"] in by_id and
                        (reason := form_task_problem(block, by_id[ref["id"]]) or copied.get(ref["id"]) or repeated.get(ref["id"])
                         or ("题令要求括号内给词，但这一空未提供词根。"
                             if block.get("given_words_only") and not has_given_word(by_id[ref["id"]]["stem"]) else "")
                         or reading_evidence_problem(by_id[ref["id"]]))}
            if agreement_choice_needed(block, brief):
                evidence.update((ref["id"], "需让学生在同一动词的原形和三单形式之间判断。")
                                for ref in block["questions"] if ref["id"] in by_id)
            if evidence:
                block["evidence_issues"] = [f"题库 #{qid}：{reason}" for qid, reason in evidence.items()]
                block["evidence_rejected_ids"] = list(evidence)
            else:
                block.pop("evidence_issues", None)
                block.pop("evidence_rejected_ids", None)
            if task_size and block.get("qtypes") == ["task"]:
                task_blocks.append(block)
                block["items_per_passage"] = task_size
                block["passage_count"] = block.get("passage_count") or 1
                block["count"] = block["passage_count"] * task_size
                counts = passage_item_counts((ref["id"], by_id.get(ref["id"], {})) for ref in block["questions"])
                block["actual_passages"] = sum(bool(pid) and n == task_size for pid, n in counts.items())
                if (block["actual_passages"] != block["passage_count"] or len(counts) != block["actual_passages"]
                        or sum(counts.values()) != len(block["questions"])):
                    sizes = "、".join(str(n) for pid, n in counts.items() if pid) or "0"
                    block["topic_gap"] = f"{block['title']}要求每篇 {task_size} 题，当前各篇题数为 {sizes}。"
                else:
                    block.pop("topic_gap", None)
                continue
            elif topic and block.get("qtypes") == ["writing"]:
                block["writing_topic"] = topic
                focus = topic
            elif theme and not block.get("passage_count"):
                block.update(standalone_theme=theme, standalone_only=True, independent_written=True)
                block.setdefault("scoped_request", f"各题独立作答，必须逐题体现「{theme}」。只核对这组题。")
                if theme == "购物问价与数量":
                    set_shopping_direction(block)
                focus = theme
            else:
                continue
            if (re.search(r"过去进行时\s*填空", brief) and block.get("qtypes") == ["fill"]
                    and not re.search(r"辨析|混合|综合|区分", brief)):
                block["student_direction"] = "用括号中所给动词的过去进行时形式填空。"
            bad = [ref["id"] for ref in block["questions"] if ref["id"] in by_id
                   and not in_standalone_theme(block, by_id[ref["id"]])]
            if bad:
                block["topic_gap"] = f"{block['title']}有 {len(bad)} 道题偏离指定任务「{focus}」。"
            else:
                block.pop("topic_gap", None)
    if task_size and not task_blocks:
        material["task_reading_missing"] = f"缺少任务型阅读，每篇须有 {task_size} 道小题。"
    else:
        material.pop("task_reading_missing", None)
    if (expected := requested_exercise_count(brief)) and not any(b.get("passage_count") for b in objective):
        refs = [(block, ref["id"]) for block in objective for ref in block["questions"]]
        eligible = {qid for block, qid in refs if qid in by_id and qid not in block.get("evidence_rejected_ids", [])
                    and in_standalone_theme(block, by_id[qid])}
        material.pop("quantity_shortage", None)
        if len({qid for _, qid in refs}) < expected:
            material["quantity_shortage"] = f"老师要求 {expected} 题，实际 {len({qid for _, qid in refs})} 道不同小题。"
        if len(refs) != expected or len(eligible) != expected:
            missing = expected - len(eligible)
            shortage = f"，还缺 {missing} 道合规题" if missing > 0 else ""
            material["teacher_quantity_problem"] = (
                f"老师要求 {expected} 题，实际 {len(refs)} 题，合规 {len(eligible)} 题{shortage}。")
        else:
            material.pop("teacher_quantity_problem", None)


def writing_tense_requested(brief):
    return bool(re.search(r"(?:写作|作文|报道|短文)[^。；\n]{0,30}(?:指定|使用|用到|练习|至少)[^。；\n]{0,18}时态",
                          _positive_requirements(brief)))


def writing_gives_tense(instruction):
    return bool(re.search(r"时态(?:以|使用|要求|为主)|(?:至少使用|至少用到)\s*(?:两|两种|三|[23])"
                          r"[^。；\n]{0,10}时态|(?:请|必须)用(?:一般过去时|过去进行时|一般现在时|现在完成时)",
                          instruction))


def writing_has_other_tasks(instruction):
    return bool(re.search(r"单项选择|语法填空|完形填空|_{2,}|[一二三四]、.*小写作", instruction))


def require_mixed_grammar(plan, brief):
    """A three-tense review ending in mixed practice needs one shared text."""
    if not (all(word in brief for word in ("一般现在", "一般过去", "过去进行"))
            and re.search(r"综合(?:练|运用|填空)|混合语法|综合语法填空", brief)):
        return
    count_text = re.search(r"(?:一|1)篇[^。；]{0,30}?([1-9]\d?|[一二两三四五六七八九十])\s*(?:道|空)\s*(?:综合|混合|语法)", brief)
    count = 6
    if count_text:
        value = count_text[1]
        count = int(value) if value.isdigit() else dict(zip("一二两三四五六七八九十", (1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10)))[value]
    candidates = [b for c in plan["chapters"] for b in c["blocks"]
                  if b.get("qtypes") == ["fill"] and (b.get("passage_count") or re.search(r"综合|混合|短文", b["title"]))]
    if candidates:
        block = candidates[0]
    else:
        block = {"type": "题库", "title": "综合语法填空", "qtypes": ["fill"], "levels": [], "terms": []}
        index = next((i for i, c in enumerate(plan["chapters"])
                      if any(_WRITING.search(b["title"]) for b in c["blocks"])), len(plan["chapters"]))
        plan["chapters"].insert(index, {"title": "综合语法填空", "methods": [], "blocks": [block]})
    block.update(count=count if count_text else block.get("items_per_passage", count),
                 passage_count=1, mixed_tenses=True,
                 points=["G07", "G08", "G09.3", "G09.4"], writing_topic=writing_topic(brief))
    block["items_per_passage"] = block["count"]
    block["student_direction"] = MIXED_TENSE_DIRECTION


def mixed_group_ok(block, questions):
    if not block.get("mixed_tenses"):
        return True
    stems = ("G07", "G08", "G09")
    minimum = min(2, len(questions) // len(stems))
    families = []
    for question in questions:
        # Q02 等编号说明作答形式，不是第二个语法考点。
        matches = {p.split(".")[0] for p in question["points"] if p.startswith("G")
                   and p not in ("G09.1", "G09.2")}
        families.append(next(iter(matches)) if len(matches) == 1 else None)
    return (minimum > 0 and all(families.count(point) >= minimum for point in stems)
            and all(families)
            and topic_visible(block.get("writing_topic"), questions[0].get("passage_body") or ""))


def paper_item_issues(questions, topic="", *, direction=""):
    for ref in questions:
        if reason := reading_evidence_problem(ref):
            yield f"题库 #{ref.get('id', '?')}：{reason}"
        if ref["qtype"] in ("choice", "fill") and item_gives_grammar_away(ref["stem"]):
            yield f"题库 #{ref['id']}：题面提前给出了时态，请换题或重新限定作答语境。"
        if ref["qtype"] == "fill" and (_EDITORIAL_GRAMMAR_CUE.match(ref["stem"].lstrip())
                                        or _PAST_FORM_CUE.search(ref["stem"])):
            yield f"题库 #{ref['id']}：逐题提示替学生判断了语境，请改用有充分英文线索的题。"
        if (ref["qtype"] == "fill" and _ONE_WORD_PER_BLANK.search(direction + " " + ref["stem"])
                and any(len(answer.split()) > 1 for answer in ref.get("answers", ()))):
            yield f"题库 #{ref['id']}：每空一词的要求与参考答案词数不一致。"
        if not ref.get("passage_body") and re.search(
                r"from the (?:passage|text|story)|according to the (?:passage|text|story)"
                r"|\b(?:for|in) the (?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+) blank\b"
                r"|\b(?:complete|completes) the (?:passage|report|story)\b"
                r"|\bthe writer\b|\bthe author's\b|^which sentence correctly describes the actions\b"
                r"|^choose the correct sentence about the .{1,18}['’]s search\b", ref["stem"], re.I):
            yield f"题库 #{ref['id']}：题目引用了原文，卷面缺少相应材料。"
        if ref["qtype"] == "writing" and not writing_matches(topic, ref["stem"], ref.get("passage_body") or ""):
            yield f"题库 #{ref['id']}：作文题材偏离本次指定的「{topic}」。"


def cloze_answer_echoes(question):
    """Catch an adjacent quotation that directly supplies the missing word."""
    from tutoros.module_export import PASSAGE_BLANK

    if question.get("qtype") != "cloze" or len(question.get("answers", ())) != 1:
        return ""
    options, key = question.get("options", []), question["answers"][0]
    if key not in list("ABCDE"[:len(options)]):
        return ""
    body = question.get("passage_body") or ""
    number = question.get("卷面题号", question.get("no"))
    marker = next((m for m in PASSAGE_BLANK.finditer(body) if int(m[1] or m[2]) == number), None)
    if marker is None:
        return ""
    snippet = re.split(r"[.!?]\s+", body[marker.end():], maxsplit=3)[1:3]
    answer = options[ord(key) - ord("A")]
    expression = r"""\b(?:meant|mean|called|used)\s+(?:by\s+)?['‘“"]""" + re.escape(answer) + r"""['’”"]"""
    for sentence in snippet:
        if re.search(expression, sentence, re.I):
            return f"题库 #{question['id']}：原文相邻处直接泄露本空答案。证据：{sentence.strip()}"
    return ""


def missing_question_stem(question):
    stem = str(question.get("stem") or "").strip()
    return not stem or (question.get("qtype") == "task" and re.fullmatch(r"第\s*\d+\s*空\s*[:：_。]*", stem))


def actual_score(material):
    return round(sum((sum(r.get("points_value", b.get("score_each", 0)) for r in b["questions"])
                      if "questions" in b else b.get("score_each", 0) * len(b.get("entries", [])))
                     for c in material["chapters"] for b in c["blocks"]), 4)


def paper_release_problems(material, *, by_id=None, audience="teacher"):
    problems = [f"题库 #{qid} 的原版本已不可用。" for qid in material.get("unavailable_question_ids", [])]
    for finding in material.get("quality_findings", []):
        if finding.get("scope") == "question":
            problems.append(f"题库 #{finding['question_id']} 已退回：{finding['reason']}")
    # Explicit returns are the teacher's decision on this saved version.
    for review in material.get("reviews", []):
        for issue in review.get("release_issues", []):
            if "。证据：" in issue and "：教师解析或举证评分待修。" in issue and audience == "teacher":
                problems.append("教师版尚待返修。" + issue)
            elif "。证据：" in issue and "：同步修订选项 " in issue:
                problems.append("此选项已由老师退回。" + issue)
    for finding in material.get("confirmed_key_errors", []):
        if finding.get("evidence") and (audience == "teacher" or finding.get("audience") == "both"):
            problems.append(f"题库 #{finding['question_id']}：{finding['reason']}")
    if material.get("writing_topic") and not any(
            (b.get("questions") and "writing" in b.get("qtypes", [])) or
            (b["type"] == "活动" and b.get("instruction") and
             (b.get("response_format") == "writing" or _WRITING.search(b.get("title", ""))))
            for c in material["chapters"] for b in c["blocks"]):
        problems.append("缺少要求的书面表达。")
    target = material.get("total_score")
    if target is not None and round(abs(actual_score(material) - target), 4) > 5:
        problems.append(f"卷面合计 {actual_score(material):g} 分，与原要求 {target:g} 分相差超过 5 分。")
    problems.extend(material[k] for k in ("reading_quota_gap", "task_reading_missing", "quantity_shortage")
                    if material.get(k))
    for chapter in material["chapters"]:
        for block in chapter["blocks"]:
            if block.get("type") != "题库":
                continue
            refs = block.get("questions", [])
            ids = {r["id"] for r in refs}
            shortage = block.get("count", 0) - len(ids)
            if shortage > 0:
                problems.append(f"{block['title']}还缺 {shortage} 题。")
            passages = block.get("passage_count", 0)
            if by_id is None:
                if passages and block.get("actual_passages", 0) < passages:
                    problems.append(f"{block['title']}的完整语篇数量不足。")
                continue
            counts = {}
            for ident in ids:
                q = by_id.get(ident)
                if not q:
                    problems.append(f"题库 #{ident} 的原版本已不可用。")
                    continue
                if missing_question_stem(q):
                    problems.append(f"题库 #{ident} 缺题干。")
                if (passages or q.get("passage_id") or q.get("qtype") in ("reading", "cloze")):
                    if not q.get("passage_id") or not (q.get("passage_body") or "").strip():
                        problems.append(f"题库 #{ident} 缺共享原文。")
                    pid = q.get("passage_id")
                    counts[pid] = counts.get(pid, 0) + 1
                allowed = block.get("allowed_fill_forms", [])
                if (audience == "teacher" and allowed and q.get("qtype") == "fill"
                        and not {str(k).casefold() for k in q.get("answers", [])} & {k.casefold() for k in allowed}):
                    problems.append(f"题库 #{ident} 答案不在题令限定的 {' / '.join(allowed)} 中。")
                if audience == "teacher" and q.get("options"):
                    valid = set("ABCDEFGH"[:len(q["options"])])
                    if not q.get("answers") or any(k not in valid for k in q["answers"]):
                        problems.append(f"题库 #{ident} 的教师键没有对应选项。")
            if passages and sum(n >= (block.get("items_per_passage") or 1) for n in counts.values()) < passages:
                problems.append(f"{block['title']}的实际篇数或每篇小题数不符合要求。")
    return list(dict.fromkeys(problems))


def paper_review_notes(material, *, by_id=None):
    problems = [f"题库 #{f['question_id']} 已退回：{f['reason']}" for f in material.get("quality_findings", [])]
    problems.extend(f"题库 #{qid} 的原版本已不可用，请替换后再导出。" for qid in material.get("unavailable_question_ids", []))
    if material.get("reading_quota_gap"):
        problems.append(material["reading_quota_gap"])
    problems.extend(b["topic_gap"] for c in material["chapters"] for b in c["blocks"]
                    if b.get("items_per_passage") and b.get("topic_gap"))
    if "total_score" in material:
        actual = actual_score(material)
        if abs(material["total_score"] - actual) > 0.001:
            problems.append(f"卷面合计 {actual:g} 分，与要求的 {material['total_score']:g} 分不符。")
    if not material.get("independent_written"):
        return problems
    problems.extend(form_group_issues(material, by_id) if by_id is not None else material.get("form_group_issues", []))
    if by_id is not None:
        problems.extend(issue for question in by_id.values() if (issue := cloze_answer_echoes(question)))
    problems.extend(material[key] for key in ("teacher_quantity_problem", "task_reading_missing") if material.get(key))
    if material.get("writing_topic") and not any(
            ("writing" in b.get("qtypes", []) and b.get("questions"))
            or (b["type"] == "活动" and (b.get("response_format") == "writing" or _WRITING.search(b["title"])))
            for chapter in material["chapters"] for b in chapter["blocks"]):
        problems.append(f"缺少围绕「{material['writing_topic']}」的书面表达。")
    for chapter in material["chapters"]:
        for block in chapter["blocks"]:
            count = block.get("count")
            if block["type"] == "题库" and count is not None:
                problems.extend(block.get("evidence_issues", []))
                if block.get("topic_gap"):
                    problems.append(block["topic_gap"])
                if block.get("passage_count"):
                    if block.get("actual_passages", 0) < block["passage_count"]:
                        problems.append(f"{block['title']}的完整语篇数量不足。")
                elif (actual := len(block["questions"])) < count:
                    problems.append(f"{block['title']}还缺 {count - actual} 题。")
            if incompatible_activity(block):
                problems.append(f"{block['title']}需要课堂配合，请改成能独立完成的书面练习。")
            if (block["type"] == "活动" and (block.get("response_format") == "writing" or _WRITING.search(block["title"]))
                    and not topic_visible(material.get("writing_topic"), block["instruction"])):
                problems.append(f"书面表达须围绕「{material['writing_topic']}」。")
            if (material.get("assessment_standard") and block["type"] == "活动"
                    and block.get("response_format") == "writing" and writing_has_other_tasks(block["instruction"])):
                problems.append("书面表达板块混入了其他题型，请保留一道独立的写作任务。")
            if (block["type"] == "活动" and (block.get("response_format") == "writing" or _WRITING.search(block["title"]))
                    and writing_gives_tense(block["instruction"]) and not material.get("writing_tense_requested")):
                problems.append("书面表达提前给出了时态。请让学生根据要传达的内容选择。")
    for review in material.get("reviews", []):
        if review.get("status") == "未完成":
            problems.append(f"{review['chapter']}的审阅未完成。")
        if review.get("blind_blocked"):
            problems.append(f"{review['chapter']}有题目未通过独立作答核对。")
        problems.extend(review.get("release_issues", []))
    return list(dict.fromkeys(problems))
