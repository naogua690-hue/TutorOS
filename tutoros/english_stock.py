"""英语卷按整组抽题，不改变原题的可信等级。"""
import re

from tutoros.database import connection
from tutoros.questions import iter_questions
from tutoros.session_prep import _history, _ref


def eligible(q):
    return (not q["archived"] and (q.get("verify_info") or {}).get("origin") != "paper_candidate"
            and (q["trust"] in ("printed", "teacher", "ai_verified")
                 or (q["trust"] == "unverified" and q["source_kind"] == "ai_original"))
            and bool(q["answers"]) and bool(q["stem"].strip()))


def stock_ref(q):
    return {**_ref(q), "english_stock": True}


FILL_DIRECTIONS = {
    "cue_word": "用括号内所给词的适当形式填空。",
    "chinese_complete": "根据中文提示补全句子。",
    "choice_pair": "从每题给出的词中选择合适的词填空。",
    "no_cue": "根据上下文填空，不给提示词。",
}


def fill_form(stem):
    from tutoros.free_student_paper import has_given_word
    if re.search(r"从[^。！？\n]{1,60}(?:选择|选出|选一)|[（(][a-z]+\s*[/、,，]\s*[a-z]+[）)]", stem, re.I):
        return "choice_pair"
    if re.search(r"(?:根据|按)(?:所给)?(?:中文|汉语)", stem):
        return "chinese_complete"
    if has_given_word(stem) or re.search(r"括号(?:内|中).*?填空", stem):
        return "cue_word"
    if re.search(r"_{2,}\s*[（(][一-龥]+[）)]", stem):
        return "chinese_complete"
    return "no_cue"


def requested_form(brief):
    from tutoros.free_prep import _asks_no_cue
    if _asks_no_cue(brief):
        return "no_cue"
    if re.search(r"中文|汉语|补全句子", brief):
        return "chinese_complete"
    if re.search(r"二选一|选词填空", brief):
        return "choice_pair"
    if re.search(r"给词|词根|括号|辨析", brief):
        return "cue_word"
    return None


def inventory(db, students, brief, vocab, points, *, specialty=False, spec=None):
    from tutoros.free_prep import _outline_points
    from tutoros.exam_standard import item_gives_grammar_away
    seen, _ = _history(db, students)
    grade = re.search(r"([七八九789])(?:年级|上|下)", brief)
    year = grade[1].translate(str.maketrans("789", "七八九")) if grade else ""
    with connection(db) as conn:
        from backend.app.services.cpsat_solver import paper_scope_exclusions
        blocked = paper_scope_exclusions(conn, spec or {"subject_id": "english", "grade": year})
        grouped = set()
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='question_metadata'").fetchone():
            grouped = {r[0] for r in conn.execute("""SELECT question_id FROM question_metadata
                WHERE unit_group_id IN (SELECT unit_group_id FROM question_metadata
                    WHERE unit_group_id IS NOT NULL AND unit_group_id != '' GROUP BY unit_group_id HAVING count(*)>1)""")}
        grades = dict(conn.execute("SELECT id,grade FROM materials"))
        incomplete = {r[0] for r in conn.execute("SELECT id FROM materials WHERE status='incomplete'")}
        broken = {r[0] for r in conn.execute("""SELECT p.id FROM passages p JOIN materials m
            ON p.material_id=m.id WHERE m.status='incomplete'""")}
    # Section names describe the paper, not a knowledge constraint on every item.
    focus = brief
    for label in (spec or {}).get("section_labels", []):
        focus = focus.replace(label, " ", 1)
    focus = re.sub(r"(?:单项|单)?选择题|单选题|填空题|阅读理解|完形填空|任务型阅读|选词填空|语法填空|段落翻译|书面表达", " ", focus)
    words = {w["en"].lower() for w in vocab["words"] if len(w["en"]) > 2}
    words.update(re.findall(r"[a-z]{3,}", focus.lower()))
    targets = {k for k, name in points.items() if k in focus or name and name in focus}
    targets.update(k for k in _outline_points(focus, {}, []) if "." in k)
    keywords = {token for k in targets for token in re.findall(r"[一-龥]{2,}", points.get(k, "")) if token in focus}
    topic = (spec or {}).get("topic", "").lower()
    if specialty and not targets:
        # 纯题量要求没有主题，不额外筛题。具体主题必须在题面或选项中有依据。
        focus = re.sub(r"请生成独立作答的试卷|[七八九789]年级(?:上册|下册|上|下)?|上册|下册|[一二三四五六七八九十\d]+(?:道|小题|题|篇|空)|"
                       r"每(?:道|小)?题\s*[\d.一二三四五六七八九十]+\s*分|期中|期末|复习卷?|只用题库|只用|题库|测验|练习卷?|小测|综合卷?|独立|专项|练习|(?:单项|单)?选择题?|单选题?|填空题?|出题|英语|试卷|请出|只出|给词|无提示|每空一词", " ", focus)
        keywords.update(re.findall(r"[一-龥]{2,}", focus))
        if topic:
            keywords = {topic}
    contrast = "辨析" in brief
    groups = {}
    for q in iter_questions(db, subject_id="english", include_archived=True):
        key = ("p", q["passage_id"]) if q["passage_id"] else ("q", q["id"])
        groups.setdefault(key, []).append(q)
    pool = []
    for group in groups.values():
        q = group[0]
        pid, kind = q["passage_id"], q["qtype"]
        if any(not eligible(x) or x["id"] in seen or x["material_id"] in incomplete
               or x["qtype"] != kind for x in group):
            continue
        known_grade = str(grades.get(q["material_id"]) or "").translate(str.maketrans("789", "七八九"))
        if any(x["id"] in blocked for x in group):
            continue
        if pid:
            group.sort(key=lambda x: (x["no"] is None, x["no"], x["id"]))
            if (pid in broken or not (q["passage_body"] or "").strip()
                    or kind not in ("reading", "cloze", "task", "fill")
                    or (kind == "fill" and (not spec or q.get("passage_kind") not in ("grammar", "word_bank", "translation")))
                    or [x["no"] for x in group] != list(range(1, len(group)+1))):
                continue
        elif kind not in ("choice", "fill", "solution", "writing") or q["id"] in grouped:
            continue
        if not pid and contrast:
            lead = re.split(r"[。！？：:\n]", q["stem"], maxsplit=1)[0]
            if item_gives_grammar_away(q["stem"]) or re.search(
                    r"(?:用|填|改为|变为)[^。！？]{0,35}(?:形容词|副词|比较级|最高级|现在时|过去时|完成时|进行时)(?:形式|填空|作答|完成)", lead):
                continue
        text = " ".join([q["passage_body"] or ""] + [" ".join([x["stem"], *x.get("options", [])]) for x in group]).lower()
        if topic and topic not in text:
            continue
        hits = len(words.intersection(re.findall(r"[a-z]+", text)))
        # Teacher-entered items can describe their concept in the explanation without a catalog tag.
        notes = " ".join(x.get("explanation") or "" for x in group)
        matched = any(targets.intersection(x["points"]) for x in group) or any(
            points.get(k) and points[k] in notes for k in targets)
        if not matched and any(token in notes for token in keywords):
            matched = True
        if not topic and not pid and (targets or specialty and (keywords or words)) and not matched and not hits and not any(token in text for token in keywords):
            continue
        rank = (any(x["trust"] == "unverified" for x in group), -int(matched), -hits,
                -int(bool(year and known_grade.startswith(year))))
        pool.append((rank, group))
    return [g for _, g in sorted(pool, key=lambda pair: pair[0])]


def _stem_signature(text):
    cleaned = re.sub(r"\[\[?\d+\]?\]|\([^)]{1,30}\)|（[^）]{1,30}）|_{2,}", " ", text or "")
    tokens = re.findall(r"[a-z]+", cleaned.casefold())
    return " ".join(tokens), frozenset(tokens)


def _is_duplicate_stem(identity, used):
    if identity in used:
        return True
    sig, tokens = _stem_signature(identity)
    if not sig or len(tokens) < 5:
        return False
    if ("sig", sig) in used:
        return True
    for entry in used:
        if isinstance(entry, tuple) and entry[0] == "tokens":
            other = entry[1]
            union = len(tokens | other)
            if union and len(tokens & other) / union >= 0.72:
                return True
    return False


def take(pool, kind, size, used, *, exact=False, form=None):
    for group in pool:
        q = group[0]
        if q["qtype"] != kind or len(group) > size or (exact and len(group) != size):
            continue
        if form and fill_form(q["stem"]) != form:
            continue
        identity = (q["passage_body"] or q["stem"]).strip().casefold()
        if any(x["id"] in used for x in group) or _is_duplicate_stem(identity, used):
            continue
        used.add(identity)
        if not q.get("passage_body"):
            sig, tokens = _stem_signature(identity)
            if sig:
                used.add(("sig", sig))
            if len(tokens) >= 4:
                used.add(("tokens", tokens))
        used.update(x["id"] for x in group)
        return group
    return []
