"""Deterministic checks on a bounded, structured subset of school mathematics."""
import ast
import math
import re
import unicodedata


def normalize_math(value):
    if type(value) in (int, float):
        return str(value)
    if not isinstance(value, str):
        return value
    value = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda m: "^" + unicodedata.normalize("NFKC", m[0]), value)
    value = unicodedata.normalize("NFKC", value.strip()).strip("$").strip()
    value = re.sub(r"\^(?:\{\\circ\}|\\circ)", "°", value)
    for old, new in ((r"\left", ""), (r"\right", ""), (r"\cdot", "*"), (r"\times", "*"),
                     (r"\div", "/"), ("−", "-"), ("×", "*"), ("÷", "/"),
                     (r"\leq", "<="), (r"\geq", ">="), (r"\le", "<="), (r"\ge", ">="),
                     ("≤", "<="), ("≥", ">="), (r"\,", "")):
        value = value.replace(old, new)
    while True:
        updated = re.sub(r"\\(?:frac|dfrac|tfrac)\{([^{}]+)\}\{([^{}]+)\}", r"(\1)/(\2)", value)
        updated = re.sub(r"\\sqrt\{([^{}]+)\}", r"sqrt(\1)", updated)
        if updated == value:
            break
        value = updated
    value = re.sub(r"\\(?:frac|dfrac|tfrac)([A-Za-z0-9])([A-Za-z0-9])", r"(\1)/(\2)", value)
    value = re.sub(r"\|([^|]+)\|", r"abs(\1)", value)
    return re.sub(r"\s+", "", value.replace("{", "(").replace("}", ")"))


def expression(source, variable, *, symbols=None):
    import sympy as sp

    source = normalize_math(source)
    if not isinstance(source, str) or not 1 <= len(source) <= 160:
        raise ValueError("表达式长度须在 1–160 字符之间。")
    source = source.replace("^", "**")
    source = re.sub(r"(?<=\d)(?=[a-zA-Z(])|(?<=\))(?=[a-zA-Z0-9(])", "*", source)
    source = re.sub(r"(?<![A-Za-z])" + re.escape(str(variable)) + r"(?=\()", str(variable) + "*", source)
    tree = ast.parse(source, mode="eval")
    if len(list(ast.walk(tree))) > 55:
        raise ValueError("表达式超出本机验算范围。")
    denominators = []

    def read(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            if math.isfinite(node.value) and abs(node.value) <= 10**9:
                return sp.Rational(str(node.value))
        if isinstance(node, ast.Name):
            if node.id == str(variable):
                return variable
            if symbols and node.id in symbols:
                return symbols[node.id]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = read(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp):
            left, right = read(node.left), read(node.right)
            match node.op:
                case ast.Add():
                    return sp.Add(left, right, evaluate=False)
                case ast.Sub():
                    return sp.Add(left, -right, evaluate=False)
                case ast.Mult():
                    return sp.Mul(left, right, evaluate=False)
                case ast.Div():
                    denominators.append(right)
                    return sp.Mul(left, sp.Pow(right, -1, evaluate=False), evaluate=False)
                case ast.Pow() if right.is_Integer and abs(right) <= 8:
                    if right < 0:
                        denominators.append(left)
                    return sp.Pow(left, right, evaluate=False)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and len(node.args) == 1 and not node.keywords:
            if node.func.id == "sqrt":
                return sp.Pow(read(node.args[0]), sp.S.Half, evaluate=False)
            if node.func.id == "abs":
                return sp.Abs(read(node.args[0]), evaluate=False)
        raise ValueError("仅支持数、指定变量、四则、整数幂、sqrt 和 abs。")

    return read(tree.body), denominators


def _numeric(value, variable):
    actual, _ = expression(value, variable)
    if actual.free_symbols or actual.is_real is not True or actual.is_finite is not True:
        raise ValueError("验算需要有限实数。")
    return actual


def _atoms(formula):
    if not isinstance(formula, str) or not 1 <= len(formula) <= 50:
        raise ValueError("化学式长度无效。")
    tokens = re.findall(r"[A-Z][a-z]?|[1-9]\d{0,2}|[()]", formula)
    if "".join(tokens) != formula:
        raise ValueError("配平支持中性分子式与括号。")
    groups = [{}]
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "(":
            groups.append({})
            continue
        if token == ")":
            if len(groups) == 1 or not groups[-1]:
                raise ValueError("化学式括号不匹配。")
            addition = groups.pop()
        elif token[0].isupper():
            addition = {token: 1}
        else:
            raise ValueError("化学式下标位置无效。")
        count = int(tokens[index]) if index < len(tokens) and tokens[index].isdigit() else 1
        index += index < len(tokens) and tokens[index].isdigit()
        for atom, amount in addition.items():
            groups[-1][atom] = groups[-1].get(atom, 0) + amount * count
    if len(groups) != 1 or not groups[0]:
        raise ValueError("化学式括号不匹配。")
    return groups[0]


def _balance(spec):
    import sympy as sp

    left, right, coefficients = (spec[key] for key in ("reactants", "products", "expected"))
    if not all(isinstance(side, list) and 1 <= len(side) <= 6 for side in (left, right)):
        raise ValueError("配平两侧各需 1–6 个化学式。")
    if not isinstance(coefficients, list) or len(coefficients) != len(left) + len(right):
        raise ValueError("配平系数须与化学式数目一致。")
    if any(type(value) is not int or not 1 <= value <= 999 for value in coefficients):
        raise ValueError("配平系数须为 1–999 的整数。")
    columns = [_atoms(formula) for formula in left + right]
    elements = sorted(set().union(*columns))
    system = sp.Matrix([[column.get(element, 0) * (1 if i < len(left) else -1)
                         for i, column in enumerate(columns)] for element in elements])
    return not any(system * sp.Matrix(coefficients)) and math.gcd(*coefficients) == 1


def _actual(spec, kind, x):
    import sympy as sp

    if kind in {"parallel_angle", "inscribed_angle"}:
        angle = spec["angle"]
        if type(angle) is not int or not 0 < angle < 180:
            raise ValueError("已知角须是 1–179 度的整数。")
        if kind == "inscribed_angle":
            return sp.Rational(angle, 2)
        return sp.Integer({"corresponding": angle, "alternate": angle, "consecutive": 180 - angle}[spec["relation"]])
    if kind == "polygon_sum":
        sides = spec["sides"]
        if type(sides) is not int or not 3 <= sides <= 50:
            raise ValueError("多边形须为 3–50 边。")
        return sp.Integer(sides - 2) * 180
    values = spec["values"]
    if not isinstance(values, list) or not 2 <= len(values) <= 20:
        raise ValueError("数据必须为 2–20 个数。")
    numbers = sorted(_numeric(value, x) for value in values) if kind == "median" else [_numeric(value, x) for value in values]
    if kind == "similar_scale":
        first, second, third = numbers
        if min(numbers) <= 0:
            raise ValueError("相似比例的三条已知边长须大于零。")
        return third * second / first
    if kind == "median":
        return (numbers[(len(numbers) - 1) // 2] + numbers[len(numbers) // 2]) / 2
    weights = spec["weights"]
    if not isinstance(weights, list) or len(weights) != len(values):
        raise ValueError("权重数与数据不符。")
    weights = [_numeric(value, x) for value in weights]
    if min(weights) <= 0:
        raise ValueError("权重必须为正。")
    return sum(value * weight for value, weight in zip(numbers, weights, strict=True)) / sum(weights)


def quadratic_interval(spec):
    """Return min/max at the given parameter and all parameters attaining the target minimum."""
    import sympy as sp

    base, low, high, at, target = (spec[key] for key in ("base", "low", "high", "at", "target"))
    if not all(type(value) is int and abs(value) <= 30 for value in (base, low, high, at, target)):
        raise ValueError("区间、参数及目标值须为 ±30 内的整数。")
    if low >= high or target <= base:
        raise ValueError("区间须非空，且目标最小值须大于全局下限，才能考查两个边界分支。")
    base, low, high, at, target = map(sp.Integer, (base, low, high, at, target))
    clamp = max(low, min(at, high))
    minimum = (at - clamp)**2 + base
    maximum = max((at - low)**2, (at - high)**2) + base
    offset = sp.sqrt(target - base)
    return minimum, maximum, low - offset, high + offset


def verify(spec):
    """Return checked, mismatch or undetermined with a readable local result."""
    try:
        import sympy as sp
        from sympy.calculus.util import continuous_domain

        if not isinstance(spec, dict):
            raise ValueError("未提供结构化验算条件。")
        kind = spec["kind"]
        if kind == "chemical_balance":
            checked = _balance(spec)
            return {"status": "checked" if checked else "mismatch", "tokens": 0,
                    "message": "本机验算通过：各元素原子守恒，且系数为最简整数比。" if checked else
                    "本机验算不通过：各元素原子未守恒，或系数未约至最简整数比。"}
        name = spec.get("variable", "x")
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z]", name):
            raise ValueError("仅支持一个实数变量。")
        x = sp.Symbol(name, real=True)
        left, left_den = expression(spec["expression"], x) if kind in {
            "algebra", "arithmetic", "function", "equation", "inequality", "vertex"
        } else (None, ())
        if kind in {"median", "weighted_average", "polygon_sum", "arithmetic",
                    "parallel_angle", "inscribed_angle", "similar_scale"}:
            actual = _numeric(spec["expression"], x) if kind == "arithmetic" else _actual(spec, kind, x)
            expected = _numeric(spec["expected"], x)
            same = sp.simplify(actual - expected).equals(0)
        elif kind == "quadratic_interval":
            actual = sp.Tuple(*quadratic_interval(spec))
            expected = sp.Tuple(*(_numeric(value, x) for value in spec["expected"]))
            same = len(actual) == len(expected) and all(sp.simplify(a - b).equals(0) for a, b in zip(actual, expected))
        elif kind == "vertex":
            polynomial = sp.Poly(sp.simplify(left), x)
            if polynomial.degree() != 2:
                raise ValueError("顶点验算需要二次函数。")
            a, b, _ = polynomial.all_coeffs()
            h = -b / (2 * a)
            actual = sp.Tuple(h, sp.simplify(left.subs(x, h)))
            expected = sp.Tuple(*(_numeric(value, x) for value in spec["expected"]))
            same = len(actual) == len(expected) and all(sp.simplify(a - b).equals(0) for a, b in zip(actual, expected))
        elif kind in {"algebra", "function"}:
            expected, expected_den = expression(spec["expected"], x)
            if kind == "function":
                at, _ = expression(spec["at"], x)
                if at.free_symbols or not at.is_real or not at.is_finite:
                    raise ValueError("函数求值位置必须是有限实数。")
                domain = continuous_domain(left, x, sp.S.Reals)
                if any(sp.simplify(d.subs(x, at)) == 0 for d in left_den) or domain.contains(at) != sp.S.true:
                    return {"status": "mismatch", "message": "本机验算不通过：给定自变量处函数无定义。", "tokens": 0}
                actual = sp.simplify(left.subs(x, at))
                if expected.free_symbols:
                    raise ValueError("函数求值答案必须是常数。")
                same = sp.simplify(actual - expected).equals(0)
            else:
                actual = sp.simplify(left)
                lhs = continuous_domain(left, x, sp.S.Reals)
                rhs = continuous_domain(expected, x, sp.S.Reals)
                for denom in left_den:
                    lhs -= sp.solveset(denom, x, domain=sp.S.Reals)
                for denom in expected_den:
                    rhs -= sp.solveset(denom, x, domain=sp.S.Reals)
                same = lhs == rhs and sp.simplify(actual - expected).equals(0)
                if lhs != rhs:
                    actual, expected = f"{actual}，定义域 {lhs}", f"{expected}，定义域 {rhs}"
        elif kind in {"equation", "inequality"}:
            right, right_den = expression(spec["right"], x)
            domain = continuous_domain(left, x, sp.S.Reals).intersect(continuous_domain(right, x, sp.S.Reals))
            for denom in (*left_den, *right_den):
                domain -= sp.solveset(denom, x, domain=sp.S.Reals)

            def number(value):
                numeric, _ = expression(value, x)
                if numeric.free_symbols or numeric.is_real is not True or numeric.is_finite is not True:
                    raise ValueError("答案端点须为有限实数。")
                return numeric

            values = spec["expected"]
            if not isinstance(values, list) or len(values) > 12:
                raise ValueError("需提供有限解列表或区间列表。")
            if kind == "equation":
                actual = sp.solveset(left - right, x, domain=domain)
                if actual != sp.S.EmptySet and not isinstance(actual, sp.FiniteSet):
                    raise ValueError("仅验算有限个实数解。")
                expected = sp.FiniteSet(*(number(value) for value in values))
            else:
                operators = {"<": sp.Lt, "<=": sp.Le, ">": sp.Gt, ">=": sp.Ge}
                relation = operators[spec["operator"]](left, right)
                actual = relation.as_set().intersect(domain)
                intervals = []
                for value in values:
                    low, high, left_open, right_open = value
                    if type(left_open) is not bool or type(right_open) is not bool:
                        raise ValueError("区间端点的开闭须用 true 或 false。")
                    intervals.append(sp.Interval(-sp.oo if low is None else number(low),
                                                 sp.oo if high is None else number(high), left_open, right_open))
                expected = sp.Union(*intervals)
            if actual.has(sp.ConditionSet):
                raise ValueError("本机无法求出完整解集。")
            same = actual.symmetric_difference(expected).is_empty
        else:
            raise ValueError("当前只验算代数等价、单变量实数方程、不等式和函数求值。")
        if same is None:
            raise ValueError("本机无法确定两者是否等价。")
        if not same:
            return {"status": "mismatch", "message": f"本机验算不通过：计算得到 {actual}，题键给出 {expected}。", "tokens": 0,
                    "actual": str(actual)}
        return {"status": "checked", "message": f"本机验算通过：{actual}。", "tokens": 0, "actual": str(actual)}
    except (ImportError, ValueError, KeyError, TypeError, SyntaxError, OverflowError, NotImplementedError, ZeroDivisionError) as exc:
        return {"status": "undetermined", "message": f"本机无法判定：{exc}", "tokens": 0}


def check_equation_solvability(left_expr, right_expr, var_name="x", expected_values=None):
    """Verify an equation has finite real solutions and matches expected_values."""
    import sympy as sp
    try:
        x = sp.Symbol(var_name, real=True)
        left, _ = expression(str(left_expr), x)
        right, _ = expression(str(right_expr), x)
        if not (left - right).is_polynomial(x) or sp.degree(left - right, x) > 4:
            return True, "undetermined"
        actual = sp.solveset(left - right, x, domain=sp.S.Reals)
        if actual == sp.S.EmptySet:
            return False, "方程在实数范围内无解"
        if not isinstance(actual, sp.FiniteSet):
            return False, "方程解集非有限实数解"
        if expected_values is not None:
            exp_set = sp.FiniteSet(*(expression(str(v), x)[0].doit() for v in expected_values))
            if actual != exp_set:
                return False, f"方程解集 {actual} 与给定答案 {exp_set} 不一致"
        return True, "ok"
    except Exception:
        return True, "undetermined"


def equation_answer_error(stem, values):
    """Only compare explicit solve-for prompts with complete, parseable answers."""
    if stem.count("=") != 1 or not re.search(r"解(?:一元[一二]次)?方程|方程.*的解|求\s*[a-z]\s*的值", stem):
        return
    text = normalize_math(stem)
    if re.search(r"[<>]|[a-z]\([a-z]\)=", text):
        return
    match = re.search(r"([a-zA-Z0-9.+*/^()-]+)=([a-zA-Z0-9.+*/^()-]+)", text)
    if not match or len(names := set(re.findall("[a-zA-Z]", match[0]))) != 1:
        return
    var = names.pop()
    expected = []
    for value in values:
        for part in re.split(r"或|[,，、;；]", normalize_math(value).strip("。")):
            part = re.sub(rf"^{var}(?:_?[12])?=", "", part)
            if part == "无解" or not re.fullmatch(r"[0-9.+*/^()±-]+", part):
                return
            expected.extend([part.replace("±", sign) for sign in ("+", "-")] if "±" in part else [part])
    if expected:
        ok, reason = check_equation_solvability(*match.groups(), var, expected)
        if not ok:
            return reason
