"""命题与审题规范的运行时规则，全文见 docs/skills/english-teaching。"""
import re

ASSESSMENT_STANDARD_ID = "TutorOS命题与审题规范@2026-11-23"

EXAM_STANDARD = (
    ASSESSMENT_STANDARD_ID + "。先锁定年级、学科、已教范围、排除项、老师指定题目与顺序、用途、题量、时间和分值。"
    "遵守老师锁定的要求；材料组和可作答小题分别计数。不自动加题、改锁定项、换考点或提升难度。"
    "随堂练、专项练可按教学阶段给支架，独立作答段撤除支架；单元卷要覆盖确认的教学范围。"
    "地区、年度和正式卷型未核实时只按练习设计，不能称某地仿真或真题。缺合格题保留缺口，由生成端修复后再盲审。"
    "区分卷面大题、学生实际作答方式和主测知识点。"
    "先定考点及最短充分证据，再成题；选项逐项回填，填空尝试合理替代并在教师答案中列全。"
    "整组题先完成连贯材料再设空，各空证据须独立可见。学生卷只保留题面及作答要求，"
    "解析、证据和评分边界另存。按已核实年级、教学进度与卷面规格出题，不把训练样式当官方规格。"
    "独立练习中的课内单元是内容范围，老师未指定时不加搭档、口语展示、词测或离堂活动。"
    "按相同作答动作在题组首写一次题令。题干直接呈现语言材料，保留必要的词根、翻译原文和语境，"
    "不要逐题翻译英文、标出答案词性或指定本题时态。删提示后仍须能独立判断，改写英文事实或接受合理异答。"
    "选用库题也按同一标准，泄题或语境不足的题须换题。写作明确写作者、读者、目的、事实或可发挥的要点和篇幅。"
    "让学生决定表达所需的时态，明确指定时态训练时例外。写作说明文体、给用词数及首尾是否计入（适用时），"
    "通常明确二至四个内容要点，留自主发挥。教师卷列分项得分条件、词数边界和合理的不同答案。"
    "命题时给开放题配两个合格答和部分分、零分边界。不同读者、场景或推理路径才算有意义的变题。"
    "标题只写学生需要的信息。"
)

# Combine with the verify rules and a payload containing only the student surface.
BLIND_STANDARD = "只看学生可见材料独立作答，给最强替代并报告歧义；缺线索即报证据不足，不猜命题人意图。"


def require_local_export(material, *, by_id=None, audience="teacher"):
    """Run the deterministic Word checks with no model request."""
    from tutoros.free_exam import require_exam_contract
    from tutoros.free_prep import workbook_word_gaps
    from tutoros.free_student_paper import paper_release_problems

    require_exam_contract(material, by_id)
    problems = workbook_word_gaps(material) + paper_release_problems(material, by_id=by_id, audience=audience)
    if problems:
        raise ValueError("试卷未配齐或需修订。" + " ".join(dict.fromkeys(problems)))


def bank_item_problems(question):
    """Detect objective bank defects that a historical trust flag cannot override."""
    stem = question["stem"]
    kind = question["qtype"]
    options = question.get("options", [])
    answers = question.get("answers", [])
    if not stem.strip() or not answers or any(not answer.strip() for answer in answers):
        return "缺题面或答案。"
    if kind in {"choice", "reading", "cloze"} and (
            len(options) < 2 or len({option.strip().casefold() for option in options}) != len(options)
            or len(answers) != 1 or answers[0] not in tuple("ABCDE"[:len(options)])):
        return "选项重复、缺少选项或客观题键不唯一。"
    if kind in {"reading", "cloze"} and not (question.get("passage_body") or "").strip():
        return "缺必要语篇。"
    return ""


def item_gives_grammar_away(stem):
    """Recognize editorial answers preceding a student exercise, preserving translation tasks."""
    if re.search(r"(?:此空|本空|本题)[^。！？\n]{0,35}?(?:用|填|选)(?:一般(?:过去|现在|将来)时|"
                 r"(?:现在|过去)(?:进行|完成)时)", stem):
        return True
    return bool(re.match(
        r"^\s*(?:\d+[.、]\s*)?(?:本题(?:应|需)?使用|请用)"
        r"(?:一般现在时|一般过去时|过去进行时|现在进行时|现在完成时)"
        r"(?:[。；，：:]|(?:补一个助动词|完成句子))", stem))


def clean_generated_tense_item(stem):
    """仅用于刚生成的独立书面题。给定词根、空格和英文语境完整时才移除题首时态提示。"""
    match = re.fullmatch(r"(?:请用|用|按)(?:一般(?:现在|过去|将来)时|(?:过去|现在)进行时|现在完成时)"
                         r"(?:填空|完成句子|补全句子)[：:。]\s*([A-Za-z_][\s\S]*)", stem)
    if match and re.search(r"_{2,}\s*[(（][A-Za-z]", match[1]) and not re.search(r"[\u3400-\u9fff]", match[1]):
        return match[1]
    return stem


NO_CUE_RULE = (
    "无词填空（无提示词填空）每空一词，只凭英语语法与上下文作答，"
    "不给英文括号词根、中文释义/翻译、首字母、候选词、词框或选项。"
    "优先用结构和衔接能限定的冠词、介词、代词、连词、疑问词或关系词。"
    "从句法槽和上下文推导答案，回填最强的合理替代。有合理变体则在该空 answers 列全，"
    "教师解析写最短充分证据和接受或排除理由；不能锁定评分边界时改题。"
    "语法填空整篇可混排有提示与无提示空，各空分别判定；给词空按卷面允许词数作答。"
)

NO_CUE_NAME = r"(?:无(?:给定词|词)\s*(?:填空|空位|空)|无提示(?:词)?(?:\s*(?:填空|空位|空))?)"
NO_CUE_TITLE = "无提示词填空"
NO_CUE_DIRECTION = "每空限填一个适当的词。"
_NEUTRAL = re.compile(
    r"^\s*(?:(?:请)?(?:每空(?:限|只)?填(?:写)?(?:一(?:个)?(?:适当的|合适的)?(?:英?文?单词|词))|"
    r"每空一词|根据题意填入合适的功能词，无提示词，每空一词|"
    r"(?:阅读(?:下面)?短文[，,。]\s*)?在(?:每个)?空格处填入一个(?:适当|恰当)的(?:词|英文单词))|"
    r"fill in (?:each|the) blank with (?:one|an? (?:suitable|appropriate)) word|"
    r"write one word in each blank)[。．.!！：:\n]+\s*", re.I
)
_CUE = re.compile(
    r"[\u3400-\u9fff()（）\[\]【】]|\b[A-Za-z]_{2,}|\b[A-Za-z]+\s*/\s*[A-Za-z]+\b|"
    r"\b(?:word\s+(?:bank|box|list)|words?\s+in\s+the\s+box|choose\s+from|first\s+letter)\b|"
    r"^\s*(?:options|candidates|given words)\s*[:：]|^\s*use\s+[A-Za-z]+\s+or\s+[A-Za-z]+\b", re.I | re.M
)
_NUMBERED = re.compile(r"[（(]\s*(\d+)\s*[）)]\s*_{2,}|_{2,}\s*(\d+)\s*_{2,}")


def no_cue_requested(text):
    return re.search(NO_CUE_NAME + r"(?![语义])", text) is not None


def mixed_cues(text):
    return no_cue_requested(text) and bool(re.search(r"混[排合]|并存|结合|两类|(?:与|和|＋|\+)\s*有提示|有提示(?:词)?\s*(?:空|填空)?\s*(?:与|和|＋|\+)", text))


def no_cue_body(text):
    """去掉重复的通用作答句，保留英文语境本身。"""
    return _NEUTRAL.sub("", text.strip()).strip()


def _single_word_answers(question):
    answers = question.get("answers", [])
    return bool(answers) and all(re.fullmatch(r"[A-Za-z]+(?:[ '’-][A-Za-z]+)*", a.strip()) for a in answers)


def _no_visible_cue(text):
    return re.search(r"[A-Za-z]", text) and not _CUE.search(text)


def no_cue_group(questions):
    """只接受独立单空，或空号齐全且所有空均无提示的语篇。"""
    if not questions or not all(q["qtype"] == "fill" and not q.get("options") and _single_word_answers(q) for q in questions):
        return False
    passage = questions[0].get("passage_body")
    if not passage:
        return (len(questions) == 1 and len(re.findall(r"_+", questions[0]["stem"])) == 1
                and "__" in questions[0]["stem"] and bool(_no_visible_cue(no_cue_body(questions[0]["stem"]))))
    body = no_cue_body(passage)
    numbers = [int(match[1] or match[2]) for match in _NUMBERED.finditer(body)]
    remainder = _NUMBERED.sub("", body)
    if numbers != [q.get("no") for q in questions] or "_" in remainder or not _no_visible_cue(remainder):
        return False
    # 共享语篇的子题可以只有空号引用，其余内容也需排除另附的词框与词根。
    for q in questions:
        stem = no_cue_body(q["stem"])
        if re.fullmatch(r"(?:根据《[^》]+》\s*[，,]\s*(?:完成)?\s*)?第\s*[（(]?\d+[）)]?\s*空\s*(?:应填)?\s*[：:]?\s*_+\s*[。.]?", stem):
            continue
        if not _no_visible_cue(stem):
            return False
    return True
