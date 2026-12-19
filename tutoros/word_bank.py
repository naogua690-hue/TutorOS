"""按语篇词框的一次使用约束，生成教师端的整组评分参考。"""
import re


def uses_word_bank(block):
    return block.get("item_mode") == "word_bank" if "item_mode" in block else block.get("id") == "vocab_b"


def bank_words(body, *, preserve_case=False):
    lines = re.findall(r"^[ \t]*(?:词框|Word bank)[ \t]*[:：][ \t]*(.+)$", body, re.I | re.M)
    words = [word.strip() for word in lines[0].split("|")] if len(lines) == 1 else []
    return words if preserve_case else [word.casefold() for word in words]


def _regular_forms(base):
    """只识别历史评分键中已有的写法，不据词尾创造新的可接受答案。"""
    forms = {base, base + "s", base + "es"}
    for ending in ("ed", "ing", "er", "est"):
        forms.add(base + ending)
        if base.endswith("e"):
            forms.add(base[:-1] + ending)
        if re.search(r"[^aeiou][aeiou][bcdfghjklmnpqrstvwz]$", base):
            forms.add(base + base[-1] + ending)
    if re.search(r"[^aeiou]y$", base):
        forms.update(base[:-1] + tail for tail in ("ies", "ied", "ier", "iest"))
    return forms


def _fits_group(choices, fixed_slot, fixed_root):
    """将一道题固定到一个词框项，检查其他题还能否各分得一个不同词。"""
    taken = {fixed_root: fixed_slot}

    def assign(slot, seen):
        for root in choices[slot]:
            if root in seen:
                continue
            seen.add(root)
            owner = taken.get(root)
            if owner is None or (owner != fixed_slot and assign(owner, seen)):
                taken[root] = slot
                return True
        return False

    return all(assign(slot, set()) for slot in range(len(choices)) if slot != fixed_slot)


def scoring_view(items):
    if not items or not all(items) or len({q.get("passage_id") for q in items}) != 1:
        return items
    words = bank_words(items[0].get("passage_body") or "")
    candidates = []
    forms = {word: _regular_forms(word) for word in words if word}
    for q in items:
        provided = q.get("answer_roots") or (q.get("verify_info") or {}).get("answer_roots") or {}
        candidates.append({answer: ({provided[answer]} if provided.get(answer) in forms else
            {root for root, inflections in forms.items() if answer.casefold() in inflections})
            for answer in q["answers"]})
    choices = [set().union(*row.values()) for row in candidates]
    feasible = [{w for w in roots if _fits_group(choices, slot, w)} for slot, roots in enumerate(choices)]
    if len(forms) < len(items) or not all(feasible):
        return [q if _teacher_key(q) else {**q, "answers": ["待核准"], "word_bank_pending": q["answers"],
            "explanation": "原稿备选尚未形成可核对的整组分配，请对照原文核准词形，每个词框项限用一次。"} for q in items]

    result = []
    for q, row, possible in zip(items, candidates, feasible):
        unknown = [a for a, roots in row.items() if not roots]
        answers = [a for a, roots in row.items() if roots & possible or (_teacher_key(q) and not roots)]
        explanation = q["explanation"]
        if len(answers) < len(q["answers"]):
            # 原解析可能明示已剔除的同义词也得分。原稿和手改表保留原文。
            explanation = ""
        roots = " / ".join(w for w in words if w in possible)
        note = f"词框原词：{roots}。"
        result.append({**q, "answers": answers, "explanation": note + explanation,
                       "word_bank_pending": [] if _teacher_key(q) else unknown})
    return result


def _teacher_key(q):
    return bool({"answers", "answer_roots"} & (q.get("manual_edit") or {}).keys())
