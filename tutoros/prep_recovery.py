"""Curated original alternatives for narrowly matching junior-English requests."""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path

from tutoros.free_student_paper import has_given_word
from tutoros.questions import near_duplicate, validate_question


@lru_cache(maxsize=1)
def _resources():
    path = Path(__file__).with_name("resources") / "prep_recovery.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _group(raw):
    body = raw.get("body", "")
    questions = [
        {**validate_question({**q, "no": n if body else None}), "id": n, "passage_body": body}
        for n, q in enumerate(raw["rows"], 1)
    ]
    return questions, body


def exam_reserve(section, count, prior, *, alternate=False):
    """Return complete local candidates. The caller still validates and independently reviews them."""
    key = "alternate" if alternate else "standard"
    previous_bodies = {q["passage_body"] for q in prior if q.get("passage_body")}
    previous_stems = {q["stem"] for q in prior if not q.get("passage_body")}
    candidates = []
    candidates_by_section = (_resources().get("themed_exam", {}).get(section["theme"], {})
                             if section.get("theme") else _resources()["exam"][key])
    for candidate in candidates_by_section.get(section["id"], []):
        rows, body = _group(candidate)
        if section["id"] == "vocab_a" and count == 1 and not body:
            candidates.extend(([row], "") for row in rows if row["qtype"] in section["qtypes"]
                              and set(row["points"]) <= set(section["points"])
                              and not any(near_duplicate(row["stem"], old) for old in previous_stems))
            continue
        if len(rows) != count or any(
                q["qtype"] not in section["qtypes"] or not set(q["points"]) <= set(section["points"]) for q in rows):
            continue
        if body and any(near_duplicate(body, old) for old in previous_bodies):
            continue
        if not body and any(near_duplicate(q["stem"], old) for q in rows for old in previous_stems):
            continue
        candidates.append((rows, body))
    return candidates


def practice_writing_reserve(topic):
    """Return an authored task for the exact topic and hand it to the usual review."""
    writing = _resources()["writing"].get(topic)
    return deepcopy(writing) if writing else None


def practice_reserve(block, count, prior):
    """Offer same-scope candidates. Count complete texts separately from single items."""
    topic = block.get("writing_topic", "")
    if block.get("mixed_tenses"):
        groups = _resources()["practice"]["mixed"].get(topic, [])
    elif not block.get("passage_count") and not block.get("exam_action"):
        if theme := block.get("standalone_theme"):
            groups = _resources()["practice"].get("themed_standalone", {}).get(theme, [])
        else:
            groups = _resources()["practice"]["standalone"]
    else:
        return []
    if block.get("unhinted") or block.get("completion"):
        return []
    scope = set(block["points"])
    old_bodies = {q["passage_body"] for q in prior if q.get("passage_body")}
    old_stems = [q["stem"] for q in prior if not q.get("passage_body")]
    candidates = []
    for raw in groups:
        questions, body = _group(raw)
        rows = []
        if body and (len(questions) != count or any(near_duplicate(body, old) for old in old_bodies)):
            continue
        for q in questions:
            tags = set(q["points"])
            if q["qtype"] not in block["qtypes"] or not scope.intersection(tags | {tag.split(".")[0] for tag in tags}):
                continue
            if block.get("levels") and q["difficulty"] not in block["levels"]:
                continue
            if block.get("given_words_only") and not has_given_word(q["stem"]):
                continue
            if block.get("terms") and not any(term.casefold() in (body or q["stem"]).casefold() for term in block["terms"]):
                continue
            if body or not any(near_duplicate(q["stem"], old) for old in old_stems):
                rows.append(q)
        if body and len(rows) == len(questions):
            candidates.append((rows, body))
        elif not body and rows:
            candidates.append((rows[:count], ""))
    return candidates
