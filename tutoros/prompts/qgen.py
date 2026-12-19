"""题库出题和盲解提示词。"""
import json

from tutoros.exam_standard import EXAM_STANDARD, NO_CUE_RULE
from tutoros.questions import LETTERS

SYSTEM = "你是严谨的浙江初中英语命题老师，只返回 JSON。"


def generation_prompt(module: dict, point_id: str, section: dict, count: int, qtypes: tuple, existing: list[str], *, dropped: str) -> str:
    point = next(p for p in module["points"] if p["id"] == point_id)
    standard = {"知识点": f"{point_id} {point['name']}", "规则": section["rules"], "表格": section.get("table"), "例句": section["examples"],
                "易错对比": section["contrasts"], "易错点": section["pitfalls"]}
    sibling = "；".join(f"{p['id']} {p['name']}" for p in module["points"])
    no_cue = point_id == "Q02.2"
    mix = {"choice": "单项选择题（4个选项，选项文字不带 A/B 字母，答案写字母）",
           "fill": ("无提示词的独立单空填空题（题干只用 ____ 标记空，options 为空）" if no_cue else
                    "单空填空题（题干用 ____ 表示空，若为词形题，在括号给原词，如 (they)）")}
    return (f"请为下面这个知识点原创 {count} 道初中英语题，供温州初中生练习。\n"
            f"题型：{'、'.join(mix[t] for t in qtypes)}，两种都有时大致各半。\n\n"
            f"## 唯一标准（老师已确认的讲解）\n{json.dumps(standard, ensure_ascii=False, indent=1)}\n\n"
            "## 要求\n" + EXAM_STANDARD + (NO_CUE_RULE if no_cue else "") + "\n"
            "1. 只考上面讲解的内容，不超纲；每题只考一个核心点，题干自成一体、语境自然、语法地道。\n"
            "2. 每题必须只有一个正确答案：选择题三个干扰项都明确错误；填空题如有多种都对的写法，全部写进 answers。\n"
            "3. 难度分布：约30%基础(1)、50%中等(2)、20%提高(3)；干扰项要对应学生真实的典型错误。\n"
            "4. error_tags：选择题给出每个错误选项代表的错因（字典，键为字母）；填空题给常见错答及其错因。\n"
            f"5. points 至少包含 {point_id}；如果确实还考到同一模块的其他细分点（{sibling}），可再加，最多3个。\n"
            "6. 题干不要出现真实姓名、学校；词汇控制在初中水平；不要与下面已有题重复。\n"
            "6a. 给词的词形填空必须提供需要变形的原词。只凭语境考冠词、介词、连词时，"
            "无提示词题不可把这些词放进括号或词框。\n"
            "6b. 同一个句子只能出一次，不要既做成选择题又做成填空题；每道题的语境要彼此不同。\n"
            f"6c. {dropped}\n"
            f"7. 已有题干（避免重复）：{json.dumps(existing, ensure_ascii=False)}\n\n"
            '只返回 JSON：{"questions": [{"qtype": "choice|fill", "stem": "题干", "options": ["选项内容"], "answers": ["B"], '
            '"difficulty": 2, "points": ["' + point_id + '"], "explanation": "简短中文解析", "error_tags": {"A": "错因"}}]}\n'
            "选择题 answers 写字母；填空题 options 给空数组。")


def solve_prompt(group: list[dict]) -> str:
    passage = group[0].get("passage_body") or ""
    items = []
    for q in group:
        item = {"id": str(q["id"]), "题型": {"choice": "单选", "fill": "填空", "cloze": "完形", "reading": "阅读"}[q["qtype"]], "题干": q["stem"]}
        if q["options"]:
            item["选项"] = [f"{LETTERS[i]}. {o}" for i, o in enumerate(q["options"])]
        items.append(item)
    return ("请独立做下面的初中英语题。你看不到参考答案，不要猜测出题人的意图，按语法和语境给出你认为正确的答案。\n"
            + (f"\n## 共用语篇\n{passage}\n" if passage else "") + "\n## 题目\n" + json.dumps(items, ensure_ascii=False, indent=1) +
            '\n\n只返回 JSON：{"answers": {"题目id": ["答案"]}, "doubts": {"题目id": "如果你认为答案不唯一、题干有歧义或句子不自然，在这里写原因"}}。\n'
            "选择题答案写字母；填空题只有一个空时，列出你认为都正确的写法；一个题干有多个空时，按空的顺序每空一个。没有疑问的题不要出现在 doubts 里。")
