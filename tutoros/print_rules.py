"""Print contract shared by the prompt compiler, native Word and the Typst projection."""
from collections import Counter
from random import Random
from math import ceil
import re


# Millimetres for measures, points for text. Values are copied to the resolved spec.
_COMMON = dict(version=2, binding=False, body_pt=12, line_pt=21, gap_pt=4, answer_mm=9,
               margin_x_mm=18, margin_y_mm=20,
               solution_lines=5, writing_lines=12, indent=0, columns=4,
               title_pt=16, section_pt=14, article_pt=13, direction_pt=11)
_OVERRIDES = {
    "chinese": dict(indent=2, numbered_paragraphs=True, writing_lines=24, solution_lines=3),
    "english": dict(indent=2, cloze_grid=True, writing_lines=12, solution_lines=3),
    "math": dict(equations=True, solution_lines=7, working=True),
    "zj_science": dict(equations=True, chemistry=True, solution_lines=6, working=True),
    "chemistry": dict(equations=True, chemistry=True, working=True),
    "physics": dict(equations=True, working=True),
    "zj_social": dict(materials=True, solution_lines=6),
}


def print_profile(base):
    return {**_COMMON, **_OVERRIDES.get(base, {})}


ESSAY_COLUMNS = 20
ESSAY_CELL_MM = 7
ESSAY_ROWS = 30


def essay_cell_mm(stem, direction, profile, rows=ESSAY_ROWS):
    # Reserve title, directions and wrapped prompt lines on A4 before sizing the squares.
    width = 210 - 2 * profile["margin_x_mm"]
    chars = max(1, int(width / (profile["body_pt"] * 25.4 / 72)) - 2)
    lines = sum(max(1, ceil(len(line) / chars)) for line in (direction + "\n" + stem).splitlines())
    available = 297 - 2 * profile["margin_y_mm"] - 22 - lines * profile["line_pt"] * 25.4 / 72
    return max(5, min(ESSAY_CELL_MM, int(available * 10 / rows) / 10))


def answer_area(q, kind, profile):
    """Resolve (kind, rows) once, before the native document and its PDF projection."""
    payload = q.get("payload") or {}
    area = q.get("answer_area", payload.get("answer_area"))
    stem = q.get("stem") or ""
    style = area.get("kind") if isinstance(area, dict) else area
    if style in ("none", "lines", "working", "essay_grid"):
        default = ESSAY_ROWS if style == "essay_grid" else 3
        count = area.get("lines", area.get("rows")) if isinstance(area, dict) else None
        if style == "none":
            return "none", 0
        return style, min(60, count) if type(count) is int and count > 0 else default
    if kind == "writing":
        size = re.findall(r"(\d{2,4})\s*(?:个?单词|词|字)", stem)
        if size:
            limit = min(1200, max(map(int, size)))
            if profile.get("numbered_paragraphs"):
                if limit >= 400:
                    return "essay_grid", max(ESSAY_ROWS, ceil((limit + 180) / ESSAY_COLUMNS))
                return "lines", max(3, ceil(limit / 30) + 1)
            return "lines", max(8, ceil(limit / 9) + 2)
        if profile.get("numbered_paragraphs") and re.search(
            r"微写作|片段写作|小练笔", f"{q.get('section_title') or ''}\n{stem}"
        ):
            return "lines", 6
        return "lines", profile["writing_lines"]
    if kind == "task_reading" and "____" in stem and not re.search(r"回答|简述|写出|说明|解释", stem):
        ans = "".join(str(a).strip() for a in (q.get("answers") or []))
        if not ans or (len(ans) == 1 and ans.upper() in "ABCDE"):
            return "none", 0
    if kind in ("short_answer", "task_reading", "solution"):
        working = profile.get("working") and "实验" not in q.get("section_title", "")
        parts = payload.get("subparts") or []
        score = q.get("points_value") or sum(p.get("points") or 0 for p in parts)
        actions = stem + "".join(p.get("text", "") for p in parts)
        extra = 2 if re.search("分析|论述|证明|推导|说明理由|解释原因", actions) else 0
        return ("working" if working else "lines"), max(profile["solution_lines"], len(parts) * 2,
            min(30, ceil(score * 0.8) + extra), (payload.get("work_lines") or 0) if working else 0)
    if kind in ("choice", "fill", "reading"):
        task = stem + "".join(p.get("text", "") for p in payload.get("subparts") or [])
        if re.search(r"(?:说明|简述|写出|解释|给出)(?:其|你的|判断的|计算|解题|推理|解答|主要|相关|的)*(?:原因|理由|过程|依据|步骤)", task):
            return "lines", 3
    return "none", 0


def part_lines(parts, lines):
    if not parts:
        return []
    weights = [(part.get("points") or 1) * (1.5 if re.search("分析|论述|证明|解释", part["text"]) else 1)
               for part in parts]
    counts = [0] * len(parts)
    for _ in range(lines):
        index = max(range(len(parts)), key=lambda i: (counts[i] == 0, weights[i] / (1 + counts[i])))
        counts[index] += 1
    return counts


def section_break(kind, first, profile, previous):
    area, lines = answer_area(first, kind, profile)
    return previous and (kind == "cloze" or area == "essay_grid" or
                         (kind == "writing" and area == "lines" and lines >= 8))


def print_instruction(base, kind):
    rules = []
    if kind in {"choice", "reading"}:
        rules.append("给足条件与设问，不拆到 parts。题干不直接给答案。逐项代回确认只有一个正确选项。每个选项独立，不用“以上皆是”等依赖顺序的选项。解析按内容说明理由，不引用选项字母。")
    if base == "english" and kind == "choice":
        rules.append("完整读回填好答案的句子，核对动词与修饰语、词性和比较范围。每题一空，排除同样成立的口语变体。")
    if kind == "fill":
        rules.append("每个作答位置用 ____ 标记，不用空格或答案代替空位。")
    if kind == "writing":
        rules.append("题面明写字数范围、情境与具体任务。范文和采分点只放在教师答案中。")
    if base == "chinese" and kind == "short_answer":
        rules.append("同篇文本只在本组 passage 给一次，按自然段或诗行换行，不预编段号；题干只写设问。")
    if base == "zj_social" and kind == "short_answer":
        rules.append("材料一、材料二各起一段放在 stem，给具体事实和必要年份。小问放在 parts，不在 stem 重复。"
                     "参考答案按小问列出关键词、证据及采分点，各点换行。")
    if base in {"physics", "chemistry", "zj_science"}:
        rules.append(r"量符号用数学斜体，单位、化学式元素用 \mathrm 正体，数字下标规范。计算题给足常数和单位。实验写清预处理、控制变量和观测条件，结论不能超出证据。")
    if base == "math":
        rules.append(r"分式写 \frac{分子}{分母}，根式写 \sqrt{}，方程组用 cases，变量与标准函数分开。")
    return "\n".join(rules)


_LETTERS = "ABCD"
_DEPENDENT = re.compile(r"以上(选项|说法)?(均|都|全)|上述(选项)?(均|都|全)|[A-D]、[A-D](两项|都|均)|"
                        r"(?:all|none) of (?:the )?above|both [A-D] and [A-D]", re.I)
_REFERENCE = re.compile(r"((?:选项|故选|应选|所以选|因此选|答案是|答案为|排除|选择|正确选项为)\s*)([A-D])(?![a-zA-Z])"
                        r"|(?<![a-zA-Z])([A-D])(?=项|选项|正确|错误|不符|符合|错[误，。]|[.．、：]\s*[^0-9])")


def stated_key(explanation):
    """Only an explicit choice conclusion, never a letter in a formula or an incidental reference."""
    keys = {a or b for a, b in re.findall(
        r"(?:^|[，。；：,;！\n]\s*)(?:故选|因此选|所以选|正确答案[是为]|答案[是为])\s*([A-E])(?=\s*(?:[。；，.,;！]|$))"
        r"|(?:^|[，。；：,;！\n]\s*)选项\s*([A-E])\s*是正确(?:的|答案|选项|的答案|的选项)(?=[。；，.,;！]|$)",
        explanation or "")}
    return keys.pop() if len(keys) == 1 else None


def balance_choices(rows, existing=()):
    """Permute new, independent four-way questions once, before any snapshot or bank write."""
    counts = Counter(q["answers"][0] for q in existing if len(q.get("answers", [])) == 1 and len(q.get("options", [])) == 4)
    for q in rows:
        options, answers = q["options"], q["answers"]
        if len(options) != 4 or not all(options) or len(answers) != 1 or answers[0] not in tuple(_LETTERS):
            continue
        answer = answers[0]
        if any(_DEPENDENT.search(o) for o in options):
            counts[answer] += 1
            continue
        rng = Random((q.get("stem") or "") + "\n".join(options))
        least = min(counts[c] for c in _LETTERS)
        candidates = [c for c in _LETTERS if counts[c] == least]
        target = rng.choice(candidates) if sum(counts.values()) else answer
        counts[target] += 1
        if target == answer:
            continue
        order = list(_LETTERS)
        order.remove(answer)
        rng.shuffle(order)
        order.insert(_LETTERS.index(target), answer)
        mapping = dict(zip(order, _LETTERS))
        q.update(options=[options[_LETTERS.index(c)] for c in order], answers=[target])
        q["explanation"] = _REFERENCE.sub(
            lambda m: (m[1] or "") + mapping[m[2] or m[3]], q.get("explanation") or "")
