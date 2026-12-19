"""Compile model-authored numeric conditions into the exact surface Core checks."""
from hashlib import sha256
import re

from tutoros.math_verify import expression, normalize_math, quadratic_interval, verify


CONTRACTS = {1: "arithmetic", 4: "median", 5: "function", 6: "parallel_angle", 8: "algebra", 9: "vertex",
             10: "inscribed_angle",
             11: "arithmetic", 12: "function", 13: "polygon_sum", 14: "weighted_average",
             15: "inequality", 16: "similar_scale", 17: "equation", 23: "quadratic_interval"}
M = "$"
_SI_UNIT = (r"(?:km|cm|mm|μm|nm|kg|mg|mol|mmol|kPa|MPa|kJ|kW|kV|mA|mL|Hz|kHz|"
            r"min|°C|Ω|V|A|N|J|W|Pa|g|L|l|m|s|h|K|C|F|T)")
_UNIT_FACTOR = rf"{_SI_UNIT}(?:\s*\^(?:\{{[+-]?\d+\}}|[+-]?\d+)|[⁻⁰¹²³⁴⁵⁶⁷⁸⁹]+)?"
_UNIT_SUFFIX = re.compile(rf"(?<=[0-9)}}])\s*{_UNIT_FACTOR}(?:\s*[/·⋅*]\s*{_UNIT_FACTOR})*\s*$")


def _split_unit(value):
    if not isinstance(value, str):
        return str(value), ""
    text = value.replace(r"\cdot", "·").replace(r"\Omega", "Ω")
    text = re.sub(r"\\(?:[ ,;:!]|q?quad\b|(?:thin|med|thick|en)space\b)", "", text)
    text = re.sub(r"\$|\\(?:text|mathrm)\{((?:[^{}]|\{[^{}]*\})*)\}",
                  lambda match: match[1] or "", text)
    match = _UNIT_SUFFIX.search(text)
    return (text[:match.start()], match[0].strip()) if match else (text, "")

PROMPT = """带 check_kind 的题必须返回 verification，kind 严格等于 check_kind。系统用这些条件生成印刷题面，因此 verification 必须写原始条件，不能写已简化的答案或新条件。
arithmetic/algebra/vertex：expression 原式。function：expression 只写函数右端，at 为自变量的代入值。equation：expression、right 分别为等号左右，两字段均不带等号。inequality：expression、right、operator（< <= > >=之一）。
median：values 为课堂数据数组。weighted_average：values、weights 为等长数组且权重为正。polygon_sum：sides 为整数边数。
parallel_angle：angle 为整数已知角度，relation 填 corresponding（同位）、alternate（内错）或 consecutive（同旁内）。inscribed_angle：angle 为小于 180 的整数圆心角，选项给 4 个圆周角度数。similar_scale：values 依次为 AB、DE、AC 的三个正数，求相似三角形对应边 DF。三个题型不提供图，只用上述条件。
quadratic_interval：出 y=(x-m)^2+base 在 [low,high] 上的两问。base、low、high、at、target 均为 ±30 内的整数，low<high，target>base。第一问给定 m=at 求最小值与最大值，第二问求最小值等于 target 时所有 m。answers 依次填最小值、最大值、从小到大的两个 m，每值一项。
变量默认 x，仅 verification 内供程序读取的原始表达式用 *、/、^ 和括号。每个选项写实际数学答案；因式分解使用可分解的整系数二次或三次多项式，选项只写右边的乘积式；顶点用 (横坐标,纵坐标)；不等式答案写 x<=3 或 -2<x<=3 一类的单连续区间。
带 check_kind 的解方程题只要求解方程并检验，answers 逐个写不带 x= 的实数根，出有非空有限实根的题。
verification 内禁止另给 expected；程序直接用卷面题键，并对四个客观选项逐个验算。其他能直接计算的题也提供同一 verification。"""


def _interval(values, variable):
    if len(values) != 1:
        return None
    text = normalize_math(values[0])
    v = re.escape(variable)
    if match := re.fullmatch(v + r"(<=|>=|<|>)(.+)", text):
        operator, edge = match.groups()
        return [[None, edge, True, operator == "<"]] if operator.startswith("<") else [[edge, None, operator == ">", True]]
    if match := re.fullmatch(r"(.+?)(<=|<)" + v + r"(<=|<)(.+)", text):
        low, left, right, high = match.groups()
        return [[low, high, left == "<", right == "<"]]
    return None


def verify_key(spec, values):
    """Verify the key actually used by the paper or bank."""
    kind = spec.get("kind")
    unit = ""
    variable = spec.get("variable", "x")
    if not isinstance(variable, str):
        return verify(spec)
    if kind == "inequality":
        expected = _interval(values, variable)
    else:
        numeric_kinds = {"arithmetic", "similar_scale", "weighted_average", "median", "function",
                         "parallel_angle", "inscribed_angle", "polygon_sum"}
        if kind in numeric_kinds:
            parsed = [_split_unit(value) for value in values]
            if kind == "arithmetic" and len(parsed) == 1:
                unit = parsed[0][1]
            values = [number for number, _ in parsed]
        values = [re.sub(r"^[A-Za-z](?:_?\d+)?=", "", normalize_math(value)).removesuffix("°")
                  for value in values]
        if kind == "quadratic_interval":
            expected = [re.sub(r"^(?:min|max)=", "", value) for value in values]
        elif kind == "equation":
            expected = [re.sub(r"^[A-Za-z](?:_?\d+)?=", "", value)
                        for entry in values for value in re.split(r"[,，、;；]", entry)]
        elif kind == "vertex":
            expected = values[0].strip("()").split(",") if len(values) == 1 else None
        elif kind == "chemical_balance":
            try:
                expected = [int(value) for value in re.split(r"[:,、;]", ",".join(values).strip("()"))]
            except ValueError:
                expected = None
        else:
            expected = values[0] if len(values) == 1 else None
    result = verify({**spec, "expected": expected})
    if unit and result["status"] == "mismatch" and _possible_conversion(spec["expression"], expected, unit):
        return {"status": "undetermined", "tokens": 0, "message": "含单位换算，建议核对。"}
    return result


def _possible_conversion(expression, expected, unit):
    # A dimensionless expression cannot establish the unit of the result.
    compound = any(op in unit for op in "/·⋅*^²³")
    scaled = re.match(r"[kMcmμn][a-zA-Z]", unit) and unit not in ("min", "mol")
    if not (compound or scaled):
        return False
    from tutoros.math_verify import _numeric
    import sympy as sp
    x = sp.Symbol("x", real=True)
    try:
        actual = _numeric(expression, x).doit()
        if actual == 0:
            return False
        ratio = _numeric(expected, x).doit() / actual
        factors = {10, 100, 1000, 10**6, 10**9}
        if unit.replace(" ", "") in {"m/s", "km/h"}:
            factors.add(sp.Rational(18, 5))
        return ratio in factors or (ratio != 0 and 1 / ratio in factors)
    except (ArithmeticError, TypeError, ValueError):
        return False


def verify_surface(spec, values, item):
    """A model-supplied calculation is not by itself proof about the printed task."""
    stem = item["stem"]
    kind = spec.get("kind")
    inconclusive = {"status": "undetermined", "tokens": 0, "message": "验算条件没有完整覆盖题面，建议核对。"}
    expression = str(spec.get("expression", ""))
    if kind == "equation":
        # Multi-blank step-by-step equation fills (e.g. "移项得 ____，系数化为1得 ____") carry
        # intermediate expressions in answers rather than multiple roots of the equation.
        if len(re.findall(r"_{2,}", stem)) > 1 and len(values) > 1:
            return inconclusive
        # Parameter questions ask for a different value than the root of the supplied equation.
        target = re.search(r"(?:则|求)\s*\$?([a-zA-Z])\$?\s*(?:的值|的取值范围|=_{2,})", stem)
        if target and target[1] != spec.get("variable", "x"):
            return inconclusive
    # The denominator is part of the domain. A numerator-only check can add extraneous roots.
    if kind == "equation" and re.search(r"\\[dt]?frac\{[^{}]*\}\{[^{}]*[a-zA-Z]", stem) and "/" not in normalize_math(expression):
        return inconclusive
    if kind == "arithmetic" and item.get("options"):
        printed = normalize_math(stem)
        source = normalize_math(expression)
        if source not in printed and any(source == normalize_math(o) for o in item["options"]):
            return inconclusive
    result = verify_key(spec, values)
    if result["status"] != "mismatch" or kind != "arithmetic" or len(values) != 1:
        return result
    numeric, unit = _split_unit(values[0])
    numeric = numeric.strip()
    if not re.fullmatch(r"-?\d{1,15}(?:\.\d{1,10})?", numeric):
        return result
    rounded = re.search(r"约为|大约|近似|保留|精确到|取整", stem)
    if not rounded and not (unit and item.get("options")):
        return result
    # Accept only the matching rounded value at the stated/displayed precision.
    # A value merely close to the key is never a substitute for an exact answer.
    from tutoros.math_verify import _numeric
    import sympy as sp
    try:
        actual = _numeric(expression, sp.Symbol("x", real=True))
        places = len(numeric.partition(".")[2])
        limit = sp.Rational(1, 2 * 10**places)
        if abs(actual - sp.Rational(numeric)) < limit:
            if not rounded:
                return dict(inconclusive, message="与选项显示精度一致，题干未注明取近似值。")
            return {"status": "checked", "tokens": 0, "message": f"按题面精度取近似值为 {numeric}。"}
    except (ArithmeticError, TypeError, ValueError):
        return inconclusive
    return result


def _tex(value):
    value = normalize_math(value)
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9.+*/^()-]{1,160}", value):
        raise ValueError("印刷表达式含无法验算的符号。")
    value = value.replace("**", "^").replace("*", r"\cdot ")
    value = re.sub(r"\^(-?\d+)", r"^{\1}", value)
    return re.sub(r"\bsqrt\(([^()]+)\)", r"\\sqrt{\1}", value)


def _factorization_options(spec):
    """Rebuild unusable distractors from the polynomial the model authored."""
    import sympy as sp

    x = sp.Symbol(spec.get("variable", "x"), real=True)
    polynomial, denominators = expression(spec["expression"], x)
    if any(denominator.free_symbols for denominator in denominators) or not polynomial.is_polynomial(x):
        raise ValueError("因式分解须提供多项式原式。")
    poly = sp.Poly(sp.simplify(polynomial), x)
    if not 2 <= poly.degree() <= 3 or any(not value.is_Integer for value in poly.all_coeffs()):
        raise ValueError("因式分解仅从整系数二次或三次多项式重建选项。")
    coefficient, factors = poly.factor_list()
    if sum(power for _, power in factors) < 2:
        raise ValueError("因式分解原式不可分解为两个非常数因式。")
    (factor, power), *rest = factors
    remainder = sp.Mul(coefficient, factor.as_expr()**(power - 1),
                       *(other.as_expr()**count for other, count in rest))
    shifted = [sp.Mul(factor.as_expr() + shift, remainder) for shift in (0, -1, 1, 2)]
    options = [f"${_tex(str(candidate))}$" for candidate in shifted]
    offset = sha256(str(poly.as_expr()).encode()).digest()[0] % 4
    return options[-offset:] + options[:-offset] if offset else options


def surface(spec, kind):
    var = spec.get("variable", "x")
    if kind in {"median", "weighted_average"}:
        numbers = "、".join(f"{M}{_tex(value)}$" for value in spec["values"])
        if kind == "median":
            return f"一组数据为 {numbers}，这组数据的中位数是多少？"
        weights = "、".join(f"{M}{_tex(value)}$" for value in spec["weights"])
        return f"一组数据为 {numbers}，对应的权重依次为 {weights}，求加权平均数。"
    if kind == "polygon_sum":
        return f"求一个 {M}{spec['sides']}$ 边形的内角和（单位为度）。"
    if kind == "parallel_angle":
        relation = {"corresponding": "同位角", "alternate": "内错角", "consecutive": "同旁内角"}[spec["relation"]]
        return f"两条平行直线被第三条直线所截，一对{relation}中的一个角是 ${spec['angle']}^\\circ$，另一个角是多少？"
    if kind == "inscribed_angle":
        return (f"在圆 $O$ 中，圆心角 $\\angle AOB={spec['angle']}^\\circ$，点 $C$ 在优弧 $AB$ 上。"
                "求圆周角 $\\angle ACB$ 的度数。")
    if kind == "similar_scale":
        first, second, third = (_tex(value) for value in spec["values"])
        return (f"$\\triangle ABC \\sim \\triangle DEF$，$AB={first}$，$DE={second}$，$AC={third}$。"
                "求 $DF$ 的长。")
    if kind == "quadratic_interval":
        base = spec["base"]
        add = f"{base:+d}" if base else ""
        return f"已知二次函数 $y=(x-m)^2{add}$，其中 $m$ 为实数。"
    expression = _tex(spec["expression"])
    if kind == "arithmetic":
        return f"计算 {M}{expression}$ 的值。"
    if kind == "algebra":
        return f"下列各式中，{M}{expression}$ 的因式分解正确的是（　　）。"
    if kind == "function":
        return f"已知函数 $y={expression}$，当 {M}{var}={_tex(spec['at'])}$ 时，求 $y$ 的值。"
    if kind == "vertex":
        return f"已知二次函数 $y={expression}$，求其图象的顶点坐标。"
    if kind == "equation":
        return f"已知方程 {M}{expression}={_tex(spec['right'])}$。"
    operator = {"<": "<", "<=": r"\leq ", ">": ">", ">=": r"\geq "}[spec["operator"]]
    return f"求不等式 {M}{expression}{operator}{_tex(spec['right'])}$ 的解集。"


def compile_calculation(row, slot):
    kind = slot["check_kind"]
    spec = row.get("verification")
    if not isinstance(spec, dict) or spec.get("kind") != kind:
        raise ValueError(f"第 {slot['no']} 题缺少 {kind} 的原始验算条件。")
    spec = {key: value for key, value in spec.items() if key != "expected"}
    if kind == "equation" and isinstance(spec.get("expression"), str):
        sides = normalize_math(spec["expression"]).split("=")
        if len(sides) == 2 and (spec.get("right") is None or normalize_math(spec["right"]) == sides[1]):
            spec.update(expression=sides[0], right=sides[1])
    if "variable" not in spec and isinstance(spec.get("expression"), str):
        identifiers = set(re.findall(r"[A-Za-z]", re.sub(r"sqrt|abs", "", normalize_math(spec["expression"]))))
        if len(identifiers) == 1:
            spec["variable"] = identifiers.pop()
    options, answers = row["options"], row["answers"]
    rebuilt = False
    if kind == "algebra":
        options = [f"${value.rsplit('=', 1)[-1].strip().strip('$').strip()}$" if "=" in value else value
                   for value in options]
    if slot["kind"] == "choice":
        candidates = [verify_key(spec, [option]) for option in options]
        matches = [index for index, check in enumerate(candidates) if check["status"] == "checked"]
        if kind == "algebra" and (reason := choice_formula_error(surface(spec, kind), options)):
            # Preserve the model options in the draft instead of rewriting a proven duplicate.
            raise ValueError(reason)
        if kind == "algebra" and (len(matches) != 1 or any(check["status"] == "undetermined" for check in candidates)):
            try:
                options = _factorization_options(spec)
            except (KeyError, TypeError, SyntaxError) as exc:
                raise ValueError("因式分解的原式无法重建选项。") from exc
            candidates = [verify_key(spec, [option]) for option in options]
            matches = [index for index, check in enumerate(candidates) if check["status"] == "checked"]
            rebuilt = True
        if len(matches) != 1 or any(check["status"] == "undetermined" for check in candidates):
            raise ValueError(f"第 {slot['no']} 题无法证明四个选项中恰有一项正确。")
        correct = ["ABCD"[matches[0]]]
        check = candidates[matches[0]]
        result = options[matches[0]]
    else:
        check = verify_key(spec, answers)
        correct, result = answers, "、".join(answers)
        if kind == "quadratic_interval":
            try:
                values = quadratic_interval(spec)
            except (KeyError, ValueError) as exc:
                raise ValueError(f"二次函数区间题的条件无效：{exc}") from exc
            correct = [f"${name}={_tex(value)}$" for name, value in zip(("min", "max", "m_1", "m_2"), map(str, values))]
            check = verify_key(spec, correct)
        if check["status"] != "checked" and kind == "equation":
            solved = verify({**spec, "expected": []})
            roots = solved.get("actual", "")
            if roots.startswith("{") and roots.endswith("}"):
                correct = [f"${_tex(root)}$" for root in roots[1:-1].split(",")]
                result = "、".join(correct)
                check = verify_key(spec, correct)
        if check["status"] == "mismatch" and kind in {"arithmetic", "function", "median", "polygon_sum",
                                                        "weighted_average", "similar_scale"}:
            result = "$" + _tex(check["actual"]) + "$"
            correct = [result]
            check = verify_key(spec, correct)
        if check["status"] != "checked":
            raise ValueError(check["message"])
    try:
        stem = surface(spec, kind)
    except (KeyError, TypeError) as exc:
        raise ValueError("结构化题面条件缺失。") from exc
    if kind == "quadratic_interval":
        low, high, at, target = (spec[key] for key in ("low", "high", "at", "target"))
        interval = rf"${low}\leq x\leq {high}$"
        points = slot["score"] // 2
        row = {**row, "parts": [
            {"text": f"当 $m={at}$ 时，求 {interval} 上的最小值与最大值。", "points": points},
            {"text": f"若 {interval} 上的最小值为 ${target}$，求所有满足条件的 $m$。", "points": points},
        ], "steps": [
            {"text": f"比较离顶点最近和最远的区间点，得到 {correct[0]}，{correct[1]}。", "points": points},
            {"text": "顶点落在区间时最小值为全局下限，排除该分支；比较区间两端所在的其余两个分支，"
                     f"得到 {correct[2]} 或 {correct[3]}。", "points": points},
        ]}
        formula = f"最小值与最大值依次为 {correct[0]}、{correct[1]}。满足第二问的是 {correct[2]} 或 {correct[3]}。"
    elif kind == "equation":
        score = slot["score"]
        formula = f"检验后方程的实数解为 {result}。"
        row = {**row, "parts": [{"text": "解方程并检验。", "points": score}],
               "steps": [{"text": "写出可复核的等价变形，保留分母的定义域限制。", "points": score // 2},
                         {"text": formula, "points": score - score // 2}]}
    else:
        formula = f"依题设计算，结果为 {result}。"
    check = {**check, "surface_bound": True, "key_corrected": correct != answers, "options_rebuilt": rebuilt,
             "initial_key": answers if correct != answers else None}
    return {**row, "stem": stem, "options": options, "answers": correct, "formulae": [], "explanation": formula,
            "diagram": None, "verification": spec}, check


def fraction_domain_error(stem, value):
    """Check a scalar substitution against an unambiguous original fraction."""
    clean = stem.replace("$", "").strip()
    match = re.fullmatch(
        r"(?:若|当|已知)?分式\s*(\\[dt]?frac\{[^{}]+\}\{[^{}]+\})\s*的?值为\s*(?:零|0)\s*[，,时]*\s*(?:则)?\s*([a-z])\s*的?值为[（()）_\s。？?]*", clean)
    if not match:
        return ""
    number = normalize_math(value)
    name = match[2]
    if number.startswith(name+"="):
        number = number[2:]
    if not re.fullmatch(r"[+-]?\d{1,8}", number):
        return ""
    import sympy as sp
    x = sp.Symbol(name)
    try:
        expr, denominators = expression(match[1], x)
        if any(d.subs(x, int(number)).doit().is_zero is True for d in denominators):
            return "代入所选答案后分母为零，原分式无意义。"
        if expr.subs(x, int(number)).doit().is_zero is False:
            return "代入所选答案后原分式的值不为零。"
    except (ValueError, SyntaxError, TypeError, ArithmeticError):
        pass
    return ""


def _choice_formula(value):
    value = value.replace(r"\(", "").replace(r"\)", "").replace(r"\[", "").replace(r"\]", "")
    value = re.sub(r"\\(?:mathrm|text)\{([^{}]+)\}", r"\1", value)
    value = normalize_math(value).replace("$", "").replace(r"\neqq", "≠").replace(r"\neq", "≠")
    value = re.sub(r"[,;]?\((?:其中)?[a-zA-Z]≠[-+]?\d+(?:\.\d+)?\)$", "", value)
    value = re.sub(r"^\\boxed\((.*)\)$", r"\1", value)
    return value.strip()


def _compare_options(stem, options):
    from itertools import combinations
    import sympy as sp
    formulas = [_choice_formula(v) for v in options]
    units = [""] * 4
    for i, value in enumerate(formulas):
        match = _UNIT_SUFFIX.search(value)
        if match and re.fullmatch(r"[-+]?(?:\d+(?:\.\d+)?|\(\d+\)/\(\d+\))", value[:match.start()]):
            units[i] = match[0]
            formulas[i] = value[:match.start()]
    original = ""
    if re.search("化简|等价|因式分解|分解因式", stem):
        sources = re.findall(r"\$([^$]+)\$", stem)
        if not sources:
            sources = re.findall(r"[a-zA-Z0-9()²³^+\-*/ ]{3,}", stem)
        if len(sources) == 1:
            original = _choice_formula(sources[0])
    parsed = []
    for value in [*formulas, original]:
        # Bound symbolic expansion and skip unsupported expressions independently.
        names = set(re.findall("[a-zA-Z]", value.replace("sqrt", "")))
        if len(names) > 2 or len(value) > 100 or value.replace("**", "^").count("^") > 3:
            parsed.append(None)
            continue
        try:
            symbols = {name: sp.Symbol(name) for name in names}
            if len(names) == 2 and "sqrt" not in value:
                value = re.sub(r"(?<=[a-z])(?=[a-z(])", "*", value)
            expr, den = expression(value, sp.Symbol(next(iter(names), "x")), symbols=symbols)
            powers = expr.atoms(sp.Pow)
            if any(power.base.has(sp.Pow) and power.exp.is_Integer and abs(power.exp) > 1
                   for power in powers) or any(sp.cancel(d) == 0 for d in den):
                expr = None
            parsed.append(expr)
        except (ValueError, SyntaxError, TypeError, ArithmeticError):
            parsed.append(None)
    for i, j in combinations(range(4), 2):
        a, b = parsed[i], parsed[j]
        if units[i] == units[j] and a is not None and b is not None and sp.cancel(a - b) == 0:
            return f"选项 {'ABCD'[i]}、{'ABCD'[j]} 代数等价。"
    if parsed[-1] is not None:
        for i, item in enumerate(parsed[:-1]):
            if not units[i] and item == parsed[-1]:
                return f"选项 {'ABCD'[i]} 照抄题干原式。"


def choice_formula_error(stem, options, timeout=0.5):
    """Unknown forms, timeouts and symbolic failures never block printing."""
    from threading import Thread
    if len(options) != 4:
        return None
    try:
        import sympy  # Cold import is outside the per-question simplification budget.
    except ImportError:
        return None
    result = []

    def compare():
        try:
            result.append(_compare_options(stem, options))
        except Exception:
            return

    worker = Thread(target=compare, daemon=True)
    worker.start()
    worker.join(timeout)
    return result[0] if result else None


def incorrect_equality(text):
    """Only standalone, bounded decimal arithmetic. No partial matches or evaluation of code."""
    import ast
    import operator
    from fractions import Fraction
    text = text.strip().strip("$").replace("×", "*").replace("÷", "/").replace("−", "-")
    if len(text) > 96 or text.count("=") != 1 or not re.fullmatch(r"[0-9()+*/. =-]+", text):
        return False
    operations = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}

    def number(node):
        if isinstance(node, ast.Constant):
            return Fraction(ast.get_source_segment(expr, node))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            return number(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        if isinstance(node, ast.BinOp) and type(node.op) in operations:
            return operations[type(node.op)](number(node.left), number(node.right))
        raise ValueError

    try:
        values = []
        for side in text.split("="):
            expr = side.strip()
            values.append(number(ast.parse(expr, mode="eval").body))
        return values[0] != values[1]
    except (ValueError, SyntaxError, ZeroDivisionError):
        return False
