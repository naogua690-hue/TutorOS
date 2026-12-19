"""Teacher-requested conjunction and preposition scopes for no-cue practice."""
from functools import lru_cache
from itertools import zip_longest
import json
from pathlib import Path
import re

from tutoros.exam_standard import no_cue_group, no_cue_requested
from tutoros.questions import near_duplicate, normalize, validate_question


_TOPICS = (
    ("contrast", "转折连词", 5),
    ("cause", "因果连词", 5),
    ("parallel", "并列连词", 10),
    ("preposition", "常见介词", 10),
)
_NAMES = {topic: title for topic, title, _ in _TOPICS} | {
    "conjunction": "连词", "function_word": "连词与介词"}
_DIRECTIONS = {
    "contrast": "用表示转折或对比关系的连词完成各句。",
    "cause": "用表示原因或结果的连词完成各句。",
    "parallel": "用合适的并列连词或成对连词完成各句。",
    "preposition": "根据语境填入合适的介词。",
    "conjunction": "根据句意填入合适的连词。",
    "function_word": "根据语境填入合适的连词或介词。",
}
_CONJUNCTIONS = set("and or nor but yet although though whereas while because since as so when before after until if "
                    "unless once whether whenever till".split())
_PREPOSITIONS = set("in on at for with by from to of about under behind between among during without into over "
                    "around through across near below above against beside outside inside off out beyond upon "
                    "before after until till since beneath underneath alongside along down up past onto".split())
_BLANK = r"(?:\(\s*%(no)d\s*\)|（\s*%(no)d\s*）)\s*_{2,}|_{2,}\s*%(no)d\s*_{2,}"
_REWRITE = re.compile(r"^\s*(?:(?:please\s+)?(?:rewrite|rephrase|combine|join|change)\b|"
                      r"(?:finish|complete)\s+(?:the\s+)?(?:sentence|statement).{0,40}\bsame meaning\b)", re.I)
_INFINITIVE = re.compile(r"\b(?:in order|so as|used|(?:be|am|is|are|was|were) going|decid(?:e[ds]?|ing)|"
                         r"want(?:s|ed)?|need(?:s|ed)?|hop(?:e[ds]?|ing)|plan(?:s|ned)?|intend(?:s|ed)?|"
                         r"tr(?:y|ies|ied)|agreed|refused|managed)\s*$", re.I)


def _repeated_clue(before, after):
    tail = re.findall(r"[A-Za-z]+", re.split(r"[.!?]", after, maxsplit=1)[0].lower())
    if len(tail) < 3:
        return False
    clauses = re.split(r"[.!?]", before.lower())
    start = re.findall(r"[A-Za-z]+", clauses[-1])[:2]
    return len(start) == 2 and any(re.findall(r"[A-Za-z]+", previous)[:2] == start
                                  and re.findall(r"[A-Za-z]+", previous)[-len(tail):] == tail
                                  for previous in clauses[:-1])


def lesson_function_word_focus(brief):
    return (no_cue_requested(brief) and "连词" in brief and "介词" in brief
            and all(word in brief for word in ("转折", "因果", "并列")))


def _mentioned_topic(text):
    if re.search(r"冠词|代词|数词|疑问词|关系词|形容词|副词", text):
        return ""
    if "连词" in text and "介词" in text:
        return "function_word"
    if "介词" in text:
        return "preposition"
    if "连词" not in text:
        return ""
    modes = [topic for topic, word in (("contrast", "转折"), ("cause", "因果"), ("parallel", "并列"))
             if word in text]
    return modes[0] if len(modes) == 1 else "conjunction"


def requested_no_cue_topic(brief, title, points, anchor):
    # A named subsection wins over the common category for a combined request.
    if topic := _mentioned_topic(title):
        return topic
    related = [clause for clause in re.split(r"[。；;\n]", brief) if no_cue_requested(clause)
               or "填空" in clause and re.search(r"(?:不给|别给|不加)(?:任何)?(?:提示|词根)", clause)]
    if topic := _mentioned_topic(" ".join(related)):
        return topic
    selected = anchor.get("模块") or ()
    selected = [selected] if isinstance(selected, str) else selected
    known = set(points) | set(selected)
    if any(point != "Q02.2" and not point.startswith("G19") for point in known):
        return ""
    if "G19" in known or (known & {"G19.1", "G19.2"} and known & {"G19.3", "G19.4"}):
        return "function_word"
    if known & {"G19.1", "G19.2"}:
        return "conjunction"
    if known & {"G19.3", "G19.4"}:
        return "preposition"
    cue = anchor.get("指定语法") or ""
    selected_topics = anchor.get("所选专项") or []
    if isinstance(selected_topics, list):
        cue = " ".join([str(cue), *[title for title in selected_topics if isinstance(title, str)]])
    return _mentioned_topic(cue) if isinstance(cue, str) else ""


def lock_no_cue_topic(block, topic):
    title = _NAMES[topic]
    block["title"] = title + "无提示填空"
    block["no_cue_topic"] = topic
    mode = "完整英文语篇，各空均为无提示空" if block.get("passage_count") else "独立英文句子，每题一空"
    block["student_direction"] = _DIRECTIONS[topic]
    if block.get("passage_count"):
        block["student_direction"] = "阅读语篇。" + _DIRECTIONS[topic].replace("完成各句", "补全语篇")
    block["scoped_request"] = f"只练{title}。{mode}，每空一词；不出其他功能词。"


def no_cue_question_topic(question, topic):
    """Conservative answer classification; semantic alternatives still require a blind solve."""
    if not topic:
        return True
    body = question.get("passage_body")
    if body:
        no = question.get("no")
        if type(no) is not int:
            return False
        match = re.search(_BLANK % {"no": no}, body)
        if not match:
            return False
        before, after = body[:match.start()], body[match.end():]
    else:
        if not no_cue_group([question]) or _REWRITE.search(question["stem"]):
            return False
        before, after = re.split(r"_{2,}", question["stem"], maxsplit=1)
        if _repeated_clue(before, after):
            return False
    answers = set(map(normalize, question["answers"]))
    result_clause = answers == {"that"} and bool(re.search(r"\b(?:so|such)\s+[^.!?;,]{1,45}$", before, re.I))
    connective_phrase = (
        answers == {"even"} and re.match(r"\s*(?:though|if)\b", after, re.I)
        or answers in ({"long"}, {"soon"}) and re.search(r"\bas\s*$", before, re.I) and re.match(r"\s*as\b", after, re.I)
        or answers == {"that"} and re.search(r"\bso\s*$", before, re.I)
    )
    if topic == "contrast":
        phrase = re.split(r"[.?!]", before)[-1].strip()
        allowed = {"but", "yet", "although", "though", "whereas", "while"}
        if re.fullmatch(r"(?:[A-Za-z]+\s+){0,2}[A-Za-z]+", phrase):
            allowed.add("as")
        return answers <= allowed and not re.search(r"\bnot only\b", before, re.I)
    if topic == "cause":
        allowed = {"because", "since", "as", "so"}
        if result_clause:
            return True
        if before.rstrip().endswith(","):
            allowed.add("for")
        return answers <= allowed and not re.match(r"\s*(?:of|to)\b", after, re.I)
    if topic == "parallel":
        return answers <= {"and", "or", "nor"} or (
            answers == {"but"} and bool(re.search(r"\bnot only\b", before, re.I)))
    if topic in ("preposition", "function_word", "conjunction"):
        # A following clause cannot count as preposition practice; e.g. causal for.
        clause = re.match(r"\s*(?:I|you|he|she|it|we|they)\s+[A-Za-z]", after)
        if not clause:
            clause = re.match(r"\s*(?:the|a|an|my|our|her|their)\s+(?:[A-Za-z]+\s+){1,4}"
                              r"(?:is|was|were|are|has|have|had|can|could|will|would)\b", after, re.I)
        if answers & {"before", "after", "since", "until", "till"} and not clause:
            clause = re.match(r"\s*(?:the|a|an|my|our|her|their)\s+(?:[a-z]+\s+){1,3}"
                              r"(?:begins?|began|starts?|started|ends?|ended|finishes|finished|arrives?|arrived|"
                              r"opens?|opened|closes?|closed|left|rings?|rang|comes?|came)\b", after, re.I)
        infinitive = "to" in answers and bool(_INFINITIVE.search(before))
        prep = answers <= _PREPOSITIONS and not clause and not infinitive
        conjunction = result_clause or bool(connective_phrase) or answers <= _CONJUNCTIONS | ({"for"} if clause and before.rstrip().endswith(",") else set())
        if all(word in _PREPOSITIONS for word in answers):
            conjunction = conjunction and bool(clause)
        return prep if topic == "preposition" else conjunction if topic == "conjunction" else prep or conjunction
    return False


def doubt_reports_only_known_variants(question, doubt):
    """A reported synonym is already handled if every cited word is in the scoring key."""
    if not isinstance(doubt, str):
        return False
    # Only dismiss an explicit list of equivalent keys. Any further objection needs review.
    word = r"""['"“‘]?[a-z]+['"”’]?"""
    if not re.fullmatch(word + r"(?:\s*[/、,，和或与]\s*" + word
                        + r")+\s*(?:均可|都可|也可|均成立|都成立)(?:接受|作答)?[。.]?", doubt.strip(), re.I):
        return False
    cited = set(re.findall(r"[a-z]+", doubt.lower()))
    return len(cited) >= 2 and cited <= set(map(normalize, question["answers"]))


def no_cue_subject_alias(question, topic):
    """Reuse a structurally eligible item tagged only for its grammar topic."""
    tags = set(question.get("points", ()))
    conjunction = bool(tags & {"G19.1", "G19.2"})
    preposition = bool(tags & {"G19.3", "G19.4"})
    if topic == "function_word":
        return ((conjunction and no_cue_question_topic(question, "conjunction"))
                or (preposition and no_cue_question_topic(question, "preposition")))
    same_subject = preposition if topic == "preposition" else conjunction
    return same_subject and no_cue_question_topic(question, topic)


@lru_cache(maxsize=1)
def _reserve_content():
    resource = Path(__file__).with_name("resources") / "no_cue_function_words.json"
    return json.loads(resource.read_text(encoding="utf-8"))


def function_word_reserve(block):
    if list(block["points"]) != ["Q02.2"] or block.get("passage_count") or block.get("terms") or block.get("exam_action"):
        return []
    topic = block.get("no_cue_topic")
    result = []
    content = _reserve_content()
    if topic in ("conjunction", "function_word"):
        kinds = ("contrast", "cause", "parallel", "preposition") if topic == "function_word" else (
            "contrast", "cause", "parallel")
        pool = [row for group in zip_longest(*(content[kind] for kind in kinds)) for row in group if row is not None]
    else:
        pool = content.get(topic, [])
    for number, (stem, answers, explanation, difficulty) in enumerate(pool, 1):
        if block.get("levels") and difficulty not in block["levels"]:
            continue
        question = validate_question({"qtype": "fill", "stem": stem, "answers": answers,
                                      "explanation": explanation, "difficulty": difficulty, "points": ["Q02.2"]})
        if no_cue_question_topic(question, topic):
            result.append({**question, "id": number, "passage_body": ""})
    return result


def refresh_scoped_no_cue(plan, by_id):
    """Recheck an already classified draft when the teacher reopens it for completion."""
    changed, seen = set(), []
    for index, chapter in enumerate(plan["chapters"]):
        for block in chapter["blocks"]:
            if not (topic := block.get("no_cue_topic")):
                continue
            direction = block.get("student_direction")
            lock_no_cue_topic(block, topic)
            if block["student_direction"] != direction:
                changed.add(index)
            if block.get("passage_count"):
                continue
            keep, rejected = [], []
            for ref in block["questions"]:
                question = by_id[ref["id"]]
                if (not no_cue_question_topic(question, topic)
                        or any(near_duplicate(question["stem"], old) for old in seen)):
                    rejected.append(ref["id"])
                    continue
                seen.append(question["stem"])
                keep.append(ref)
            if rejected:
                block["questions"] = keep
                block["rejected_question_ids"] = list(dict.fromkeys([*block.get("rejected_question_ids", []), *rejected]))
                changed.add(index)
    return changed


def scope_workbook_no_cue(plan, brief, by_id=None):
    """Repair the known three generic blocks without losing their thirty-question allocation."""
    if plan["kind"] != "练习册" or not lesson_function_word_focus(brief):
        return False
    sections = [(chapter, i, b) for chapter in plan["chapters"] for i, b in enumerate(chapter["blocks"])
                if b.get("unhinted") and not b.get("passage_count")]
    if len(sections) != 3 or any(b.get("no_cue_topic") or b.get("points") != ["Q02.2"] for _, _, b in sections):
        return False
    if len({id(chapter) for chapter, _, _ in sections}) != 1:
        return False
    if sum(b["count"] for _, _, b in sections) != 30 or any("score_each" in b for _, _, b in sections):
        return False
    original = [ref for _, _, b in sections for ref in b.get("questions", [])]
    retained = set()
    stems = []
    replacements = []
    for topic, title, count in _TOPICS:
        refs = []
        if by_id is not None:
            for ref in original:
                question = by_id[ref["id"]]
                if (ref["id"] in retained or not no_cue_question_topic(question, topic)
                        or any(near_duplicate(question["stem"], prior) for prior in stems)):
                    continue
                stems.append(question["stem"])
                refs.append(ref)
                if len(refs) == count:
                    break
        retained.update(ref["id"] for ref in refs)
        replacement = {"type": "题库", "qtypes": ["fill"], "points": ["Q02.2"], "count": count,
                       "levels": [], "terms": [], "unhinted": True, "standalone_only": True,
                       "independent_written": True, "questions": refs}
        lock_no_cue_topic(replacement, topic)
        replacements.append(replacement)
    first_chapter, first_index, _ = sections[0]
    discarded = {id(block) for _, _, block in sections}
    for chapter in plan["chapters"]:
        chapter["blocks"] = [block for block in chapter["blocks"] if id(block) not in discarded]
    first_chapter["blocks"][first_index:first_index] = replacements
    if by_id is not None:
        plan["function_word_reallocation"] = {"prior": len(original), "retained": len(retained),
                                             "to_replace": len(original) - len(retained), "target": 30}
        old_labels = [f"{chapter['title']} · {block['title']}" for chapter, _, block in sections]
        for key in ("warnings", "unfulfilled_no_cue", "unfulfilled_range"):
            plan[key] = [line for line in plan.get(key, []) if not any(
                line.startswith((label + "：", label + " 未覆盖：")) for label in old_labels)]
    return True
