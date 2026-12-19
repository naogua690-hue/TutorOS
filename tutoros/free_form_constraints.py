"""Keep an explicit grammar contrast distinct from open-ended gap filling."""
import re


_PAIR = re.compile(r"(?:用|从|选择)\s*['\"‘“]?([a-z]+)['\"’”]?\s*(?:或|和|、|/|\bor\b)\s*"
                   r"['\"‘“]?([a-z]+)['\"’”]?\s*(?:中选择(?:正确的)?|二选一)?\s*(?:填空|补全)", re.I)
_THERE_PRESENT = re.compile(r"\bthere\s+is\b\s*(?:和|与|或|、|/|\band\b|\bor\b|跟)\s*"
                            r"(?:there\s+)?are\b|\bthere\s+are\b\s*(?:和|与|或|、|/|\band\b|\bor\b|跟)\s*"
                            r"(?:there\s+)?is\b", re.I)
_THERE_GAP = re.compile(r"\bthere[ \t]+_{2,}|_{2,}[ \t]+there\b", re.I)
_ELLIPTICAL_GAP = re.compile(r"\b(?:is|are)\s+there\b[\s\S]*\?\s*[—–-]*\s*(?:yes|no),?\s+_{2,}", re.I)
_LEAKED_REPLY = re.compile(r"_{2,}[ \t]+there\b[^?!]*\?\s*[—–-]*\s*(?:yes|no),?\s+there\s+(?:is|are)\b", re.I)
_REDUNDANT_THERE_INSTRUCTION = re.compile(
    r"^(?:按要求填空\s*[,，]\s*每空一词|按\s*there\s+be\s*结构补全句子|用\s*be\s*的适当形式填空)\s*[。．.：:]\s*", re.I)
_SINGULAR_THEN_PLURAL = re.compile(
    r"\bthere\s+_{2,}\s+(?:an?|some)\s+[^,.;?!:\n]+?\s+and\s+"
    r"(?:two|three|four|five|six|seven|eight|nine|ten|several|many|[2-9]|[1-9]\d+)\s+[a-z]", re.I)


def permitted_fill_forms(text):
    match = _PAIR.search(text)
    return tuple(dict.fromkeys(form.casefold() for form in match.groups())) if match else ()


def subject_agreement_requested(brief):
    return bool(re.search(r"动词[^，。；\n]{0,8}跟谁变|(?:先|要|能)判断主语", brief))


def agreement_choice_needed(block, brief):
    return (subject_agreement_requested(brief) and not re.search(r"填空|用括号|补全|每空|选.{0,3}填", brief)
            and block.get("qtypes") == ["fill"] and "G07.2" in block.get("points", [])
            and not (block.get("passage_count") or block.get("scope_practice") or block.get("exam_action")
                     or block.get("allowed_fill_forms")))


def make_agreement_choice(block):
    block.update(qtypes=["choice"], title="根据主语选择动词形式", standalone_only=True, agreement_contrast=True,
                 student_direction="根据主语，从每题的四个选项中选出正确的动词形式。",
                 scoped_request="用一般现在时对比第三人称单数和复数等主语。按主语选同一个动词的原形或第三人称单数形式。")
    for key in ("completion", "given_words_only", "unhinted", "no_cue_topic"):
        block.pop(key, None)


def lock_form_constraints(material, brief):
    """Recover the same form/point contract in a new plan and a reopened draft."""
    if material.get("exam_spec"):
        return
    present_there = bool(_THERE_PRESENT.search(brief))
    affirmative_only = (bool(re.search(r"只[^。；，\n]{0,12}肯定句|(?:练|要|做)肯定句|肯定句(?:就行|即可)", brief))
                        and not re.search(r"(?:包括|也练|加上)[^。；，\n]{0,10}(?:否定|疑问)", brief))
    subject_agreement = subject_agreement_requested(brief)
    teacher_pair = permitted_fill_forms(brief)
    slots = [(chapter, block) for chapter in material["chapters"] for block in chapter["blocks"]
             if block["type"] == "题库" and not block.get("passage_count") and not block.get("scope_practice")
             and set(block.get("qtypes", [])) <= {"fill", "choice"}]
    fill_slots = sum(block.get("qtypes") == ["fill"] for _, block in slots)
    for chapter, block in slots:
        title = chapter.get("title", "") + " " + block.get("title", "")
        is_fill = block.get("qtypes") == ["fill"]
        if subject_agreement and "G07.2" in block.get("points", []) and block["qtypes"] == ["choice"]:
            block.update(agreement_contrast=True, standalone_only=True,
                         scoped_request="用一般现在时对比第三人称单数和复数等主语。必须先读主语，才能选动词原形或第三人称单数形式。")
        # 模型自拟的标题不能新增或覆盖教师限定的备选答案。
        pair = teacher_pair if fill_slots == 1 else ()
        if not pair and (named := permitted_fill_forms(title)):
            if set(named) <= set(re.findall(r"[a-z]+", brief.casefold())):
                pair = named
        there = present_there and (pair and set(map(str.lower, pair)) == {"is", "are"}
                                     or "G20.3" in block.get("points", []) or
                                     re.search(r"there\s*(?:be|is|are)|单项选择|^填空", title, re.I))
        if there:
            block["form_contrast"] = "present_there_be"
            block.update(points=["G20.3"], standalone_only=True)
            block["scoped_request"] = ("本组只练现在时 there is 与 there are。学生必须根据最近的名词判别单复数；"
                                       "用独立语境，不提前印出答案，不考 was/were 或将来时。")
            if affirmative_only:
                block["there_affirmative_only"] = True
                block["scoped_request"] += "只考肯定陈述句，不加入否定句或疑问句。"
            if is_fill:
                pair = ("is", "are")
            elif block.get("qtypes") == ["choice"]:
                block.setdefault("student_direction", "从每题的选项中选出最佳答案。")
        if is_fill and pair:
            original_label = chapter.get("title", "") + " · " + block.get("title", "")
            forms = list(dict.fromkeys(form.casefold() for form in pair))
            if len(forms) != 2:
                continue
            block.update(allowed_fill_forms=forms, standalone_only=True,
                         student_direction=f"用 {forms[0]} 或 {forms[1]} 填空。")
            block.pop("completion", None)
            block.pop("unhinted", None)
            block.pop("no_cue_topic", None)
            if block.get("points") == ["Q02.2"]:
                block["points"] = []
            def has_form_direction(title):
                return _PAIR.search(title) or (there and _THERE_PRESENT.search(title) and "填空" in title)

            if "无提示" in block.get("title", "") or has_form_direction(block.get("title", "")):
                block["title"] = "填空"
            if len(chapter["blocks"]) == 1 and has_form_direction(chapter.get("title", "")):
                chapter["title"] = "填空"
            block.setdefault("scoped_request", f"每题独立英文语境，只可在 {forms[0]} 与 {forms[1]} 中选一个填空。")
            if original_label != chapter.get("title", "") + " · " + block.get("title", ""):
                for field in ("warnings", "unfulfilled_no_cue", "unfulfilled_range"):
                    if field in material:
                        material[field] = [note for note in material[field] if not note.startswith(original_label)]


def form_task_problem(block, question):
    """Return the reason this item cannot count toward the block's response target."""
    if block.get("agreement_contrast"):
        if not _agreement_forms(question):
            return "本题须同时给出同一个动词的原形和第三人称单数形式，让学生根据主语选择。"
        if any(re.fullmatch(r"(?:am|is|are|was|were|has|have|had)\s+\w+", option.strip(), re.I)
               for option in question["options"]):
            return "本题专项要求按主语选词形，请移除带助动词的另一时态或进行体选项。"
    forms = block.get("allowed_fill_forms")
    there = block.get("form_contrast") == "present_there_be"
    if not forms and not there:
        return ""
    stem = question.get("stem", "")
    options = question.get("options") or []
    answers = [answer.strip().casefold().replace("’", "'") for answer in question.get("answers", [])]
    if there and block.get("there_affirmative_only"):
        selected = ([options[ord(key) - 97] for key in answers
                     if len(key) == 1 and 0 <= ord(key) - 97 < len(options)] if options else answers)
        if (re.search(r"\?|(?:_{2,}|\bis\b|\bare\b)\s+there\b|\bthere\s+_{2,}\s+not\b", stem, re.I)
                or any(re.search(r"\?|\bnot\b|n['’]t\b", key, re.I) for key in selected)):
            return "本次只练肯定陈述句。"
    if (there and not forms and options and not question.get("passage_id")
            and not re.search(r"_{2,}", stem) and len(answers) == 1):
        # Whole-sentence discrimination tests agreement when both forms describe the same objects.
        clauses = [re.fullmatch(r"there\s+(is|are)\s+(.+?)\s*[.!]?", opt.strip(), re.I) for opt in options]
        correct = next((clause for i, clause in enumerate(clauses) if answers[0] == chr(97 + i)), None)
        if correct and any(clause and clause[1].casefold() != correct[1].casefold()
                           and clause[2].casefold() == correct[2].casefold() for clause in clauses):
            return ""
    if question.get("passage_id") or len(re.findall(r"_{2,}", stem)) != 1:
        return "本组需要有一个空格的独立小题。"
    if forms and (question.get("qtype") != "fill" or len(set(answers)) != 1 or set(answers) - set(forms)):
        return f"答案不在题令限定的 {' / '.join(forms)} 中。"
    if not there:
        return ""
    distinct = set()
    if options:
        spellings = [option.strip().casefold().replace("’", "'") for option in options]
        answers = [spellings[ord(key) - 97] for key in answers
                   if len(key) == 1 and 0 <= ord(key) - 97 < len(options)]
        distinct = {match[1] for option in spellings
                    if (match := re.fullmatch(r"(?:there\s+)?(is|are)(?:n't|\s+not)?[.!]?", option))}
    if not answers or any(not re.fullmatch(r"(?:there\s+)?(?:is|are)(?:n't|\s+not)?[.!]?", key)
                          for key in answers) or not (_THERE_GAP.search(stem) or _ELLIPTICAL_GAP.search(stem)):
        return "不考本组指定的 there is / there are 现在时用法。"
    if _LEAKED_REPLY.search(stem):
        return "紧随问句的答语已经把空格的 is / are 印在学生题面上。"
    if options and distinct != {"is", "are"}:
        return "选项须让学生真正区别 is 和 are。"
    return ""


def bounded_fill_stem(block, stem):
    """Lift only redundant phrasing already covered by this block's student direction."""
    forms = block.get("allowed_fill_forms")
    if not forms:
        return stem
    prefix = _PAIR.match(stem.strip())
    if prefix and {word.casefold() for word in prefix.groups()} == set(forms):
        stem = stem.strip()[prefix.end():].lstrip("。．.：: \n\t")
    if block.get("form_contrast") == "present_there_be":
        while prefix := _REDUNDANT_THERE_INSTRUCTION.match(stem):
            stem = stem[prefix.end():]
        stem = re.sub(r"(_{2,})\s*[（(]\s*be\s*[)）]", r"\1", stem, flags=re.I)
        stem = re.sub(r"\s*[（(]\s*用\s*be\s*[)）]\s*$", "", stem, flags=re.I)
    return stem


def bounded_fill_view(block, question):
    """Project one student stem and its display-ready teacher key without changing the bank."""
    forms = block.get("allowed_fill_forms")
    if not forms or question.get("qtype") != "fill":
        return question
    from tutoros.module_export import _student_stem

    visible, _ = _student_stem(question["stem"])
    stem = bounded_fill_stem(block, visible)
    starts_sentence = bool(re.search(r"(?:^|[.!?]\s+)[\s‘“'\"—–-]*_{2,}", stem))
    display_case = str.capitalize if starts_sentence else str.casefold
    answers = [display_case(answer.strip()) if answer.strip().casefold() in forms else answer
               for answer in question["answers"]]
    return {**question, "stem": stem, "answers": list(dict.fromkeys(answers))}


def form_group_issues(material, by_id):
    """Check that the set requires the intended form decisions."""
    if not material.get("independent_written"):
        return []
    issues, number = [], 1
    for chapter in material["chapters"]:
        for block in chapter["blocks"]:
            refs = block.get("questions", [])
            if block.get("agreement_contrast") and len(refs) == block.get("count"):
                items = [by_id[ref["id"]] for ref in refs if ref["id"] in by_id]
                if repeated_form_replacements(block, items):
                    issues.append(f"{block['title']}缺少必须保留动词原形的主语对照题，学生可以跳过主语判断。")
            if block.get("form_contrast") == "present_there_be" and block.get("qtypes") == ["choice"]:
                positions = _repeated_there_positions(refs, by_id, number)
                if len(positions) > _there_repeat_limit(len(refs)):
                    question_numbers = "、".join(map(str, positions))
                    issues.append(f"{chapter['title']}第 {question_numbers} 题都用前单数或不可数、后复数的并列结构，"
                                  "均按同一线索选 is。请换入不同作答结构的题。")
            number += len(refs)
    return issues


def repeated_form_replacements(block, questions, *, total=None):
    """Keep representative drills and request different forms for surplus repeats."""
    if block.get("agreement_contrast"):
        count = len(questions) if total is None else total
        controls = min(2, count // 3)
        base, changed = [], []
        for question in questions:
            (base if _base_form_answer(question) else changed).append(question["id"])
        return set(base[count - controls:] + changed[count - controls:])
    if block.get("form_contrast") != "present_there_be" or block.get("qtypes") != ["choice"]:
        return set()
    refs = [{"id": q["id"]} for q in questions]
    repeated = _repeated_there_positions(refs, {q["id"]: q for q in questions}, 0)
    allowed = _there_repeat_limit(len(questions) if total is None else total)
    return {questions[i]["id"] for i in repeated[allowed:]}


def _there_repeat_limit(count):
    return max(2, count // 2)


def _base_form_answer(question):
    return _agreement_forms(question) == "base"


def _agreement_forms(question):
    answers = question.get("answers", [])
    if len(answers) != 1:
        return ""
    options = [option.strip().casefold() for option in question.get("options", [])]
    key = answers[0]
    if key not in list("ABCDE"[:len(options)]):
        return ""
    answer = options[ord(key) - ord("A")]
    for base in options:
        if not re.fullmatch("[a-z]+", base):
            continue
        irregular = {"be": "is", "have": "has", "do": "does"}.get(base)
        if irregular:
            derived = irregular
        elif re.search(r"[^aeiou]y$", base):
            derived = base[:-1] + "ies"
        else:
            derived = base + ("es" if base.endswith(("s", "x", "z", "ch", "sh", "o")) else "s")
        if derived in options and answer in (base, derived):
            return "base" if answer == base else "changed"
    return ""


def agreement_cross_format_repeats(material, by_id):
    """Locate the same marked verb and object reused across fill and choice."""
    fills, choices = {}, []
    for chapter in material["chapters"]:
        for block in chapter["blocks"]:
            if "G07.2" not in block.get("points", []) or block.get("qtypes") not in (["fill"], ["choice"]):
                continue
            if block["qtypes"] == ["choice"] and not block.get("agreement_contrast"):
                continue
            for ref in block.get("questions", []):
                q = by_id.get(ref["id"])
                if not q or len(q.get("answers", [])) != 1 or q.get("passage_id"):
                    continue
                blank = re.search(r"_{2,}\s*(?:[（(][A-Za-z]+[）)]\s*)?"
                                  r"(?:his|her|their|our|my|your|its)\s+([a-z]+(?:\s+[a-z]+)?)",
                                  q["stem"], re.I)
                if not blank:
                    continue
                noun = re.split(r"\s+(?:every|each|after|before|at|on|in)\b", blank[1].casefold())[0]
                key = q["answers"][0]
                if block["qtypes"] == ["fill"]:
                    fills[(key.casefold(), noun)] = q["id"]
                elif key in list("ABCDE"[:len(q.get("options", []))]):
                    choices.append((q["id"], (q["options"][ord(key) - ord("A")].casefold(), noun)))
    return {qid: f"与填空题库 #{fills[signature]} 重复考同一动词和宾语，换入不同语境。"
            for qid, signature in choices if signature in fills}


def _repeated_there_positions(refs, by_id, start):
    from tutoros.module_export import _student_stem
    from tutoros.session_prep import ordered_choice

    repeated = []
    for number, ref in enumerate(refs, start):
        q = by_id.get(ref["id"])
        if (not q or q.get("qtype") != "choice" or q.get("passage_id")
                or not _SINGULAR_THEN_PLURAL.search(_student_stem(q["stem"])[0])):
            continue
        order = ref.get("option_order")
        if order is not None and q.get("option_order") != order:
            q = ordered_choice(q, order)
        letters = "ABCDEFGH"[:len(q["options"])]
        if len(q["answers"]) != 1 or q["answers"][0] not in list(letters):
            continue
        options = [value.strip().casefold() for value in q["options"]]
        key = q["answers"][0]
        if options[letters.index(key)] == "is" and "are" in options:
            repeated.append(number)
    return repeated
