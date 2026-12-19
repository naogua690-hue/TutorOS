"""Apply teacher-selected order and marks to a copy of the saved paper."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from itertools import groupby

from tutoros.free_slot_swap import slots


def _number(value):
    return int(value) if value == int(value) else float(value)


def _scale_step_points(points_list, old, new):
    """Scale step points to clean 0.5 (preferring integer) increments summing to new."""
    raw = [p * new / old for p in points_list]
    if new * 2 != int(new * 2):
        values = [r.quantize(Decimal(".0001"), rounding=ROUND_HALF_UP) for r in raw]
        values[values.index(max(values))] += new - sum(values)
        return values
    unit = Decimal("1") if new == int(new) and int(new) >= len(points_list) else Decimal("0.5")
    scaled_units = [r / unit for r in raw]
    floored = [int(u) for u in scaled_units]
    rem = int(new / unit) - sum(floored)
    if rem > 0:
        order = sorted(range(len(raw)), key=lambda i: (scaled_units[i] - floored[i], raw[i]), reverse=True)
        for i in order[:rem]:
            floored[i] += 1
    elif rem < 0:
        order = sorted(range(len(raw)), key=lambda i: (scaled_units[i] - floored[i], raw[i]))
        for i in order[:-rem]:
            if floored[i] > 0:
                floored[i] -= 1
    return [Decimal(f) * unit for f in floored]


def _scale_math(item, value):
    """Align the paper copy only. A slot score is not evidence of the bank's original score."""
    new = Decimal(str(value))
    payload = item["payload"] = item.get("payload") or {}
    rubric = payload.get("rubric") or {}
    parts = payload.get("subparts") or []
    item["points_value"] = _number(new)
    if not rubric and not any(p.get("points") is not None for p in parts):
        return

    def positive(n):
        if type(n) not in (int, float) or not 0 < n <= 10000:
            raise ValueError
        return Decimal(str(n))

    try:
        old = positive(payload.get("points_value", rubric.get("max_points")))
        groups = []
        if rubric:
            if positive(rubric.get("max_points", _number(old))) != old or not rubric.get("methods"):
                raise ValueError
            for method in rubric["methods"]:
                steps = method["steps"]
                if not all(isinstance(s.get("criterion"), str) and s["criterion"].strip() for s in steps):
                    raise ValueError
                groups.append(steps)
        if any(p.get("points") is not None for p in parts):
            groups.append(parts)
        for rows in groups:
            if sum(positive(row["points"]) for row in rows) != old:
                raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        payload.pop("rubric", None)
        for p in parts:
            p.pop("points", None)
        payload["score_warning"] = "原分缺失或评分分值冲突，已隐藏分步评分，请核对。"
        return
    for rows in groups:
        values = _scale_step_points([positive(row["points"]) for row in rows], old, new)
        for row, points in zip(rows, values):
            row["points"] = _number(points)
    payload["points_value"] = _number(new)
    if rubric:
        rubric["max_points"] = _number(new)


def adjusted(original, order, scores, by_id=None):
    material = deepcopy(original)
    if "math_items" in material:
        items = {str(q.get("no", i)): q for i, q in enumerate(material["math_items"], 1)}
        groups = {k: 1 for k in items}
    else:
        groups = {s.id: len(s.items) for s in slots(material, by_id)}
    if len(order) != len(groups) or set(order) != set(groups):
        raise ValueError("题目目录已变化，请重新打开这份备课。")
    valid = {f"{key}/{i}" for key, count in groups.items() for i in range(count)}
    if scores.keys() - valid:
        raise ValueError("分值与当前题目不对应。")
    if "math_items" in material:
        material["math_items"] = []
        for i, key in enumerate(order, 1):
            q = items[key]
            if key + "/0" in scores:
                _scale_math(q, scores[key + "/0"])
            q["no"] = i
            material["math_items"].append(q)
        material["total_score"] = _number(sum(Decimal(str(q["points_value"])) for q in items.values()))
        return material

    # Keep non-question teaching blocks in place. Carry each moved passage,
    # its directions and source heading together, even across chapters.
    entries = {}
    positions = []
    for ci, chapter in enumerate(material["chapters"]):
        for bi, block in enumerate(chapter["blocks"]):
            source = (ci, bi)
            if block["type"] == "题库" and block.get("questions"):
                idx = 0
                while idx < len(block["questions"]):
                    key = f"{ci}:{bi}:{idx}"
                    count = groups.get(key, 0)
                    if not count:
                        raise ValueError("原稿中有不可用的题目版本，请刷新后核对。")
                    refs = block["questions"][idx:idx+count]
                    for j, ref in enumerate(refs):
                        if f"{key}/{j}" in scores:
                            ref["points_value"] = scores[f"{key}/{j}"]
                    entries[key] = source, refs
                    positions.append(key)
                    idx += count
            elif (key := f"{ci}:{bi}:-1") in groups:
                entries[key] = source, None
                positions.append(key)
            else:
                positions.append((source, None))
    ordered = iter(order)
    pieces = [entries[next(ordered)] if isinstance(pos, str) else pos for pos in positions]
    chapters = []
    for ci, chapter_parts in groupby(pieces, key=lambda pair: pair[0][0]):
        original_chapter = material["chapters"][ci]
        blocks = []
        for bi, block_parts in groupby(chapter_parts, key=lambda pair: pair[0][1]):
            block = dict(original_chapter["blocks"][bi])
            parts = [part for _, part in block_parts if part is not None]
            if parts:
                refs = [ref for part in parts for ref in part]
                if len(refs) != len(block["questions"]):
                    block["count"] = len(refs)
                    if block.get("passage_count"):
                        block["passage_count"] = block["actual_passages"] = len(parts)
                block["questions"] = refs
            blocks.append(block)
        chapters.append({**original_chapter, "blocks": blocks})
    material["chapters"] = chapters
    from tutoros.free_student_paper import actual_score
    if scores or "total_score" in material or "scored_total" in material:
        material["total_score"] = material["scored_total"] = actual_score(material)
    return material


def printed_english(material, by_id):
    layout = material["print_layout"]
    # Session Word downloads can append a chapter of unscored retest questions.
    order = list(layout["order"])
    known = set(order)
    order.extend(s.id for s in slots(material, by_id) if s.id not in known)
    return adjusted(material, order, layout["scores"], by_id)
