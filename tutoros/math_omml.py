"""Render the supported elementary LaTeX notation as editable Office Math."""
import re

from docx.oxml import OxmlElement
from docx.oxml.ns import qn


TOKEN = re.compile(r"\\[A-Za-z]+|\\[^\n]|[^\n]")
SYMBOLS = {"angle": "∠", "perp": "⊥", "parallel": "∥", "triangle": "△", "circ": "°", "deg": "°",
           "times": "×", "cdot": "·", "div": "÷", "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥",
           "ne": "≠", "neq": "≠", "sim": "∽", "cong": "≌", "simeq": "≃", "pm": "±", "mp": "∓",
           "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
           "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "θ", "kappa": "κ", "lambda": "λ",
           "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "varrho": "ρ", "sigma": "σ",
           "tau": "τ", "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
           "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π",
           "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
           "quad": " ", "qquad": "  ", ",": " ", ";": " ", ":": " ", " ": " ", "!": "",
           "{": "{", "}": "}", "%": "%", "vert": "|", "lvert": "|", "rvert": "|",
           "to": "→", "rightarrow": "→", "longrightarrow": "⟶", "uparrow": "↑", "downarrow": "↓",
           "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔", "implies": "⇒", "iff": "⇔",
           "Longrightarrow": "⟹", "Longleftarrow": "⟸", "Longleftrightarrow": "⟺",
           "leftrightarrow": "↔", "rightleftharpoons": "⇌", "infty": "∞",
           "approx": "≈", "propto": "∝", "equiv": "≡",
           "in": "∈", "notin": "∉", "ni": "∋", "cup": "∪", "cap": "∩",
           "subset": "⊂", "subseteq": "⊆", "supset": "⊃", "supseteq": "⊇",
           "emptyset": "∅", "varnothing": "∅", "setminus": "∖",
           "forall": "∀", "exists": "∃", "neg": "¬", "land": "∧", "lor": "∨",
           "sum": "∑", "prod": "∏", "int": "∫", "dots": "…", "cdots": "⋯", "ldots": "…",
           "odot": "⊙", "square": "□", "Box": "□", "mid": "∣", "because": "∵", "therefore": "∴",
           "bot": "⊥", "top": "⊤", "prime": "′", "ast": "∗", "bullet": "•"}
FUNCTIONS = {"min", "max", "sin", "cos", "tan", "cot", "sec", "csc",
             "arcsin", "arccos", "arctan", "log", "ln", "lg", "exp", "lim", "sup", "inf", "mod"}
BLACKBOARD = {"R": "ℝ", "Z": "ℤ", "N": "ℕ", "Q": "ℚ", "C": "ℂ", "P": "ℙ", "E": "𝔼"}
FRACTION_PROMPT = (
    r"面向学生和教师的题干、选项、答案、解析和评分中，所有分数与分式统一使用标准 LaTeX "
    r"\frac{分子}{分母}，禁止用斜杠 / 表示分式。JSON 中须转义反斜杠。"
)

_TERM = r"(?:\([^()\n/]+\)|(?:\d+(?:\.\d+)?|[A-Za-z])(?:[_^](?:\{[^{}]+\}|[A-Za-z0-9]))*)"
_SLASH_FRACTION = re.compile(
    rf"(?<![A-Za-z0-9.\\/])(?P<top>{_TERM})\s*/\s*(?P<bottom>{_TERM})(?![A-Za-z0-9./]|\s*/)"
)
_UPRIGHT = re.compile(r"(\\(?:text|mathrm|ce)\{(?:[^{}]|\{[^{}]*\})*\})")


def stack_legacy_fractions(source):
    """Format simple, unambiguous slash operands in saved math papers for Word."""
    def fraction(match):
        if match.string[:match.start()].rstrip().endswith("/"):
            return match[0]
        top, bottom = match.group("top", "bottom")
        return r"\frac{" + top.removeprefix("(").removesuffix(")") + "}{" + bottom.removeprefix("(").removesuffix(")") + "}"

    return "".join(part if index % 2 else _SLASH_FRACTION.sub(fraction, part)
                   for index, part in enumerate(_UPRIGHT.split(source)))


def _element(name, *children, value=None, text=None):
    block = OxmlElement(f"m:{name}")
    if value is not None:
        block.set(qn("m:val"), value)
    if text is not None:
        block.text = text
    block.extend(children)
    return block


def _text(value, *, upright=False):
    chars = _element("t", text=value)
    if value != value.strip():
        chars.set(qn("xml:space"), "preserve")
    if upright:
        return _element("r", _element("rPr", _element("sty", value="p")), chars)
    return _element("r", chars)


class _Formula:
    def __init__(self, source):
        self.tokens = iter(TOKEN.findall(source))
        self.token = next(self.tokens, "")

    def take(self, expected=None):
        token = self.token
        if not token or expected is not None and token != expected:
            raise ValueError("公式分组不完整。")
        self.token = next(self.tokens, "")
        return token

    def group(self, depth):
        while self.token == " ":
            self.take()
        if self.token != "{":
            return [self.atom(depth)]
        self.take("{")
        result = self.sequence("}", depth + 1)
        self.take("}")
        if not result:
            raise ValueError("公式分组为空。")
        return result

    def environment(self, depth):
        self.take("{")
        name = self.environment_name()
        if name not in {"cases", "aligned", "gathered", "matrix", "pmatrix", "bmatrix"}:
            raise ValueError(f"公式环境暂不支持：{name}")
        rows, cells = [], []
        while True:
            cells.append(self.sequence(("&", r"\\", r"\end"), depth + 1))
            if self.token == "&":
                self.take()
                continue
            rows.append(cells)
            cells = []
            if self.take() == r"\end":
                self.take("{")
                if self.environment_name() != name:
                    raise ValueError("公式环境的开头和结尾不一致。")
                break
        width = max(map(len, rows))
        matrix = _element("m", *(_element("mr", *(_element("e", *cell) for cell in
                          [*row, *([[]] * (width - len(row)))])) for row in rows))
        delimiters = {"cases": ("{", ""), "pmatrix": ("(", ")"), "bmatrix": ("[", "]")}
        if name in delimiters:
            left, right = delimiters[name]
            return _element("d", _element("dPr", _element("begChr", value=left),
                                          _element("endChr", value=right)), _element("e", matrix))
        return matrix

    def environment_name(self):
        letters = []
        while self.token != "}":
            letters.append(self.take())
        self.take("}")
        return "".join(letters)

    def raw_group(self):
        self.take("{")
        chars = []
        level = 1
        while level:
            char = self.take()
            level += (char == "{") - (char == "}")
            if level:
                chars.append(char)
        return "".join(chars)

    def atom(self, depth):
        if depth > 18:
            raise ValueError("公式嵌套过深。")
        token = self.take()
        if token == r"\ce":
            formula = self.raw_group()
            formula = re.sub(r"([A-Z][a-z]?|\))([0-9]+)", lambda m: m[1] + "_{" + m[2] + "}", formula)
            formula = re.sub(r"\^([0-9]*[+-])", lambda m: "^{" + m[1] + "}", formula)
            formula = re.sub(r"\\[A-Za-z]+|[A-Z][a-z]?",
                             lambda m: m[0] if m[0].startswith("\\") else r"\mathrm{" + m[0] + "}", formula)
            formula = formula.replace("<=>", r"\rightleftharpoons ").replace("->", r"\rightarrow ")
            return _element("box", _element("e", *_Formula(formula).sequence(depth=depth + 1)))
        if token == r"\xrightarrow":
            below = []
            if self.token == "[":
                self.take()
                below = self.sequence("]", depth + 1)
                self.take("]")
            above = self.group(depth + 1)
            arrow = _element("e", _text("⟶"))
            if below:
                return _element("sSubSup", arrow, _element("sub", *below), _element("sup", *above))
            return _element("sSup", arrow, _element("sup", *above))
        if token == r"\begin":
            return self.environment(depth)
        if token == "{":
            values = self.sequence("}", depth + 1)
            self.take("}")
            return _element("box", _element("e", *(values or [_text(" ")])))
        if token in (r"\frac", r"\dfrac", r"\tfrac"):
            top, bottom = self.group(depth + 1), self.group(depth + 1)
            return _element("f", _element("num", *top), _element("den", *bottom))
        if token == r"\sqrt":
            degree = []
            if self.token == "[":
                self.take()
                degree = self.sequence("]", depth + 1)
                self.take("]")
            expression = self.group(depth + 1)
            return _element("rad", _element("radPr", _element("degHide", value="0" if degree else "1")),
                            _element("deg", *degree), _element("e", *expression))
        if token in ("|", r"\lvert"):
            close = "|" if token == "|" else r"\rvert"
            values = self.sequence(close, depth + 1)
            self.take(close)
            if not values:
                raise ValueError("绝对值中缺少表达式。")
            return _element("d", _element("dPr", _element("begChr", value="|"), _element("endChr", value="|")),
                            _element("e", *values))
        if token in (r"\mathrm", r"\text", r"\mathbf", r"\boldsymbol"):
            body = self.raw_group()
            if not body:
                raise ValueError("公式文字为空。")
            if not re.search(r"[{}_^\\$]", body):
                return _text(body, upright=True)
            children = _Formula(body).sequence(depth=depth + 1)
            for run in (run for child in children for run in child.iter(qn("m:r"))):
                if run.find(qn("m:rPr")) is None:
                    run.insert(0, _element("rPr", _element("sty", value="p")))
            return _element("box", _element("e", *children))
        if token == r"\mathbb":
            body = self.raw_group().strip()
            if not body:
                raise ValueError("黑板粗体内容为空。")
            return _text("".join(BLACKBOARD.get(ch, ch) for ch in body), upright=True)
        if token == r"\underline":
            return _element("bar", _element("barPr", _element("pos", value="bot")), _element("e", *self.group(depth + 1)))
        if token in (r"\overline", r"\bar"):
            return _element("bar", _element("barPr", _element("pos", value="top")), _element("e", *self.group(depth + 1)))
        if token in (r"\vec", r"\overrightarrow"):
            return _element("acc", _element("accPr", _element("chr", value="⃗")), _element("e", *self.group(depth + 1)))
        if token in (r"\widehat", r"\hat"):
            return _element("acc", _element("accPr", _element("chr", value="̂")), _element("e", *self.group(depth + 1)))
        if token.startswith("\\"):
            if token[1:] in FUNCTIONS:
                return _text(token[1:], upright=True)
            if token[1:] not in SYMBOLS:
                raise ValueError(f"公式含未支持的符号：{token}")
            return _text(SYMBOLS[token[1:]])
        if token in ("{", "}", "_", "^", "$"):
            raise ValueError("公式分组或上下标位置无效。")
        return _text(token.replace("-", "−"))

    def sequence(self, ending="", depth=0):
        values = []
        endings = (ending,) if isinstance(ending, str) else ending
        while self.token and self.token not in endings:
            if self.token in (" ", r"\left", r"\right", r"\displaystyle", r"\textstyle", r"\limits"):
                self.take()
                continue
            base = self.atom(depth)
            scripts = {}
            while self.token in (r"\limits", r"\nolimits"):
                self.take()
            while self.token in ("_", "^"):
                mark = self.take()
                if mark in scripts:
                    raise ValueError("公式重复设置同一上下标。")
                scripts[mark] = self.group(depth + 1)
            if scripts:
                variant = "sSubSup" if len(scripts) == 2 else "sSub" if "_" in scripts else "sSup"
                base = _element(variant, _element("e", base),
                                *(_element(name, *scripts[mark]) for mark, name in (("_", "sub"), ("^", "sup"))
                                  if mark in scripts))
            values.append(base)
        return values


def equation(source):
    if (not isinstance(source, str) or not source.strip() or len(source) > 650
            or any(ord(char) < 32 for char in source)):
        raise ValueError("公式须为 1–650 字符的单行表达式。")
    values = _Formula(source.strip()).sequence()
    if not values:
        raise ValueError("公式缺少表达式。")
    return _element("oMath", *values)


def append_equation(paragraph, source):
    paragraph._p.append(equation(source))
