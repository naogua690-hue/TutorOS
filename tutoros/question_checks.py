"""Subject-card checks for generated items. Unsupported chemistry is advisory."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import re

from tutoros.math_verify import _atoms
from backend.app.services.subject_specs import programmatic_checks


def chem_balance_check(equation):
    if not isinstance(equation, str) or len(equation) > 300:
        return None
    equation = equation.strip().strip("$")
    equation = re.sub(r"\\(?:rightarrow|rightleftharpoons|to)\b|<=>|⇌", "→", equation)
    if equation.startswith(r"\ce{") and equation.endswith("}"):
        equation = equation[4:-1]
    equation = re.sub(r"\\mathrm\{([A-Za-z0-9]+)\}",r"\1",equation)
    equation = re.sub(r"_\{(\d+)\}|_(\d)",lambda m:m[1] or m[2],equation)
    sides = re.split(r"→|->|=", equation)
    if len(sides) != 2:
        return None
    totals = []
    for side in sides:
        counts = Counter()
        for term in side.split("+"):
            match = re.fullmatch(r"\s*([1-9]\d{0,2})?\s*([A-Z][A-Za-z0-9()]*)[↑↓]?\s*", term)
            if not match:
                return None
            factor, formula = match.groups()
            try:
                atoms = _atoms(formula)
            except ValueError:
                return None
            for element, count in atoms.items():
                counts[element] += int(factor or 1) * count
        totals.append(counts)
    return totals[0] == totals[1]


_FIGURE_REFERENCE = re.compile(
    r"如[下右左上]?图(?:所示|[（(：:，,。；;\s\d]|$)|(?:见|根据|观察)[下右左上]图"
    r"|(?:见|根据|观察)图(?=[，。；：\s\d]|中|所示|$)"
    r"|(?:阅读|读|看|观察|根据|依据|结合|由|从)"
    r"(?:(?!绘|画|制作|设计|作图|(?<!示)意图)[^，。！？；、\n]){0,36}?图(?:表)?"
    r"(?=[，。；：、\s\d]|中|可|所示|回答|完成|判断|分析|并|$)"
    r"|(?:^|[，。；：在按从由据])\s*图中|[上下左右]图(?!书|形)|图示(?:中|为|的|装置|实验|电路)"
    r"|(?:如|见)图(?=[甲乙丙丁A-Z])|(?:见|如)所示图|图[甲乙丙丁一二三四五1-9](?:中|所示|为|[，。；：])"
    r"|(?i:\b(?:as shown in|look at|see|according to|refer to)\s+(?:the\s+)?(?:figure|diagram|picture|graph|map)\b)"
)

_ANSWER_MARKER = re.compile(
    r"(?:【(?:参考答案|正确答案|答案|答案解析|解析)】[ \t]*[:：]?"
    r"|(?:^|[\s。？?!！；;，,（(])(?:参考答案|正确答案|答案|答案解析|解析|Answer key|Correct answer)[ \t]*[:：]"
    r"|(?:^|[（(。.!?！？])[ \t]*Answer[ \t]*[:：])[ \t]*"
    r"(?![（(【\[][\s_＿]*[）)】\]])[^\s_＿:：]"
    r"|正确答案[为是]\s*[A-E](?:[。．\s）)]|$)",
    re.I | re.M,
)

_EM_DOT_REF = re.compile(r"加点(?:的)?(?:字|词|词语|成语|汉字)|带点(?:的)?(?:字|词)")
_EM_DOT_TAG = re.compile(r"<em-dot>[^<\n]+</em-dot>")


def references_figure(text):
    return isinstance(text, str) and bool(_FIGURE_REFERENCE.search(text))


def check_card_fields(raw, subject_id, switches=None, *, check_rubric=True):
    from tutoros.output_normalizer import has_meta_talk
    explanation = str(raw.get("explanation") or "").strip()
    keys = raw.get("answers") or []
    if (re.search(r"(?:^|[，,。；;！!\n：:\s])(?:本题作废|(?:需要?|请|应)?重新命题)[。！!.\s]*$", explanation)
            or (raw.get("options") and len(keys) == 1 and keys[0] in tuple("ABCDE")
                and re.search(r"(?:^|[，,。；;！!\n：:\s])(?:所有|全部|以上|四个|各)?选项(?:均|都|全)(?:不正确|错误|不符合题意)"
                              r"|(?:^|[，,。；;！!\n：:\s])(?:无正确选项|没有正确选项|没有一个选项正确)", explanation))):
        raise ValueError("解析明确撤题或否定全部选项，请重新生成。")
    from tutoros.math_calculation import incorrect_equality
    if incorrect_equality(explanation):
        raise ValueError("解析算错，等式两边不相等。")
    if has_meta_talk(raw):
        raise ValueError("题目或解析含模型自修正草稿，请重新生成。")
    if switches is None:
        switches = {"orphan_figure_check": True,
                    "chem_balance_check": "chem_balance_check" in programmatic_checks(subject_id)}
    chemistry = None
    stem = raw.get("stem")
    blocks = (raw.get("payload") or {}).get("content", [])
    if isinstance(stem, str) and _ANSWER_MARKER.search(stem):
        raise ValueError("学生题面含教师答案或解析，请移至答案区。")
    if subject_id == "chinese" and isinstance(stem, str) and _EM_DOT_REF.search(stem):
        options_text = "\n".join(str(o) for o in (raw.get("options") or []) if o)
        if not (_EM_DOT_TAG.search(stem) or _EM_DOT_TAG.search(options_text)):
            raise ValueError("题干提及加点字词，但未使用 <em-dot>...</em-dot> 标记考查字词。")
    if switches["orphan_figure_check"] and references_figure(stem):
        if not any(isinstance(b, dict) and b.get("type") == "image" and b.get("asset_id") for b in blocks):
            raise ValueError("题干引用了未附的图。")
    if switches["chem_balance_check"]:
        values = list(raw.get("answers") or [])
        options = raw.get("options") or []
        if len(values)==1 and options and values[0] in tuple("ABCDE"[:len(options)]):
            values = [options["ABCDE".index(values[0])]]
        equations = [v for v in values if isinstance(v,str)
                     and re.search(r"→|->|=|⇌|\\(?:rightarrow|rightleftharpoons|to)\b",v)]
        if raw.get("chemical_equation"):
            equations.append(raw["chemical_equation"])
        results = [chem_balance_check(v.strip("$")) for v in equations if isinstance(v,str)]
        chemistry = "checked" if results and all(results) else "undetermined"
        if False in results:
            raise ValueError("化学方程式两侧原子数不守恒。")
    if check_rubric and (raw.get("qtype") in {"solution", "task", "writing"} or raw.get("rubric")):
        try:
            marks = [Decimal(str(step["score"])) for step in raw["rubric"]]
            score = Decimal(str(raw["score"]))
            if marks and score.is_finite() and score > 0 and all(m.is_finite() and m >= 0 for m in marks) and sum(marks) == score:
                return chemistry
        except (TypeError, KeyError, ValueError, InvalidOperation):
            pass
        raise ValueError("分步采分点之和须等于本题总分。")
    return chemistry
