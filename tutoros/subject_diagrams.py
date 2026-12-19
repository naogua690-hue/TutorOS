"""Render declarative classroom diagrams as black-and-white, 300 dpi PNG."""
from io import BytesIO
from pathlib import Path
import math
import re

from PIL import Image, ImageDraw, ImageFont


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 10**6:
        raise ValueError("坐标须在 ±1000000 内。")
    return float(value)


def _range(values):
    low, high = map(_number, values)
    if high <= low:
        raise ValueError("绘图范围的下限必须小于上限。")
    return low, high


_VERTEX_NAME_RE = re.compile(r"^[A-Z][0-9']?$")


def _parse_vertex_tokens(text, known_points=None):
    """Split a compact point sequence like 'ABC' or 'A1BC' into vertex names."""
    if isinstance(text, (list, tuple)):
        return [str(item).strip() for item in text]
    raw = str(text).strip()
    if not raw:
        return []
    if known_points and raw in known_points:
        return [raw]
    tokens = re.findall(r"[A-Z][0-9']?", raw)
    if "".join(tokens) != raw:
        raise ValueError(f"顶点序列格式有误：{raw}")
    return tokens


def _v_unit(dx, dy):
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        raise ValueError("线段端点不能重合。")
    return dx / length, dy / length


def _construct_geometry(spec):
    """Deterministically build world-coordinate points, edges, and circle info."""
    kind = spec["kind"]
    construct = spec.get("construct") if isinstance(spec.get("construct"), dict) else None
    circle_info = None
    world_points = {}
    edges = []
    automatic = []

    if kind == "circle":
        cx, cy = map(_number, spec.get("center", [0, 0]))
        radius = _number(spec["radius"])
        if radius <= 0:
            raise ValueError("圆的半径须为正。")
        center_name = str(spec.get("label", "O")).strip() or "O"
        world_points[center_name] = (cx, cy)
        circle_info = {"center_name": center_name, "center": (cx, cy), "radius": radius}

        # Deterministic diameters passing strictly through center O
        diameters = []
        if spec.get("diameter"):
            diameters.append(spec["diameter"])
        for item in spec.get("diameters", []):
            diameters.append(item)
        for idx, d_item in enumerate(diameters):
            if isinstance(d_item, dict):
                d_edge = str(d_item.get("edge") or d_item.get("name") or "").strip()
                d_angle = _number(d_item.get("angle", idx * 45))
            else:
                d_edge = str(d_item).strip()
                d_angle = float(idx * 45)
            d_verts = _parse_vertex_tokens(d_edge)
            if len(d_verts) != 2 or d_verts[0] == d_verts[1]:
                raise ValueError("直径须由两个不同顶点组成。")
            rad = math.radians(d_angle)
            p1 = (cx + radius * math.cos(rad), cy + radius * math.sin(rad))
            p2 = (cx - radius * math.cos(rad), cy - radius * math.sin(rad))
            for v_name, pt in ((d_verts[0], p1), (d_verts[1], p2)):
                if v_name in world_points:
                    raise ValueError("圆上顶点名称不能重复。")
                world_points[v_name] = pt
            edges.append((d_verts[0], d_verts[1]))

        default_vertices = [] if diameters else [{"name": "A", "angle": 0}]
        circumference = spec.get("vertices", default_vertices)
        first_circ_name = None
        for vertex in circumference:
            angle = math.radians(_number(vertex["angle"]))
            name = str(vertex["name"]).strip()
            if name in world_points:
                raise ValueError("圆上顶点名称不能重复。")
            world_points[name] = (cx + radius * math.cos(angle), cy + radius * math.sin(angle))
            if first_circ_name is None:
                first_circ_name = name

        raw_segments = spec.get("segments")
        if raw_segments is None:
            if not edges and first_circ_name:
                edges.append((center_name, first_circ_name))
        else:
            for seg in raw_segments:
                edges.append(seg)
    else:
        count = 3 if kind == "triangle" else 4
        if "points" in spec and spec["points"] is not None:
            coords = [tuple(map(_number, point)) for point in spec["points"]]
            names = [str(n).strip() for n in spec.get("labels", list("ABCD"[:count]))]
        elif construct is not None:
            coords, names = _build_polygon_from_construct(kind, construct, spec.get("labels"))
        else:
            raise ValueError("多边形需提供 points 或 construct 规格。")

        if len(coords) != count or len(set(coords)) != count:
            raise ValueError("请按绕图形一周的顺序填写互异顶点。")
        if len(names) != count or len(set(names)) != count:
            raise ValueError("顶点名称须与坐标一一对应。")
        for name, pt in zip(names, coords, strict=True):
            world_points[name] = pt
        edges = [(names[i - 1], names[i]) for i in range(count)]
        automatic = [(names[i - 1], name, names[(i + 1) % count]) for i, name in enumerate(names)]

    # Legacy auxiliary_points (now unified into world_points before bounding box transform)
    for name, point in spec.get("auxiliary_points", {}).items():
        v_name = str(name).strip()
        if v_name in world_points:
            raise ValueError("辅助点名称须唯一。")
        world_points[v_name] = tuple(map(_number, point))

    # Deterministic derived_points solved sequentially in world coordinates
    for item in spec.get("derived_points", []):
        if not isinstance(item, dict):
            raise ValueError("derived_points 项必须为对象。")
        v_name = str(item.get("name", "")).strip()
        if not v_name or v_name in world_points:
            raise ValueError(f"派生点名称缺失或重复：{v_name}")
        world_points[v_name] = _solve_derived_point(item, world_points, circle_info)

    if len(world_points) > 14 or not all(
        isinstance(name, str) and _VERTEX_NAME_RE.fullmatch(name) for name in world_points
    ):
        raise ValueError("几何顶点请用大写字母（可带单数字或撇号），最多 14 个。")

    return world_points, edges, automatic, circle_info


def _build_polygon_from_construct(kind, construct, labels_override=None):
    """Deterministically compute polygon vertices from geometric parameters."""
    ctype = str(construct.get("type") or construct.get("shape") or "").strip().lower()
    if kind == "triangle":
        names = list(labels_override or construct.get("labels") or ["A", "B", "C"])
        if ctype == "right_triangle":
            right_v = str(construct.get("right_vertex", names[2] if len(names) == 3 else "C")).strip()
            if "legs" in construct:
                a, b = map(_number, construct["legs"])
            elif "hypotenuse" in construct and "leg" in construct:
                c = _number(construct["hypotenuse"])
                a = _number(construct["leg"])
                if c <= a or a <= 0:
                    raise ValueError("直角三角形斜边必须大于直角边。")
                b = math.sqrt(c * c - a * a)
            else:
                raise ValueError("right_triangle 需提供 legs 或 hypotenuse+leg。")
            if a <= 0 or b <= 0:
                raise ValueError("直角三角形边长须为正。")
            if right_v not in names or len(names) != 3:
                raise ValueError("right_vertex 必须在三角形三个顶点中。")
            others = [n for n in names if n != right_v]
            mapping = {right_v: (0.0, 0.0), others[0]: (a, 0.0), others[1]: (0.0, b)}
            return [mapping[n] for n in names], names
        if ctype == "isosceles_triangle":
            base = _number(construct["base"])
            if base <= 0:
                raise ValueError("等腰三角形底边须为正。")
            if "height" in construct:
                h = _number(construct["height"])
            elif "leg" in construct:
                leg = _number(construct["leg"])
                if leg <= base / 2:
                    raise ValueError("等腰三角形腰长须大于底边一半。")
                h = math.sqrt(leg * leg - (base / 2) ** 2)
            elif "vertex_angle" in construct:
                ang = _number(construct["vertex_angle"])
                if not 0 < ang < 180:
                    raise ValueError("顶角须在 (0, 180) 内。")
                h = (base / 2) / math.tan(math.radians(ang / 2))
            else:
                h = base * 0.9
            if h <= 0:
                raise ValueError("等腰三角形高须为正。")
            return [(0.0, h), (-base / 2, 0.0), (base / 2, 0.0)], names
        if ctype == "equilateral_triangle":
            side = _number(construct.get("side", 6))
            if side <= 0:
                raise ValueError("等边三角形边长须为正。")
            return [(0.0, side * math.sqrt(3) / 2), (-side / 2, 0.0), (side / 2, 0.0)], names
        if ctype == "sss_triangle":
            ab, bc, ca = map(_number, construct["sides"])
            if min(ab, bc, ca) <= 0 or ab + bc <= ca or ab + ca <= bc or bc + ca <= ab:
                raise ValueError("三边长不满足三角形不等式。")
            # Place B at (0,0), C at (bc, 0), A above BC
            bx, by = 0.0, 0.0
            cx, cy = bc, 0.0
            ax = (ab * ab + bc * bc - ca * ca) / (2 * bc)
            ay_sq = max(0.0, ab * ab - ax * ax)
            return [(ax, math.sqrt(ay_sq)), (bx, by), (cx, cy)], names
        if ctype == "sas_triangle":
            s1, s2 = map(_number, construct["sides"])
            ang = _number(construct["angle"])
            if s1 <= 0 or s2 <= 0 or not 0 < ang < 180:
                raise ValueError("SAS 三角形边长须为正且夹角在 (0, 180) 内。")
            rad = math.radians(ang)
            return [(0.0, 0.0), (s1, 0.0), (s2 * math.cos(rad), s2 * math.sin(rad))], names
        raise ValueError(f"不支持的三角形构造类型：{ctype}")

    # quadrilateral
    names = list(labels_override or construct.get("labels") or ["A", "B", "C", "D"])
    if ctype == "rectangle":
        w, h = _number(construct.get("width", 8)), _number(construct.get("height", 5))
        if w <= 0 or h <= 0:
            raise ValueError("矩形宽高须为正。")
        return [(0.0, h), (0.0, 0.0), (w, 0.0), (w, h)], names
    if ctype == "square":
        s = _number(construct.get("side", 6))
        if s <= 0:
            raise ValueError("正方形边长须为正。")
        return [(0.0, s), (0.0, 0.0), (s, 0.0), (s, s)], names
    if ctype == "parallelogram":
        base = _number(construct.get("base", 8))
        side = _number(construct.get("side", 5))
        ang = _number(construct.get("angle", 65))
        if base <= 0 or side <= 0 or not 0 < ang < 180:
            raise ValueError("平行四边形参数非法。")
        dx, dy = side * math.cos(math.radians(ang)), side * math.sin(math.radians(ang))
        return [(dx, dy), (0.0, 0.0), (base, 0.0), (base + dx, dy)], names
    if ctype == "rhombus":
        if "diagonals" in construct:
            d1, d2 = map(_number, construct["diagonals"])
            if d1 <= 0 or d2 <= 0:
                raise ValueError("菱形对角线须为正。")
            return [(0.0, d2 / 2), (-d1 / 2, 0.0), (0.0, -d2 / 2), (d1 / 2, 0.0)], names
        side = _number(construct.get("side", 6))
        ang = _number(construct.get("angle", 60))
        if side <= 0 or not 0 < ang < 180:
            raise ValueError("菱形参数非法。")
        dx, dy = side * math.cos(math.radians(ang)), side * math.sin(math.radians(ang))
        return [(dx, dy), (0.0, 0.0), (side, 0.0), (side + dx, dy)], names
    if ctype == "trapezoid":
        bottom = _number(construct.get("bottom", construct.get("base", 8)))
        top = _number(construct.get("top", 4))
        h = _number(construct.get("height", 4))
        if bottom <= 0 or top <= 0 or h <= 0:
            raise ValueError("梯形参数须为正。")
        if construct.get("right"):
            offset = 0.0
        elif "offset" in construct:
            offset = _number(construct["offset"])
        else:
            offset = (bottom - top) / 2.0
        return [(offset, h), (0.0, 0.0), (bottom, 0.0), (offset + top, h)], names
    raise ValueError(f"不支持的四边形构造类型：{ctype}")


def _solve_derived_point(item, world_points, circle_info=None):
    """Compute a single derived point in world coordinates from existing points."""
    dkind = str(item.get("kind", "")).strip().lower()

    def get_edge(key):
        tokens = _parse_vertex_tokens(item[key], world_points)
        if len(tokens) != 2:
            raise ValueError(f"派生点参数 {key} 须为两个顶点。")
        return world_points[tokens[0]], world_points[tokens[1]]

    if dkind == "midpoint":
        a, b = get_edge("of" if "of" in item else "between")
        return ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)

    if dkind == "ratio":
        a, b = get_edge("of" if "of" in item else "between")
        if "ratios" in item:
            r1, r2 = map(_number, item["ratios"])
            if r1 + r2 == 0:
                raise ValueError("比例分母不能为零。")
            t = r1 / (r1 + r2)
        else:
            t = _number(item["ratio"])
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

    if dkind == "foot":
        p = world_points[str(item["from"]).strip()]
        a, b = get_edge("to")
        vx, vy = b[0] - a[0], b[1] - a[1]
        denom = vx * vx + vy * vy
        if denom <= 1e-12:
            raise ValueError("垂足目标线段端点重合。")
        t = ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / denom
        return (a[0] + t * vx, a[1] + t * vy)

    if dkind == "parallel":
        p = world_points[str(item["from"]).strip()]
        a, b = get_edge("along")
        dx, dy = b[0] - a[0], b[1] - a[1]
        if "length" in item:
            ux, uy = _v_unit(dx, dy)
            length = _number(item["length"])
            return (p[0] + ux * length, p[1] + uy * length)
        scale = _number(item.get("scale", 1.0))
        return (p[0] + dx * scale, p[1] + dy * scale)

    if dkind == "perpendicular":
        p = world_points[str(item["from"]).strip()]
        a, b = get_edge("to")
        ux, uy = _v_unit(b[0] - a[0], b[1] - a[1])
        side = _number(item.get("side", 1.0))
        length = _number(item["length"])
        nx, ny = (-uy, ux) if side >= 0 else (uy, -ux)
        return (p[0] + nx * length, p[1] + ny * length)

    if dkind == "intersection":
        lines = item["lines"]
        if not isinstance(lines, (list, tuple)) or len(lines) != 2:
            raise ValueError("intersection 须提供两条直线。")
        t1 = _parse_vertex_tokens(lines[0], world_points)
        t2 = _parse_vertex_tokens(lines[1], world_points)
        a, b = world_points[t1[0]], world_points[t1[1]]
        c, d = world_points[t2[0]], world_points[t2[1]]
        dx1, dy1 = b[0] - a[0], b[1] - a[1]
        dx2, dy2 = d[0] - c[0], d[1] - c[1]
        cross = dx1 * dy2 - dy1 * dx2
        if abs(cross) <= 1e-9:
            raise ValueError("两直线平行，无交点。")
        t = ((c[0] - a[0]) * dy2 - (c[1] - a[1]) * dx2) / cross
        return (a[0] + t * dx1, a[1] + t * dy1)

    if dkind == "reflect":
        p = world_points[str(item["point"]).strip()]
        a, b = get_edge("across")
        vx, vy = b[0] - a[0], b[1] - a[1]
        denom = vx * vx + vy * vy
        if denom <= 1e-12:
            raise ValueError("对称轴端点重合。")
        t = ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / denom
        fx, fy = a[0] + t * vx, a[1] + t * vy
        return (2.0 * fx - p[0], 2.0 * fy - p[1])

    if dkind == "circle_point":
        if not circle_info:
            raise ValueError("circle_point 仅适用于圆。")
        cx, cy = circle_info["center"]
        r = circle_info["radius"]
        rad = math.radians(_number(item["angle"]))
        return (cx + r * math.cos(rad), cy + r * math.sin(rad))

    raise ValueError(f"不支持的派生点类型：{dkind}")


def _normalize_edge_groups(raw, known_points):
    """Parse equal_segments / parallel_segments into list of (group_idx, [(u, v), ...])."""
    if not raw:
        return []
    groups = {}
    auto_group = 1
    for entry in raw:
        if isinstance(entry, dict):
            g = int(entry.get("group", 1))
            tokens = _parse_vertex_tokens(entry["edge"], known_points)
            if len(tokens) != 2:
                raise ValueError("边标记须包含两个顶点。")
            groups.setdefault(g, []).append((tokens[0], tokens[1]))
        elif isinstance(entry, (list, tuple)):
            g = auto_group
            auto_group += 1
            for edge_ref in entry:
                tokens = _parse_vertex_tokens(edge_ref, known_points)
                if len(tokens) != 2:
                    raise ValueError("边组内每项须包含两个顶点。")
                groups.setdefault(g, []).append((tokens[0], tokens[1]))
        else:
            raise ValueError("边标记组格式有误。")
    return sorted(groups.items(), key=lambda kv: kv[0])


def right_triangle_from_text(text):
    """Recover the actual two printed legs of a right triangle at C."""
    from tutoros.math_verify import normalize_math

    plain = normalize_math(text).replace("$", "")
    if not re.search(r"(?:\\angle|∠)(?:ACB|BCA|C)=90(?!\d)|直角在C", plain):
        return None
    legs = [re.search(rf"(?<![A-Za-z])(?:{edge}|{edge[::-1]})=(\d+(?:\.\d+)?)(?![\d./^])", plain)
            for edge in ("AC", "BC")]
    if any(match is None for match in legs):
        return None
    a, b = (float(match[1]) for match in legs)
    if not 0 < a <= 1000 or not 0 < b <= 1000:
        return None
    spec = {
        "kind": "triangle",
        "points": [[a, 0], [0, b], [0, 0]],
        "labels": ["A", "B", "C"],
        "right_angle": "C",
        "edge_labels": [{"edge": edge, "text": match[1]} for edge, match in zip(("AC", "BC"), legs)],
    }
    if re.search(r"CD\\perpAB|CD⊥AB|CD垂直于?AB", plain):
        spec.update(
            derived_points=[{"name": "D", "kind": "foot", "from": "C", "to": "AB"}],
            extra_segments=["CD"],
            right_angles=["CDA"],
        )
    return spec


def _nice_scale(peak, ticks=4):
    raw_step = peak / ticks
    magnitude = 10 ** math.floor(math.log10(raw_step))
    for factor in (1, 2, 2.5, 5, 10):
        step = factor * magnitude
        if step >= raw_step - 1e-12:
            y_max = math.ceil(peak / step - 1e-12) * step
            count = max(1, int(round(y_max / step)))
            return y_max, count, step
    return peak, ticks, raw_step


_QUAD_KIND_ALIASES = {"parallelogram", "rectangle", "square", "rhombus", "trapezoid", "polygon"}
_TRI_KIND_ALIASES = {"right_triangle", "isosceles_triangle", "equilateral_triangle", "sas_triangle", "sss_triangle"}


_DERIVED_KIND_ALIASES = {
    "mid": "midpoint",
    "perp": "perpendicular",
    "intersect": "intersection",
    "projection": "foot",
    "perp_foot": "foot",
    "foot_of_perpendicular": "foot",
    "reflection": "reflect",
    "symmetry": "reflect",
    "point_on_segment": "ratio",
    "divide": "ratio",
    "section": "ratio",
}


def _normalize_derived_point(item, fallback_name=""):
    entry = dict(item)
    raw_kind = str(
        entry.get("kind") or entry.get("type") or entry.get("op") or entry.get("method") or entry.get("mode") or ""
    ).strip().lower()
    dkind = _DERIVED_KIND_ALIASES.get(raw_kind, raw_kind)
    if dkind:
        entry["kind"] = dkind
    if not str(entry.get("name", "")).strip():
        for key in (("label", "id", "vertex") if dkind == "reflect" else ("label", "id", "vertex", "point")):
            val = str(entry.get(key, "")).strip()
            if val:
                entry["name"] = val
                break
        if not str(entry.get("name", "")).strip() and fallback_name:
            entry["name"] = str(fallback_name).strip()

    if dkind in ("midpoint", "ratio"):
        if "of" not in entry and "between" not in entry:
            for alt in ("segment", "edge", "on", "line", "points"):
                if alt in entry:
                    entry["of"] = entry[alt]
                    break
        if dkind == "ratio" and "ratios" not in entry and "ratio" not in entry:
            for alt in ("t", "fraction", "pos"):
                if alt in entry:
                    entry["ratio"] = entry[alt]
                    break
    elif dkind == "foot":
        if "from" not in entry:
            for alt in ("point", "vertex"):
                if alt in entry:
                    entry["from"] = entry[alt]
                    break
        if "to" not in entry:
            for alt in ("on", "line", "segment", "edge"):
                if alt in entry:
                    entry["to"] = entry[alt]
                    break
    elif dkind == "parallel":
        if "from" not in entry:
            for alt in ("point", "vertex"):
                if alt in entry:
                    entry["from"] = entry[alt]
                    break
        if "along" not in entry:
            for alt in ("to", "line", "segment", "edge", "parallel_to"):
                if alt in entry:
                    entry["along"] = entry[alt]
                    break
    elif dkind == "perpendicular":
        if "from" not in entry:
            for alt in ("point", "vertex"):
                if alt in entry:
                    entry["from"] = entry[alt]
                    break
        if "to" not in entry:
            for alt in ("on", "line", "segment", "edge"):
                if alt in entry:
                    entry["to"] = entry[alt]
                    break
        if "length" not in entry:
            entry["length"] = 2.0
    elif dkind == "intersection":
        if "lines" not in entry:
            for alt in ("of", "segments", "edges"):
                if alt in entry:
                    entry["lines"] = entry[alt]
                    break
            else:
                if "line1" in entry and "line2" in entry:
                    entry["lines"] = [entry["line1"], entry["line2"]]
                elif "seg1" in entry and "seg2" in entry:
                    entry["lines"] = [entry["seg1"], entry["seg2"]]
    elif dkind == "reflect":
        if "point" not in entry and "from" in entry:
            entry["point"] = entry["from"]
        if "across" not in entry:
            for alt in ("line", "axis", "over", "segment", "edge"):
                if alt in entry:
                    entry["across"] = entry[alt]
                    break
    return entry


def _normalize_diagram_spec(raw):
    """Tolerate common LLM schema variations so valid geometry/diagram ideas render cleanly."""
    spec = dict(raw)
    kind = str(spec.get("kind") or spec.get("type") or "").strip().lower()
    if kind in _QUAD_KIND_ALIASES:
        construct = dict(spec.get("construct") or {})
        if not construct.get("type") and not construct.get("shape"):
            construct["type"] = "parallelogram" if kind == "polygon" else kind
        spec["kind"] = "quadrilateral"
        if not spec.get("points"):
            spec["construct"] = construct
    elif kind in _TRI_KIND_ALIASES:
        construct = dict(spec.get("construct") or {})
        if not construct.get("type") and not construct.get("shape"):
            construct["type"] = kind
        spec["kind"] = "triangle"
        if not spec.get("points"):
            spec["construct"] = construct
    elif kind:
        spec["kind"] = kind

    raw_derived = spec.get("derived_points")
    if isinstance(raw_derived, dict):
        spec["derived_points"] = [
            _normalize_derived_point(v, fallback_name=k) for k, v in raw_derived.items() if isinstance(v, dict)
        ]
    elif isinstance(raw_derived, list):
        spec["derived_points"] = [
            _normalize_derived_point(item) if isinstance(item, dict) else item for item in raw_derived
        ]

    raw_edges = spec.get("edge_labels")
    if isinstance(raw_edges, dict):
        spec["edge_labels"] = [{"edge": str(k), "text": str(v)} for k, v in raw_edges.items()]
    elif isinstance(raw_edges, list):
        norm_edges = []
        for item in raw_edges:
            if isinstance(item, dict):
                entry = dict(item)
                if "text" not in entry and "label" in entry:
                    entry["text"] = entry["label"]
                norm_edges.append(entry)
        spec["edge_labels"] = norm_edges

    raw_angles = spec.get("angle_labels")
    if isinstance(raw_angles, dict):
        spec["angle_labels"] = [{"angle": str(k), "text": str(v)} for k, v in raw_angles.items()]
    elif isinstance(raw_angles, list):
        norm_angles = []
        for item in raw_angles:
            if isinstance(item, dict):
                entry = dict(item)
                if "text" not in entry and "label" in entry:
                    entry["text"] = entry["label"]
                norm_angles.append(entry)
        spec["angle_labels"] = norm_angles
    return spec


def render(spec):
    if not isinstance(spec, dict):
        raise ValueError("请使用绘图 JSON 对象。")
    spec = _normalize_diagram_spec(spec)
    canvas = Image.new("L", (1500, 900), 255)
    draw = ImageDraw.Draw(canvas)
    cjk_font = Path("C:/Windows/Fonts/simsun.ttc")
    font = ImageFont.truetype(str(cjk_font), 32) if cjk_font.is_file() else ImageFont.load_default(size=30)
    small_font = ImageFont.truetype(str(cjk_font), 26) if cjk_font.is_file() else ImageFont.load_default(size=24)
    title_font = ImageFont.truetype(str(cjk_font), 38) if cjk_font.is_file() else ImageFont.load_default(size=36)

    latin_font = Path("C:/Windows/Fonts/arialbd.ttf")
    vertex_font = ImageFont.truetype(str(latin_font), 58) if latin_font.is_file() else ImageFont.load_default(size=54)
    measure_font = ImageFont.truetype(str(cjk_font), 46) if cjk_font.is_file() else ImageFont.load_default(size=44)

    def label(point, value, anchor="mm", face=None, *, halo=False):
        text = str(value)[:28]
        use_font = face or font
        if halo:
            left, top, right, bottom = draw.textbbox(point, text, font=use_font, anchor=anchor)
            draw.rectangle((left - 4, top - 3, right + 4, bottom + 3), fill=255)
        draw.text(point, text, font=use_font, fill=0, anchor=anchor)

    def place_free(candidates, value, *, face=None, pad=5, min_bg=200, halo=False, fallback=False):
        text = str(value)[:28]
        use_font = face or font
        for point, anchor in candidates:
            left, top, right, bottom = draw.textbbox(point, text, font=use_font, anchor=anchor)
            bounds = (int(left) - pad, int(top) - pad, math.ceil(right) + pad, math.ceil(bottom) + pad)
            if bounds[0] >= 0 and bounds[1] >= 0 and bounds[2] <= canvas.width and bounds[3] <= canvas.height:
                if canvas.crop(bounds).getextrema()[0] >= min_bg:
                    label(point, text, anchor=anchor, face=use_font, halo=halo)
                    return True
        if fallback and candidates:
            point, anchor = candidates[0]
            label(point, text, anchor=anchor, face=use_font, halo=True)
            return True
        return False

    def line(points, width=4):
        draw.line(points, fill=0, width=width, joint="curve")

    def transform(x_range, y_range, *, equal=False):
        xmin, xmax = _range(x_range)
        ymin, ymax = _range(y_range)
        xs, ys = 1240 / (xmax - xmin), 690 / (ymax - ymin)
        if equal:
            xs = ys = min(xs, ys)
        return lambda x, y: (750 + (x - (xmin + xmax) / 2) * xs, 445 - (y - (ymin + ymax) / 2) * ys)

    def arrow(start, end, *, vertical=False):
        line((start, end))
        x, y = end
        tip = [(x, y), (x - 12, y + 22), (x + 12, y + 22)] if vertical else [(x, y), (x - 22, y - 12), (x - 22, y + 12)]
        draw.polygon(tip, fill=0)

    try:
        kind = spec.get("kind")
        if kind == "number_line":
            low, high = _range(spec.get("range", [-5, 5]))
            at = lambda x: 118 + (x - low) / (high - low) * 1244
            arrow((86, 480), (1410, 480))
            for i in range(11):
                v = low + (high - low) * i / 10
                x = at(v)
                line(((x, 467), (x, 493)))
                label((x, 551), f"{v:g}")
            a, b, a_open, b_open = spec["interval"]
            a, b = _number(a), _number(b)
            if not low <= a < b <= high or type(a_open) is not bool or type(b_open) is not bool:
                raise ValueError("有限区间须位于数轴范围内，并写明端点是否开放。")
            line(((at(a), 480), (at(a), 385), (at(b), 385), (at(b), 480)), 8)
            for value, opened in ((a, a_open), (b, b_open)):
                x = at(value)
                draw.ellipse((x-12, 468, x+12, 492), fill=255 if opened else 0, outline=0, width=4)
                label((x, 346), f"{value:g}")
        elif kind == "function":
            import sympy as sp
            from sympy.parsing.sympy_parser import (
                convert_xor,
                implicit_multiplication_application,
                parse_expr,
                standard_transformations,
            )

            x_range, y_range = spec.get("x_range", [-5, 5]), spec.get("y_range", [-5, 5])
            xmin, xmax = _range(x_range)
            ymin, ymax = _range(y_range)
            xy = transform(x_range, y_range)
            variable = sp.Symbol("x", real=True)
            _fn_locals = {
                "x": variable,
                "sin": sp.sin,
                "cos": sp.cos,
                "tan": sp.tan,
                "exp": sp.exp,
                "log": sp.log,
                "ln": sp.log,
                "sqrt": sp.sqrt,
                "abs": sp.Abs,
                "Abs": sp.Abs,
                "pi": sp.pi,
                "e": sp.E,
            }
            _fn_globals = {
                "__builtins__": {},
                "Integer": sp.Integer,
                "Float": sp.Float,
                "Rational": sp.Rational,
                "Symbol": sp.Symbol,
            }
            _allowed_funcs = (sp.sin, sp.cos, sp.tan, sp.exp, sp.log, sp.Abs, sp.Pow)

            def _parse_fn(expr_str):
                cleaned = str(expr_str or "").strip().replace("$", "")
                if cleaned.startswith("y="):
                    cleaned = cleaned[2:].strip()
                if not cleaned or len(cleaned) > 120:
                    raise ValueError("函数表达式为空或过长。")
                expr = parse_expr(
                    cleaned,
                    local_dict=_fn_locals,
                    global_dict=_fn_globals,
                    transformations=standard_transformations + (implicit_multiplication_application, convert_xor),
                    evaluate=True,
                )
                if not isinstance(expr, sp.Basic):
                    raise ValueError("函数表达式格式有误。")
                for sym in expr.free_symbols:
                    if sym != variable:
                        raise ValueError(f"函数图仅支持单变量 x，不支持 {sym}。")
                for node in expr.atoms(sp.Function):
                    if not isinstance(node, _allowed_funcs):
                        raise ValueError(f"不支持的函数：{type(node).__name__}")
                return expr

            # Build normalized list of curve specs (backward compatible with single `expression`)
            curves = []
            if spec.get("pieces"):
                for idx, piece in enumerate(spec["pieces"]):
                    if isinstance(piece, dict) and piece.get("expression"):
                        pr = piece.get("range") or [xmin, xmax]
                        curves.append({
                            "expression": piece["expression"],
                            "x_min": max(xmin, _number(pr[0])),
                            "x_max": min(xmax, _number(pr[1])),
                            "dashed": str(piece.get("style", "")).lower() == "dashed",
                            "label": piece.get("label") or (spec.get("equation_label") if idx == 0 else None),
                        })
            elif spec.get("expressions"):
                for idx, item in enumerate(spec["expressions"]):
                    if isinstance(item, str):
                        curves.append({"expression": item, "x_min": xmin, "x_max": xmax, "dashed": False, "label": None})
                    elif isinstance(item, dict) and item.get("expression"):
                        curves.append({
                            "expression": item["expression"],
                            "x_min": max(xmin, _number(item["x_range"][0])) if item.get("x_range") else xmin,
                            "x_max": min(xmax, _number(item["x_range"][1])) if item.get("x_range") else xmax,
                            "dashed": str(item.get("style", "")).lower() == "dashed",
                            "label": item.get("label"),
                        })
            elif spec.get("expression"):
                curves.append({
                    "expression": spec["expression"],
                    "x_min": xmin,
                    "x_max": xmax,
                    "dashed": False,
                    "label": spec.get("equation_label") or spec.get("label") or (f"y = {spec['expression']}" if spec.get("show_equation") else None),
                })
            else:
                raise ValueError("函数图须提供 expression、expressions 或 pieces。")

            parsed_curves = []
            all_poly_deg1 = True
            for c_spec in curves:
                formula = _parse_fn(c_spec["expression"])
                is_poly = formula.is_polynomial(variable)
                poly_obj = sp.Poly(formula, variable) if is_poly else None
                if poly_obj and poly_obj.degree() > 8:
                    raise ValueError("支持至多八次多项式。")
                if not (poly_obj and poly_obj.degree() <= 1):
                    all_poly_deg1 = False
                fn = sp.lambdify(variable, formula, modules=["math"])
                parsed_curves.append((c_spec, formula, poly_obj, fn))

            y_axis, x_axis = min(max(0, xmin), xmax), min(max(0, ymin), ymax)
            show_grid = bool(spec.get("grid", all_poly_deg1 and len(parsed_curves) == 1))
            if show_grid:
                for index in range(1, 10):
                    tx = xmin + (xmax - xmin) * index / 10
                    ty = ymin + (ymax - ymin) * index / 10
                    draw.line((xy(tx, ymin), xy(tx, ymax)), fill=228, width=2)
                    draw.line((xy(xmin, ty), xy(xmax, ty)), fill=228, width=2)
            arrow(xy(xmin, x_axis), xy(xmax, x_axis))
            arrow(xy(y_axis, ymin), xy(y_axis, ymax), vertical=True)
            x_name = str(spec.get("x_label") or "x").strip() or "x"
            y_name = str(spec.get("y_label") or "y").strip() or "y"
            label((min(canvas.width - 16, xy(xmax, x_axis)[0] + 24), xy(xmax, x_axis)[1]), x_name, anchor="lm", halo=show_grid)
            label((xy(y_axis, ymax)[0], max(28, xy(y_axis, ymax)[1] - 34)), y_name, anchor="mm", halo=show_grid)
            if spec.get("title"):
                label((750, 34), spec["title"], face=title_font, halo=show_grid)

            # Optional dashed asymptotes (vertical x=c or horizontal y=c)
            for asym in spec.get("asymptotes", []):
                if isinstance(asym, dict):
                    if "x" in asym:
                        ax_v = _number(asym["x"])
                        if xmin <= ax_v <= xmax:
                            p_top, p_bot = xy(ax_v, ymax), xy(ax_v, ymin)
                            for y_cur in range(int(p_top[1]), int(p_bot[1]), 22):
                                draw.line(((p_top[0], y_cur), (p_top[0], min(p_bot[1], y_cur + 12))), fill=80, width=3)
                    if "y" in asym:
                        ay_v = _number(asym["y"])
                        if ymin <= ay_v <= ymax:
                            p_l, p_r = xy(xmin, ay_v), xy(xmax, ay_v)
                            for x_cur in range(int(p_l[0]), int(p_r[0]), 22):
                                draw.line(((x_cur, p_l[1]), (min(p_r[0], x_cur + 12), p_l[1])), fill=80, width=3)

            ticks = []
            for index in range(1, 10):
                for axis_low, axis_high, axis, is_x in ((xmin, xmax, x_axis, True), (ymin, ymax, y_axis, False)):
                    tick = axis_low + (axis_high - axis_low) * index / 10
                    if abs(tick) < 1e-12:
                        continue
                    px, py = xy(tick, axis) if is_x else xy(axis, tick)
                    line(((px, py - 6), (px, py + 6)) if is_x else ((px - 6, py), (px + 6, py)), 3)
                    positions = [((px, py + 28), "mm"), ((px, py - 28), "mm")] if is_x else [
                        ((px - 15, py), "rm"), ((px + 15, py), "lm"), ((px - 15, py + 22), "rm"),
                        ((px - 15, py - 22), "rm"), ((px + 15, py + 22), "lm"), ((px + 15, py - 22), "lm")]
                    ticks.append((f"{tick:g}", positions))
            if xmin < 0 < xmax and ymin < 0 < ymax:
                px, py = xy(0, 0)
                ticks.append(("0", [((px - 15, py + 28), "rm"), ((px + 15, py + 28), "lm"),
                                    ((px - 15, py - 28), "rm"), ((px + 15, py - 28), "lm")]))

            y_jump_limit = (ymax - ymin) * 0.45
            for c_idx, (c_spec, _, _, fn) in enumerate(parsed_curves):
                c_xmin, c_xmax = c_spec["x_min"], c_spec["x_max"]
                if c_xmax <= c_xmin:
                    continue
                previous = None
                prev_y = None
                plotted = []
                steps = 600
                for i in range(steps + 1):
                    x = c_xmin + (c_xmax - c_xmin) * i / steps
                    try:
                        y_raw = fn(x)
                        if isinstance(y_raw, complex) or not math.isfinite(float(y_raw)):
                            raise ValueError("non-real")
                        y = float(y_raw)
                    except (ValueError, ZeroDivisionError, OverflowError, TypeError):
                        previous = None
                        prev_y = None
                        continue
                    if not ymin <= y <= ymax or (prev_y is not None and abs(y - prev_y) > y_jump_limit):
                        previous = None
                        prev_y = y if ymin <= y <= ymax else None
                        continue
                    point = xy(x, y)
                    plotted.append(point)
                    if previous and (not c_spec["dashed"] or i % 6 < 4):
                        line((previous, point), 6 if not c_spec["dashed"] else 4)
                    previous = point
                    prev_y = y
                eq_text = c_spec.get("label")
                if eq_text and plotted:
                    anchor_pt = plotted[min(len(plotted) - 1, int(len(plotted) * 0.72))]
                    px, py = anchor_pt
                    place_free(
                        [((px + 20, py - 34), "lm"), ((px - 20, py - 34), "rm"),
                         ((px + 20, py + 34), "lm"), ((px - 20, py + 34), "rm"),
                         ((1350, 140), "rm"), ((180, 140), "lm")],
                        eq_text, face=font, halo=True, fallback=True,
                    )

            marked_points = []
            for item in spec.get("points", []):
                if isinstance(item, dict) and "x" in item and "y" in item:
                    mx, my = _number(item["x"]), _number(item["y"])
                    if xmin <= mx <= xmax and ymin <= my <= ymax:
                        marked_points.append((mx, my, str(item.get("label") or f"({mx:g},{my:g})")))
            if spec.get("mark_intercepts") and len(parsed_curves) == 1 and parsed_curves[0][2] and parsed_curves[0][2].degree() == 1:
                coeffs = [float(v) for v in parsed_curves[0][2].all_coeffs()]
                k, b = coeffs[0], coeffs[1]
                if ymin <= b <= ymax and xmin <= 0 <= xmax:
                    marked_points.append((0.0, b, f"(0,{b:g})"))
                if abs(k) > 1e-12:
                    x0 = -b / k
                    if xmin <= x0 <= xmax and ymin <= 0 <= ymax and (abs(x0) > 1e-9 or abs(b) > 1e-9):
                        marked_points.append((x0, 0.0, f"({x0:g},0)"))
            for mx, my, text in marked_points:
                px, py = xy(mx, my)
                draw.ellipse((px - 8, py - 8, px + 8, py + 8), fill=0)
                place_free(
                    [((px + 14, py - 24), "lm"), ((px - 14, py - 24), "rm"),
                     ((px + 14, py + 24), "lm"), ((px - 14, py + 24), "rm")],
                    text, face=small_font, halo=True, fallback=True,
                )
            for value, positions in ticks:
                place_free(positions, value, face=font, halo=show_grid)
        elif kind == "conic":
            ctype = str(spec.get("conic_type") or spec.get("type") or "ellipse").strip().lower()
            cx, cy = map(_number, spec.get("center", [0, 0]))
            axis = str(spec.get("axis", "x")).strip().lower()
            if ctype == "ellipse":
                a = _number(spec.get("a", 5))
                b = _number(spec.get("b", 3))
                if a <= 0 or b <= 0:
                    raise ValueError("椭圆半轴须为正。")
                rx, ry = (a, b) if axis == "x" else (b, a)
                span = max(rx, ry) * 1.35
                xy = transform([cx - span, cx + span], [cy - span, cy + span], equal=True)
                arrow(xy(cx - span, 0), xy(cx + span, 0))
                arrow(xy(0, cy - span), xy(0, cy + span), vertical=True)
                pts = [xy(cx + rx * math.cos(t), cy + ry * math.sin(t)) for t in [i * 2 * math.pi / 240 for i in range(241)]]
                line(pts, 6)
                c_val = math.sqrt(abs(a * a - b * b))
                if c_val > 1e-6 and spec.get("show_foci", True):
                    f_pts = [(cx - c_val, cy), (cx + c_val, cy)] if axis == "x" else [(cx, cy - c_val), (cx, cy + c_val)]
                    for idx, (fx, fy) in enumerate(f_pts, 1):
                        px, py = xy(fx, fy)
                        draw.ellipse((px - 7, py - 7, px + 7, py + 7), fill=0)
                        place_free([((px, py + 28), "mm"), ((px, py - 28), "mm")], f"F{idx}", face=small_font, halo=True, fallback=True)
            elif ctype == "hyperbola":
                a = _number(spec.get("a", 3))
                b = _number(spec.get("b", 4))
                if a <= 0 or b <= 0:
                    raise ValueError("双曲线参数须为正。")
                span = max(a, b) * 2.2
                xy = transform([cx - span, cx + span], [cy - span, cy + span], equal=True)
                arrow(xy(cx - span, 0), xy(cx + span, 0))
                arrow(xy(0, cy - span), xy(0, cy + span), vertical=True)
                slope = (b / a) if axis == "x" else (a / b)
                for sgn in (1, -1):
                    p1, p2 = xy(cx - span * 0.9, cy - sgn * slope * span * 0.9), xy(cx + span * 0.9, cy + sgn * slope * span * 0.9)
                    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                    tot = math.hypot(dx, dy)
                    for step_i in range(0, int(tot), 24):
                        s = (p1[0] + dx * step_i / tot, p1[1] + dy * step_i / tot)
                        e = (p1[0] + dx * min(tot, step_i + 14) / tot, p1[1] + dy * min(tot, step_i + 14) / tot)
                        draw.line((s, e), fill=90, width=3)
                for branch in (-1, 1):
                    pts = []
                    for i in range(-80, 81):
                        t = i * 0.02
                        if axis == "x":
                            x_v, y_v = cx + branch * a * math.cosh(t), cy + b * math.sinh(t)
                        else:
                            x_v, y_v = cx + b * math.sinh(t), cy + branch * a * math.cosh(t)
                        if abs(x_v - cx) <= span and abs(y_v - cy) <= span:
                            pts.append(xy(x_v, y_v))
                    if len(pts) >= 2:
                        line(pts, 6)
                c_val = math.hypot(a, b)
                if spec.get("show_foci", True):
                    f_pts = [(cx - c_val, cy), (cx + c_val, cy)] if axis == "x" else [(cx, cy - c_val), (cx, cy + c_val)]
                    for idx, (fx, fy) in enumerate(f_pts, 1):
                        px, py = xy(fx, fy)
                        draw.ellipse((px - 7, py - 7, px + 7, py + 7), fill=0)
                        place_free([((px, py + 28), "mm"), ((px, py - 28), "mm")], f"F{idx}", face=small_font, halo=True, fallback=True)
            elif ctype == "parabola":
                p_val = _number(spec.get("p", 2))
                if abs(p_val) < 1e-6:
                    raise ValueError("抛物线焦准距 p 不能为零。")
                span = abs(p_val) * 3.2
                xy = transform([cx - span, cx + span], [cy - span, cy + span], equal=True)
                arrow(xy(cx - span, 0), xy(cx + span, 0))
                arrow(xy(0, cy - span), xy(0, cy + span), vertical=True)
                pts = []
                for i in range(-120, 121):
                    t = (i / 120.0) * span * 0.85
                    if axis == "x":
                        x_v, y_v = cx + (t * t) / (2 * p_val), cy + t
                    else:
                        x_v, y_v = cx + t, cy + (t * t) / (2 * p_val)
                    if abs(x_v - cx) <= span and abs(y_v - cy) <= span:
                        pts.append(xy(x_v, y_v))
                if len(pts) >= 2:
                    line(pts, 6)
                fx, fy = (cx + p_val / 2, cy) if axis == "x" else (cx, cy + p_val / 2)
                px, py = xy(fx, fy)
                draw.ellipse((px - 7, py - 7, px + 7, py + 7), fill=0)
                place_free([((px + 18, py - 22), "lm"), ((px - 18, py - 22), "rm")], "F", face=small_font, halo=True, fallback=True)
            else:
                raise ValueError(f"不支持的圆锥曲线类型：{ctype}")
            if spec.get("title"):
                label((750, 34), spec["title"], face=title_font)
        elif kind == "solid_geometry":
            shape = str(spec.get("shape", "cube")).strip().lower()
            def proj(x3, y3, z3):
                return (x3 - 0.38 * y3, z3 - 0.34 * y3)

            pts3 = {}
            solid_segs = []
            dashed_segs = []
            if shape in {"cube", "cuboid"}:
                lx = _number(spec.get("lx", spec.get("side", 4)))
                ly = _number(spec.get("ly", spec.get("side", 4)))
                lz = _number(spec.get("lz", spec.get("side", 4)))
                if min(lx, ly, lz) <= 0:
                    raise ValueError("长方体棱长须为正。")
                pts3 = {
                    "A": (0, ly, 0), "B": (lx, ly, 0), "C": (lx, 0, 0), "D": (0, 0, 0),
                    "A1": (0, ly, lz), "B1": (lx, ly, lz), "C1": (lx, 0, lz), "D1": (0, 0, lz),
                }
                solid_segs = ["AB", "BC", "A1B1", "B1C1", "C1D1", "D1A1", "AA1", "BB1", "CC1"]
                dashed_segs = ["AD", "DC", "DD1"]
            elif shape == "pyramid":
                base = _number(spec.get("base", 4))
                height = _number(spec.get("height", 4.5))
                if base <= 0 or height <= 0:
                    raise ValueError("棱锥底边与高须为正。")
                pts3 = {
                    "A": (0, base, 0), "B": (base, base, 0), "C": (base, 0, 0), "D": (0, 0, 0),
                    "P": (base / 2, base / 2, height), "O": (base / 2, base / 2, 0),
                }
                solid_segs = ["AB", "BC", "PA", "PB", "PC"]
                dashed_segs = ["AD", "DC", "PD", "PO"]
            elif shape == "triangular_prism":
                base = _number(spec.get("base", 4))
                height = _number(spec.get("height", 5))
                if base <= 0 or height <= 0:
                    raise ValueError("三棱柱参数须为正。")
                h_tri = base * math.sqrt(3) / 2
                pts3 = {
                    "A": (0, h_tri, 0), "B": (base, h_tri, 0), "C": (base / 2, 0, 0),
                    "A1": (0, h_tri, height), "B1": (base, h_tri, height), "C1": (base / 2, 0, height),
                }
                solid_segs = ["AB", "A1B1", "B1C1", "C1A1", "AA1", "BB1", "CC1"]
                dashed_segs = ["AC", "BC"]
            else:
                raise ValueError(f"不支持的立体几何体：{shape}")

            world2d = {k: proj(*v) for k, v in pts3.items()}
            for item in spec.get("derived_points", []):
                if isinstance(item, dict) and item.get("name"):
                    world2d[str(item["name"]).strip()] = _solve_derived_point(item, world2d)
            xs = [p[0] for p in world2d.values()]
            ys = [p[1] for p in world2d.values()]
            pad_x = max(max(xs) - min(xs), 1.0) * 0.14
            pad_y = max(max(ys) - min(ys), 1.0) * 0.14
            xy = transform([min(xs) - pad_x, max(xs) + pad_x], [min(ys) - pad_y, max(ys) + pad_y], equal=True)
            pts2d = {k: xy(*v) for k, v in world2d.items()}
            c2d = (sum(p[0] for p in pts2d.values()) / len(pts2d), sum(p[1] for p in pts2d.values()) / len(pts2d))

            def draw_seg_list(seg_items, is_dashed):
                for s_item in seg_items:
                    toks = _parse_vertex_tokens(s_item, pts2d)
                    if len(toks) != 2:
                        continue
                    p1, p2 = pts2d[toks[0]], pts2d[toks[1]]
                    if not is_dashed:
                        line((p1, p2), 5)
                    else:
                        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                        tot = math.hypot(dx, dy)
                        if tot > 1e-6:
                            ux, uy = dx / tot, dy / tot
                            pos = 0.0
                            while pos < tot:
                                end_p = min(tot, pos + 16)
                                line(((p1[0] + ux * pos, p1[1] + uy * pos), (p1[0] + ux * end_p, p1[1] + uy * end_p)), 3)
                                pos += 28

            draw_seg_list(solid_segs, False)
            draw_seg_list(dashed_segs, True)
            draw_seg_list(spec.get("extra_segments", []), False)
            draw_seg_list(spec.get("dashed_segments", []), True)
            for name, pt in pts2d.items():
                dx, dy = pt[0] - c2d[0], pt[1] - c2d[1]
                length = math.hypot(dx, dy)
                d_vec = (dx / length, dy / length) if length > 1e-6 else (-0.7, 0.7)
                place_free([((pt[0] + d_vec[0] * 34, pt[1] + d_vec[1] * 34), "mm"),
                            ((pt[0] + 28, pt[1] - 28), "mm")], name, face=small_font, halo=True, fallback=True)
            if spec.get("title"):
                label((48, 36), spec["title"], anchor="lm", face=title_font)
        elif kind == "force_diagram":
            scene = str(spec.get("scene", "incline")).strip().lower()
            cx, cy = 750.0, 450.0
            if scene == "incline":
                ang = _number(spec.get("angle", 30))
                rad = math.radians(ang)
                base_l, base_r = (320, 720), (1180, 720)
                apex = (1180, max(160.0, 720 - 860 * math.tan(rad)))
                line((base_l, base_r, apex, base_l), 5)
                ux, uy = math.cos(rad), -math.sin(rad)
                nx, ny = -math.sin(rad), -math.cos(rad)
                mid_x, mid_y = (base_l[0] + apex[0]) * 0.5, (base_l[1] + apex[1]) * 0.5
                bw, bh = 110.0, 66.0
                b_pts = [
                    (mid_x - ux * bw / 2, mid_y - uy * bw / 2),
                    (mid_x + ux * bw / 2, mid_y + uy * bw / 2),
                    (mid_x + ux * bw / 2 + nx * bh, mid_y + uy * bw / 2 + ny * bh),
                    (mid_x - ux * bw / 2 + nx * bh, mid_y - uy * bw / 2 + ny * bh),
                ]
                draw.polygon(b_pts, fill=240, outline=0, width=4)
                cx, cy = mid_x + nx * bh / 2, mid_y + ny * bh / 2
            else:
                draw.rectangle((660, 390, 840, 510), fill=240, outline=0, width=5)
                line(((280, 510), (1220, 510)), 5)
            draw.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), fill=0)
            for force in spec.get("forces", [{"label": "G", "angle": -90}, {"label": "N", "angle": 90}]):
                f_label = str(force.get("label", "F"))[:12]
                f_rad = math.radians(_number(force.get("angle", -90)))
                f_len = _number(force.get("length", 170))
                ex, ey = cx + f_len * math.cos(f_rad), cy - f_len * math.sin(f_rad)
                line(((cx, cy), (ex, ey)), 5)
                ux, uy = math.cos(f_rad), -math.sin(f_rad)
                nx_a, ny_a = -uy, ux
                draw.polygon([(ex, ey), (ex - ux * 22 + nx_a * 11, ey - uy * 22 + ny_a * 11),
                              (ex - ux * 22 - nx_a * 11, ey - uy * 22 - ny_a * 11)], fill=0)
                place_free([((ex + ux * 28, ey + uy * 28), "mm"),
                            ((ex + nx_a * 28, ey + ny_a * 28), "mm")], f_label, face=font, halo=True, fallback=True)
            if spec.get("title"):
                label((750, 38), spec["title"], face=title_font)
        elif kind in {"bar", "line", "pie"}:
            values = [_number(value) for value in spec["values"]]
            labels = spec.get("labels", list(range(1, len(values) + 1)))
            if not 1 <= len(values) <= 12 or len(labels) != len(values) or min(values) < 0 or not max(values):
                raise ValueError("统计图需要 1–12 个非负数据，且至少一个为正。")
            if kind == "pie":
                if spec.get("title"):
                    label((750, 44), spec["title"], face=title_font)
                angle, total = -90, sum(values)
                for value, name in zip(values, labels):
                    if value == 0:
                        continue
                    sweep = 360 * value / total
                    draw.pieslice((460, 150, 1040, 730), angle, angle+sweep, outline=0, width=5)
                    mid = math.radians(angle + sweep / 2)
                    label((750 + 385*math.cos(mid), 440 + 330*math.sin(mid)), f"{name} ({value:g})")
                    angle += sweep
            else:
                left_x, right_x, top_y, bottom_y = 175, 1390, 130, 740
                peak = max(values)
                if spec.get("y_max") is not None:
                    y_max = _number(spec["y_max"])
                    if y_max < peak:
                        raise ValueError("纵轴上限不能小于数据最大值。")
                    tick_count = 4
                    tick_step = y_max / tick_count
                else:
                    y_max, tick_count, tick_step = _nice_scale(peak, ticks=4)
                if spec.get("title"):
                    label((750, 40), spec["title"], face=title_font)
                y_label = str(spec.get("y_label") or "").strip()
                unit = str(spec.get("unit") or "").strip()
                y_caption = f"{y_label}（{unit}）" if y_label and unit else (y_label or (f"单位：{unit}" if unit else ""))
                if y_caption:
                    label((left_x + 16, top_y - 38), y_caption, anchor="lm", face=font)
                for tick_idx in range(1, tick_count + 1):
                    tv = tick_step * tick_idx
                    ty = bottom_y - (bottom_y - top_y) * (tv / y_max)
                    draw.line(((left_x, ty), (right_x - 20, ty)), fill=220, width=2)
                    line(((left_x - 10, ty), (left_x, ty)), 3)
                    label((left_x - 18, ty), f"{tv:g}", anchor="rm", face=small_font)
                label((left_x - 18, bottom_y), "0", anchor="rm", face=small_font)
                arrow((left_x, bottom_y), (right_x, bottom_y))
                arrow((left_x, bottom_y), (left_x, top_y - 54), vertical=True)
                x_label = str(spec.get("x_label") or "").strip()
                if x_label:
                    label((right_x + 8, bottom_y + 42), x_label, anchor="rm", face=small_font)
                points = []
                step = (right_x - left_x - 50) / len(values)
                dense_x = len(values) >= 7 or any(len(str(name)) > 5 for name in labels)
                x_font = small_font if dense_x else font
                prev_right = -1e9
                stagger = False
                for index, (value, name) in enumerate(zip(values, labels)):
                    x = left_x + 25 + step * (index + 0.5)
                    y = bottom_y - (bottom_y - top_y) * (value / y_max)
                    line(((x, bottom_y), (x, bottom_y + 8)), 3)
                    name_text = str(name)[:14]
                    bx0, _, bx1, _ = draw.textbbox((x, bottom_y + 38), name_text, font=x_font, anchor="mm")
                    if bx0 <= prev_right + 8:
                        stagger = not stagger
                    else:
                        stagger = False
                    prev_right = bx1
                    label((x, bottom_y + (72 if stagger else 38)), name_text, face=x_font)
                    points.append((x, y))
                    if kind == "bar":
                        half_w = min(step * 0.28, 64)
                        draw.rectangle((x - half_w, y, x + half_w, bottom_y), fill=225, outline=0, width=5)
                if kind == "line":
                    line(points, 5)
                    for x, y in points:
                        draw.ellipse((x - 8, y - 8, x + 8, y + 8), fill=0)
                for (x, y), value in zip(points, values):
                    candidates = [((x, y - 28), "mm"), ((x, y - 48), "mm"), ((x, y + 32), "mm")]
                    if y < top_y + 40:
                        candidates = [((x, y + 32), "mm"), ((x, y - 24), "mm")]
                    place_free(candidates, f"{value:g}", face=small_font if dense_x else font, halo=True, fallback=True)
        elif kind in {"triangle", "circle", "quadrilateral"}:
            world_points, raw_edges, automatic, circle_info = _construct_geometry(spec)
            all_xs = [pt[0] for pt in world_points.values()]
            all_ys = [pt[1] for pt in world_points.values()]
            if circle_info:
                cx, cy = circle_info["center"]
                r = circle_info["radius"]
                all_xs.extend([cx - r * 1.15, cx + r * 1.15])
                all_ys.extend([cy - r * 1.15, cy + r * 1.15])
            min_x, max_x = min(all_xs), max(all_xs)
            min_y, max_y = min(all_ys), max(all_ys)
            span_x = max(max_x - min_x, 1e-6)
            span_y = max(max_y - min_y, 1e-6)
            pad_x = span_x * 0.10
            pad_y = span_y * 0.10
            xy = transform([min_x - pad_x, max_x + pad_x], [min_y - pad_y, max_y + pad_y], equal=True)
            points = {name: xy(*pt) for name, pt in world_points.items()}

            if circle_info:
                cx, cy = circle_info["center"]
                r = circle_info["radius"]
                center = points[circle_info["center_name"]]
                p_tl = xy(cx - r, cy + r)
                p_br = xy(cx + r, cy - r)
                radius_px = abs(p_br[0] - p_tl[0]) / 2.0
                fig_span = radius_px * 2.0
            else:
                pxs = [p[0] for p in points.values()]
                pys = [p[1] for p in points.values()]
                center = (sum(pxs) / len(pxs), sum(pys) / len(pys))
                fig_span = max(max(pxs) - min(pxs), max(pys) - min(pys), 1.0)
                radius_px = 0.0

            base_w = max(4, min(6, int(round(fig_span / 130.0))))

            # Normalize solid vs dashed segments
            dashed_keys = set()
            for d_seg in spec.get("dashed_segments", []):
                toks = _parse_vertex_tokens(d_seg, points)
                if len(toks) != 2:
                    raise ValueError("虚线段须包含两个顶点。")
                dashed_keys.add(tuple(sorted(toks)))

            solid_edges = []
            dashed_edges = []
            seen_edges = set()
            for raw_seg in [*raw_edges, *spec.get("extra_segments", [])]:
                if isinstance(raw_seg, dict):
                    toks = _parse_vertex_tokens(raw_seg["edge"], points)
                    is_dashed = str(raw_seg.get("style", "")).lower() == "dashed"
                elif isinstance(raw_seg, (list, tuple)) and len(raw_seg) == 2:
                    toks = [str(raw_seg[0]).strip(), str(raw_seg[1]).strip()]
                    is_dashed = False
                else:
                    toks = _parse_vertex_tokens(raw_seg, points)
                    is_dashed = False
                if len(toks) != 2 or toks[0] not in points or toks[1] not in points:
                    raise ValueError(f"线段端点不存在：{raw_seg}")
                key = tuple(sorted(toks))
                if key in seen_edges:
                    continue
                seen_edges.add(key)
                if is_dashed or key in dashed_keys:
                    dashed_edges.append((toks[0], toks[1]))
                else:
                    solid_edges.append((toks[0], toks[1]))
            for d_seg in spec.get("dashed_segments", []):
                toks = _parse_vertex_tokens(d_seg, points)
                key = tuple(sorted(toks))
                if key not in seen_edges:
                    seen_edges.add(key)
                    dashed_edges.append((toks[0], toks[1]))

            def draw_dashed_line(p1, p2, width=4, dash=18, gap=12):
                dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                total = math.hypot(dx, dy)
                if total <= 1e-6:
                    return
                ux, uy = dx / total, dy / total
                pos = 0.0
                while pos < total:
                    end_pos = min(total, pos + dash)
                    s = (p1[0] + ux * pos, p1[1] + uy * pos)
                    e = (p1[0] + ux * end_pos, p1[1] + uy * end_pos)
                    line((s, e), width)
                    pos += dash + gap

            if circle_info:
                draw.ellipse((*p_tl, *p_br), outline=0, width=base_w)

            for left, right in solid_edges:
                line((points[left], points[right]), base_w)
            for left, right in dashed_edges:
                draw_dashed_line(points[left], points[right], width=max(3, base_w - 1))

            # Rule 1: solid center dot for circle center O
            if circle_info:
                dot_r = max(5, min(9, int(round(radius_px * 0.025))))
                draw.ellipse(
                    (center[0] - dot_r, center[1] - dot_r, center[0] + dot_r, center[1] + dot_r),
                    fill=0,
                )

            if spec.get("title"):
                label((48, 36), spec["title"], anchor="lm", face=title_font)

            def unit(dx, dy):
                length = math.hypot(dx, dy)
                if not length:
                    raise ValueError("线段端点不能重合。")
                return dx / length, dy / length

            def near(point, direction, distance):
                return tuple(value + vector * distance for value, vector in zip(point, direction))

            def rotate(direction, degrees):
                rad = math.radians(degrees)
                cos_a, sin_a = math.cos(rad), math.sin(rad)
                return (
                    direction[0] * cos_a - direction[1] * sin_a,
                    direction[0] * sin_a + direction[1] * cos_a,
                )

            def annotation(point, direction, value, font, distances, *, extra_angles=(25, -25, 50, -50, 90, -90, 180)):
                text = str(value)[:28]
                directions = [direction, *(rotate(direction, deg) for deg in extra_angles)]
                for idx, candidate_dir in enumerate(directions):
                    use_distances = distances if idx == 0 else distances[:2]
                    for distance in use_distances:
                        at = near(point, candidate_dir, distance)
                        left, top, right, bottom = draw.textbbox(at, text, font=font, anchor="mm")
                        bounds = (int(left) - 5, int(top) - 5, math.ceil(right) + 5, math.ceil(bottom) + 5)
                        if (
                            bounds[0] >= 0
                            and bounds[1] >= 0
                            and bounds[2] <= canvas.width
                            and bounds[3] <= canvas.height
                            and canvas.crop(bounds).getextrema()[0] >= 240
                        ):
                            label(at, text, face=font)
                            return
                label(near(point, direction, distances[0]), text, face=font, halo=True)

            def rays(angle):
                tokens = _parse_vertex_tokens(angle, points)
                if len(tokens) != 3:
                    raise ValueError(f"角标记须包含三个顶点：{angle}")
                a, b, c = (points[name] for name in tokens)
                u = unit(a[0] - b[0], a[1] - b[1])
                v = unit(c[0] - b[0], c[1] - b[1])
                return tokens, b, u, v, math.hypot(a[0] - b[0], a[1] - b[1]), math.hypot(c[0] - b[0], c[1] - b[1])

            def right_box(angle, *, explicit=True):
                tokens, b, left, right, len_u, len_v = rays(angle)
                if abs(left[0] * right[0] + left[1] * right[1]) > 0.015:
                    if explicit:
                        raise ValueError("直角标注与声明坐标不一致。")
                    return None
                if (left[0], left[1]) > (right[0], right[1]):
                    left, right = right, left
                box_size = max(14, min(32, int(round(min(len_u, len_v) * 0.14))))
                box_w = max(2, min(4, int(round(box_size * 0.14))))
                start, end = near(b, left, box_size), near(b, right, box_size)
                line((start, near(start, right, box_size), end), box_w)
                return (tokens[1], tuple(sorted((tokens[0], tokens[2]))))

            # Rule 1: ONLY draw explicitly declared right angles (never leak unproved right angles)
            marked_right = set()
            if spec.get("auto_right_angles"):
                for angle in automatic:
                    key = right_box(angle, explicit=False)
                    if key:
                        marked_right.add(key)

            requested_right = list(spec.get("right_angles", []))
            if spec.get("right_angle"):
                target_v = str(spec["right_angle"]).strip()
                if len(_parse_vertex_tokens(target_v, points)) == 3:
                    requested_right.append(target_v)
                else:
                    matched = [angle for angle in automatic if angle[1] == target_v]
                    if not matched:
                        raise ValueError("直角顶点不在图形顶点中。")
                    requested_right.append(matched[0])

            for angle in requested_right:
                tokens = _parse_vertex_tokens(angle, points)
                if len(tokens) == 1:
                    matched = [a for a in automatic if a[1] == tokens[0]]
                    if not matched:
                        raise ValueError("直角顶点不在图形顶点中。")
                    tokens = list(matched[0])
                key = (tokens[1], tuple(sorted((tokens[0], tokens[2]))))
                if key not in marked_right:
                    right_box(tokens, explicit=True)
                    marked_right.add(key)

            # Rule 3: grouped equal-length tick marks (known-only, geometrically verified)
            for group_idx, seg_list in _normalize_edge_groups(spec.get("equal_segments"), points):
                lengths = [math.hypot(points[u][0] - points[v][0], points[u][1] - points[v][1]) for u, v in seg_list]
                if len(lengths) >= 2:
                    max_l, min_l = max(lengths), min(lengths)
                    if max_l > 0 and (max_l - min_l) / max_l > 0.03:
                        raise ValueError("等长标记与声明坐标不一致。")
                tick_count = max(1, min(3, group_idx))
                tick_w = max(2, base_w - 2)
                for u, v in seg_list:
                    a, b = points[u], points[v]
                    seg_len = math.hypot(b[0] - a[0], b[1] - a[1])
                    ux, uy = unit(b[0] - a[0], b[1] - a[1])
                    nx, ny = -uy, ux
                    half_tick = max(8.0, min(14.0, seg_len * 0.055))
                    spacing = max(7.0, min(11.0, seg_len * 0.04))
                    mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
                    for k in range(tick_count):
                        shift = (k - (tick_count - 1) / 2.0) * spacing
                        cx_t, cy_t = mid[0] + ux * shift, mid[1] + uy * shift
                        line(((cx_t - nx * half_tick, cy_t - ny * half_tick),
                              (cx_t + nx * half_tick, cy_t + ny * half_tick)), tick_w)

            # Rule 3: grouped parallel chevron marks (known-only, geometrically verified)
            for group_idx, seg_list in _normalize_edge_groups(spec.get("parallel_segments"), points):
                ref_u = None
                chev_count = max(1, min(2, group_idx))
                chev_w = max(2, base_w - 2)
                for u, v in seg_list:
                    a, b = points[u], points[v]
                    seg_len = math.hypot(b[0] - a[0], b[1] - a[1])
                    ux, uy = unit(b[0] - a[0], b[1] - a[1])
                    if ref_u is None:
                        ref_u = (ux, uy)
                    else:
                        if abs(ref_u[0] * uy - ref_u[1] * ux) > 0.025:
                            raise ValueError("平行标记与声明坐标不一致。")
                        if ref_u[0] * ux + ref_u[1] * uy < 0:
                            ux, uy = -ux, -uy
                    nx, ny = -uy, ux
                    wing = max(9.0, min(14.0, seg_len * 0.06))
                    spacing = max(9.0, min(13.0, seg_len * 0.05))
                    mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
                    for k in range(chev_count):
                        shift = (k - (chev_count - 1) / 2.0) * spacing
                        tip = (mid[0] + ux * (shift + wing * 0.4), mid[1] + uy * (shift + wing * 0.4))
                        back1 = (tip[0] - ux * wing + nx * wing * 0.65, tip[1] - uy * wing + ny * wing * 0.65)
                        back2 = (tip[0] - ux * wing - nx * wing * 0.65, tip[1] - uy * wing - ny * wing * 0.65)
                        line((back1, tip, back2), chev_w)

            # Vertex labels
            for name, point in points.items():
                dx, dy = point[0] - center[0], point[1] - center[1]
                if abs(dx) < 1e-6 and abs(dy) < 1e-6:
                    direction = (-0.707, 0.707)
                    annotation(point, direction, name, vertex_font, (38, 52, 66))
                else:
                    direction = unit(dx, dy)
                    annotation(point, direction, name, vertex_font, (46, 60, 74))

            def interior_points_on_segment(u_name, v_name):
                a, b = points[u_name], points[v_name]
                vx, vy = b[0] - a[0], b[1] - a[1]
                seg_len_sq = vx * vx + vy * vy
                seg_len = math.sqrt(seg_len_sq)
                if seg_len <= 1e-6:
                    return []
                tol = max(6.0, 0.015 * seg_len)
                hits = []
                for p_name, pt in points.items():
                    if p_name in (u_name, v_name):
                        continue
                    t = ((pt[0] - a[0]) * vx + (pt[1] - a[1]) * vy) / seg_len_sq
                    if 0.05 < t < 0.95:
                        proj_x, proj_y = a[0] + t * vx, a[1] + t * vy
                        if math.hypot(pt[0] - proj_x, pt[1] - proj_y) <= tol:
                            hits.append(p_name)
                return hits

            def draw_dimension_annotation(a, b, normal, text):
                ux, uy = unit(b[0] - a[0], b[1] - a[1])
                nx, ny = normal
                dim_w = max(2, base_w - 3)
                # Pick cleanest outer offset distance
                chosen_off = 72.0
                for cand_off in (68.0, 88.0, 108.0):
                    mid_c = ((a[0] + b[0]) / 2.0 + nx * cand_off, (a[1] + b[1]) / 2.0 + ny * cand_off)
                    l_b, t_b, r_b, b_b = draw.textbbox(mid_c, text, font=measure_font, anchor="mm")
                    box = (int(l_b) - 6, int(t_b) - 6, math.ceil(r_b) + 6, math.ceil(b_b) + 6)
                    if (
                        box[0] >= 12
                        and box[1] >= 12
                        and box[2] <= canvas.width - 12
                        and box[3] <= canvas.height - 12
                        and canvas.crop(box).getextrema()[0] >= 240
                    ):
                        chosen_off = cand_off
                        break
                p1 = (a[0] + nx * chosen_off, a[1] + ny * chosen_off)
                p2 = (b[0] + nx * chosen_off, b[1] + ny * chosen_off)
                # Extension lines (with small gap from endpoints)
                ext_gap = 10.0
                ext_over = 10.0
                for base_pt in (a, b):
                    s_pt = (base_pt[0] + nx * ext_gap, base_pt[1] + ny * ext_gap)
                    e_pt = (base_pt[0] + nx * (chosen_off + ext_over), base_pt[1] + ny * (chosen_off + ext_over))
                    draw.line((s_pt, e_pt), fill=60, width=dim_w)
                # Dimension line
                draw.line((p1, p2), fill=0, width=dim_w)
                # Crisp arrowheads at both ends
                ah_len, ah_w = 14.0, 5.5
                draw.polygon(
                    [
                        p1,
                        (p1[0] + ux * ah_len + nx * ah_w, p1[1] + uy * ah_len + ny * ah_w),
                        (p1[0] + ux * ah_len - nx * ah_w, p1[1] + uy * ah_len - ny * ah_w),
                    ],
                    fill=0,
                )
                draw.polygon(
                    [
                        p2,
                        (p2[0] - ux * ah_len + nx * ah_w, p2[1] - uy * ah_len + ny * ah_w),
                        (p2[0] - ux * ah_len - nx * ah_w, p2[1] - uy * ah_len - ny * ah_w),
                    ],
                    fill=0,
                )
                mid_pt = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)
                label(mid_pt, text, face=measure_font, halo=True)

            # Rule 2: outer full-length dimension annotation when segment has midpoint/splitting point
            for mark in spec.get("edge_labels", []):
                toks = _parse_vertex_tokens(mark["edge"], points)
                if len(toks) != 2:
                    raise ValueError(f"边长标注端点有误：{mark['edge']}")
                u_name, v_name = toks
                a, b = points[u_name], points[v_name]
                middle = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
                normal = unit(a[1] - b[1], b[0] - a[0])
                side_dot = sum((v_c - c_c) * n_c for v_c, c_c, n_c in zip(middle, center, normal))
                if side_dot < -1e-6:
                    normal = (-normal[0], -normal[1])
                elif abs(side_dot) <= 1e-6:
                    # Segment passes through center (e.g. diameter): prefer side pointing down/right if free
                    if normal[1] < 0:
                        normal = (-normal[0], -normal[1])
                style = str(mark.get("style", "auto")).strip().lower()
                has_split = bool(interior_points_on_segment(u_name, v_name))
                if style == "dimension" or (style != "offset" and has_split):
                    draw_dimension_annotation(a, b, normal, str(mark["text"])[:28])
                else:
                    annotation(middle, normal, mark["text"], measure_font, (38, 56, 74, 94, -38, -56, -74))

            for mark in spec.get("angle_labels", []):
                angle, value = mark["angle"], str(mark["text"])
                tokens, b, u, v, _, _ = rays(angle)
                if value.strip() in {"90°", "90"}:
                    key = (tokens[1], tuple(sorted((tokens[0], tokens[2]))))
                    if key not in marked_right:
                        right_box(tokens, explicit=True)
                        marked_right.add(key)
                    continue
                bisector_x, bisector_y = u[0] + v[0], u[1] + v[1]
                if math.hypot(bisector_x, bisector_y) < 1e-6:
                    bisector = (-u[1], u[0])
                else:
                    bisector = unit(bisector_x, bisector_y)
                annotation(b, bisector, value, measure_font, (115, 95, 135, 155))
        else:
            raise ValueError("请选择数轴、函数、柱/折/扇形图、三角形、圆或四边形。")
    except (KeyError, TypeError, IndexError, SyntaxError, OverflowError, ImportError) as exc:
        raise ValueError(f"绘图参数有误：{exc}") from exc

    output = BytesIO()
    canvas.save(output, "PNG", dpi=(300, 300))
    return output.getvalue()
