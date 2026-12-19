"""Math conversions return a math body, or a standalone #raw(...) placeholder."""
import re
import warnings as runtime_warnings

try:
    from tex2typst import tex2typst
except (ImportError, OSError):
    tex2typst = None


class TypstEscaper:
    @staticmethod
    def escape_string(text: str) -> str:
        return (text.replace("\\", "\\\\").replace('"', '\\"')
                .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))

    @staticmethod
    def escape_markup(text: str) -> str:
        # Structural breaks are represented by LineBreak nodes.
        text = " ".join(text.splitlines()) if text else ""
        text = re.sub(r"(?i)(https?):(?=//)", r"\1\\:", text.replace("\\", "\\\\"))
        return re.sub(r"""[#$*_\x60<>@\[\]~=+\-/"']""", lambda m: "\\" + m[0], text)


_SYMBOLS = {name: name for name in (
    "times div alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu "
    "xi pi rho sigma tau upsilon phi chi psi omega Gamma Delta Theta Lambda Xi Pi "
    "Sigma Upsilon Phi Psi Omega"
).split()}
_SYMBOLS.update(approx="approx", le="lt.eq", ge="gt.eq", ne="eq.not", cdot="dot", pm="plus.minus", rightarrow="arrow.r", to="arrow.r",
                leftarrow="arrow.l", leftrightarrow="arrow.l.r", uparrow="arrow.t",
                downarrow="arrow.b", circ="circle.small", rightleftharpoons="harpoons.rtlb")
_TOKEN = re.compile(r"\\[A-Za-z]+|[0-9]+|[A-Za-z]|[\[\]{}^_=+\-*/(),.]|\\%|[\u4e00-\u9fff\u3001\uff0c℃°]+|\s+")


def _fallback(expr: str) -> str:
    # mhchem uses ASCII reaction arrows and implicit subscripts on element symbols.
    if r"\ce{" in expr:
        expr = expr.replace("<=>", r"\rightleftharpoons ").replace("->", r"\rightarrow ")
        expr = re.sub(r"([A-Z][a-z]?|\))([0-9]+)", r"\1_{\2}", expr)
        expr = re.sub(r"\^([0-9]*[+-])", r"^{\1}", expr)
    system = re.fullmatch(r"\\begin\{(cases|matrix|aligned)\}(.+)\\end\{\1\}", expr)
    if system:
        rows = system[2].split(r"\\")
        render = "cases" if system[1] == "cases" else "mat"
        sep = ", " if render == "cases" else "; "
        return render + "(" + sep.join(", ".join(_fallback(cell) for cell in row.split("&")) for row in rows) + ")"
    tokens = _TOKEN.findall(expr)
    if "".join(tokens) != expr:
        raise ValueError("unsupported character")
    tokens = [token for token in tokens if not token.isspace()]
    index = 0

    def group(allow_empty: bool = False) -> str:
        nonlocal index
        if index == len(tokens) or tokens[index] != "{":
            raise ValueError("missing argument")
        index += 1
        body = sequence("}")
        if (not body and not allow_empty) or index == len(tokens) or tokens[index] != "}":
            raise ValueError("empty or unclosed group")
        index += 1
        return body

    def bracket_group() -> str:
        nonlocal index
        index += 1
        body = sequence("]")
        if index == len(tokens) or tokens[index] != "]":
            raise ValueError("unclosed bracket group")
        index += 1
        return body

    def atom() -> str:
        nonlocal index
        if index == len(tokens):
            raise ValueError("missing operand")
        token = tokens[index]
        if token == "{":
            return "(" + group() + ")"
        index += 1
        if token == r"\frac":
            return f"frac({group()}, {group()})"
        if token == r"\sqrt":
            return f"sqrt({group()})"
        if token in {r"\ce", r"\mathrm", r"\text"}:
            upright = group().replace("/", r"\/")
            return f"upright({upright})"
        if token in {r"\xrightarrow", r"\xleftarrow"}:
            below = bracket_group() if index < len(tokens) and tokens[index] == "[" else ""
            above = group(allow_empty=True)
            arrow = "arrow.r" if token == r"\xrightarrow" else "arrow.l"
            args = [arg for arg in (f"t: {above}" if above else "", f"b: {below}" if below else "") if arg]
            return f"attach(stretch({arrow}), {', '.join(args)})" if args else arrow
        if token == r"\%":
            return '"%"'
        if token.startswith("\\"):
            return _SYMBOLS[token[1:]]
        if token in {"}", "_", "^"}:
            raise ValueError("unexpected token")
        if not token.isascii():
            return f'"{TypstEscaper.escape_string(token)}"'
        return token

    def sequence(stop: str = "}") -> str:
        nonlocal index
        parts = []
        while index < len(tokens) and tokens[index] != stop:
            if tokens[index] in {"^", "_"}:
                if not parts:
                    raise ValueError("missing base")
                operator = tokens[index]
                index += 1
                parts[-1] += operator + atom()
            else:
                parts.append(atom())
        return " ".join(parts)

    result = sequence()
    if not result or index != len(tokens):
        raise ValueError("invalid formula")
    return result


def compile_math(expr: str, dialect: str, *, warnings: list[str] | None = None) -> str:
    body = expr.strip().replace("\u2009", " ").replace("\u2002", " ").replace("\u2003", " ")
    while len(body) >= 2 and body.startswith("$") and body.endswith("$"):
        body = body[1:-1].strip()
    if dialect == "typst":
        return body
    # OMML exports a literal percent. TeX otherwise treats the rest of the equation as a comment.
    body = re.sub(r"(?<!\\)%", r"\\%", body)
    if dialect != "latex":
        raise ValueError(f"未知公式语法 {dialect}")
    try:
        if tex2typst is not None:
            result = tex2typst(body, non_strict=False)
            if r"\mathrm{" in body and result:
                # Inside a physical unit a slash is printed as a slash, even inside a fraction.
                result = re.sub(r"upright\(([^()]*)\)", lambda m: re.sub(r"(?<!\\)/", r"\\/", m[0]), result)
            # The native converter can echo unknown macros as unbound identifiers.
            macros = set(re.findall(r"(?<!\\)\\([A-Za-z]+)", body))
            known = _SYMBOLS.keys() | set(
                "sqrt frac sin cos tan log ln exp lim min max det gcd mod abs norm begin end cases matrix aligned "
                "sec csc cot sinh cosh tanh arcsin arccos arctan arg dim ker "
                "sum prod int sup inf mat vec hat tilde bar ce text mathrm rightarrow rightleftharpoons".split()
            )
            if (result and not re.search(r"[#$]", result)
                    and not re.search(r"\b(?:ce|mathrm|rightleftharpoons|rightarrow|xrightarrow|xleftarrow)\b", result)
                    and not (macros - known) & set(re.findall(r"[A-Za-z]+", result))):
                return result
    except Exception:
        pass
    try:
        return _fallback(body)
    except (ValueError, KeyError, RecursionError):
        message = "无法转译 LaTeX 公式，已保留原文。"
        if warnings is None:
            runtime_warnings.warn(message, stacklevel=2)
        else:
            warnings.append(message)
        return f'#raw("{TypstEscaper.escape_string(expr)}")'
