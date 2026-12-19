"""Student-surface counterchecks shared by objective question authors and blind solvers."""
import re

from tutoros.free_form_constraints import permitted_fill_forms
from tutoros.questions import normalize


OBJECTIVE_REVIEW_PROTOCOL = 1
OBJECTIVE_AUTHOR_RULE = (
    "出完后只用学生最终看见的材料和统一题令，先独立作答，再回填最强干扰项或合理异答。"
    "解析引用能排除最强替代的原句，并说明为什么；时态靠事件状态或时间关系，不能仅凭 when/while。"
    "合理异答一律列进评分键，单选仍有两个成立项或英文线索不足就改材料，不在学生题面另加解题提醒。"
)
_RISKY_CONTEXT = re.compile(
    r"\b(?:while|when|at that (?:time|moment)|already|not yet|by the time|this time)\b", re.I)
_OBJECTIVE_TYPES = {"choice", "reading", "cloze"}


def countercheck_ids(items, direction="", *, required=False, all_choices=True):
    """Require explicit alternative evidence for the student tasks most exposed to ambiguity."""
    return [str(q["id"]) for q in items if required or (all_choices and q["qtype"] in _OBJECTIVE_TYPES)
            or (q.get("options") and q.get("passage_body"))
            or _RISKY_CONTEXT.search(q["stem"])
            or q["qtype"] == "fill" and (
                "中文提示" in (q.get("作答说明") or direction)
                or permitted_fill_forms(q.get("作答说明") or direction)
                or (q.get("passage_body") and len(items) > 2))]


def countercheck_prompt(ids):
    if not ids:
        return ""
    return (
        "\n做完以后为以下实际题号参加反证：" + "、".join(ids) + "。"
        "单选挑最强的另一个选项，填空把最可能的另一种写法回填；词框异答要同时满足整篇的使用限制。"
        "判断替代项能否回答原问题。阅读题若首选有充分原文依据，而另一项只是生活中可能、"
        "文中没有依据，应记 excluded 并引首选的依据；若两个选项都有依据，记 possible。"
        "题目明确问未提及或不正确时，按原问题的方向验证。"
        "只检查学生确实看到的词句或指令。逐字摘录能排除该替代的最短题面依据，说明回填后具体冲突。"
        "优先摘录空前或空后连续的几个词。若引文跨空，保留原样的空号和横线，切勿回填答案或拼接两段文字。"
        "没有排除依据时，指出这一异答是否能成立或证据是否不足，不能假定出题者意图。"
        "返回原 answers、doubts 字段，并加 counterchecks 对象。"
        'counterchecks 的每个键为对应题号，值有 alternative（另一个选项字母或词形）、'
        'quote（题面原文）、reason（引用怎样排除替代，或为何仍可成立）、'
        'verdict（"excluded" 表示能排除，"possible" 表示异答也成立，"insufficient" 表示证据不足）。'
    )


def _visible_text(value):
    return " ".join(value.split()).casefold()


def checked_alternative(question, result, first_answers, direction=""):
    """Validate that the follow-up addresses a different answer and cites the student surface."""
    if not isinstance(result, dict):
        raise ValueError("未提交最强替代和题面排除依据。")
    fields = ("alternative", "quote", "reason", "verdict")
    if any(not isinstance(result.get(key), str) or not result[key].strip() for key in fields):
        raise ValueError("最强替代、题面引文、理由和结论须全部填写。")
    proof = {key: result[key].strip() for key in fields}
    if proof["verdict"] not in {"excluded", "possible", "insufficient"}:
        raise ValueError("反证结论须明确是排除、可能成立或证据不足。")
    if options := question["options"]:
        letters = "ABCDE"[:len(options)]
        alt = proof["alternative"]
        if alt.upper() in list(letters):
            proof["alternative"] = alt.upper()
        else:
            labelled = re.fullmatch(r"([A-E])[.、:：)）]\s*(.+)", alt, re.I)
            option_text = labelled[2] if labelled else alt
            indices = [i for i,o in enumerate(options) if _visible_text(o) == _visible_text(option_text)]
            if len(indices) != 1 or (labelled and labelled[1].upper() != letters[indices[0]]):
                raise ValueError("最强干扰项须是本题另一个选项字母或其完整原文。")
            proof["alternative"] = letters[indices[0]]
    allowed = permitted_fill_forms(direction) if not question["options"] else ()
    if allowed and proof["alternative"].casefold() not in allowed:
        raise ValueError("替代答案须来自学生题令限定的词形。")
    selected = [normalize(answer) for answer in first_answers]
    alternative = normalize(proof["alternative"])
    if (not alternative or (selected and alternative == selected[0])
            or alternative in selected and proof["verdict"] == "excluded"):
        raise ValueError("须回填与本次答案不同的替代；已判成立的答案不能同时判排除。")
    sources = [question["stem"], question.get("passage_body") or "", direction, *question["options"]]
    quote = _visible_text(proof["quote"])
    if len(quote) < 3 or not any(quote in _visible_text(source) for source in sources):
        raise ValueError("反证引文无法在学生题面中定位。")
    if len(proof["reason"]) < 5:
        raise ValueError("反证理由须指出具体的语境或作答限制。")
    return proof


def countercheck_problem(question, proof):
    """Compare an independently obtained alternative with the local scoring key."""
    alternative = proof["alternative"]
    known = {normalize(word) for word in question["answers"]}
    if proof["verdict"] == "insufficient":
        return f"无法排除替代答案 {alternative}。"
    if proof["verdict"] == "possible" and (question["options"] or normalize(alternative) not in known):
        return f"替代答案 {alternative} 仍成立，题面或评分键须修订。"
    if proof["verdict"] == "excluded" and not question["options"] and normalize(alternative) in known:
        return f"盲解与教师键所接受的异答 {alternative} 有冲突。"
    return ""


def rendered_objective_surface(question):
    """Strip the same teacher annotations omitted from the compact student document."""
    from tutoros.module_export import _student_stem, reading_student_stem, split_passage_notes

    passage, _ = split_passage_notes(question.get("passage_body") or "")
    stem, _ = _student_stem(question["stem"])
    if passage and question["qtype"] in {"reading", "choice"}:
        stem = reading_student_stem(stem)
    return {**question, "stem": stem, "passage_body": "\n".join(passage)}
