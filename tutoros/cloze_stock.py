"""Structure and student-facing surface of a complete stocked cloze passage."""
from collections import Counter
from itertools import groupby
import json
import re

from tutoros.module_export import PASSAGE_BLANK, split_passage_notes
from tutoros.session_prep import ordered_choice


def cloze_body(group):
    """Return the complete usable text, or empty text for a malformed source group."""
    if not group:
        return ""
    first = group[0]
    if not first.get("passage_id") or any(q["qtype"] != "cloze" or len(q["options"]) != 4
                                         or q.get("passage_id") != first["passage_id"] for q in group):
        return ""
    lines, _ = split_passage_notes(first.get("passage_body") or "")
    if lines and re.match(r"^阅读(?:下面|以下)?短文[，,]", lines[0]):
        lines = lines[1:]
    body = "\n".join(lines)
    numbers = [int(m[1] or m[2]) for m in PASSAGE_BLANK.finditer(body)]
    if (numbers != [q["no"] for q in group] or len(set(numbers)) != len(group)
            or "__" in PASSAGE_BLANK.sub("", body)):
        return ""
    # Permit blanks at the beginning of a sentence; reject answer sheets and numbered item lists.
    plain = PASSAGE_BLANK.sub("", body)
    if (len(re.findall(r"\b[A-Za-z]+(?:[-’'][A-Za-z]+)*\b", plain)) < len(group) * 7
            or len(re.findall(r"[A-Za-z][.!?](?=[\s'’\"”]|$)", plain)) < 2
            or any(not re.search(r"\b[A-Za-z]{2,}\b", PASSAGE_BLANK.sub("", line))
                   for line in lines if PASSAGE_BLANK.search(line))
            or sum(bool(re.match(r"(?:[（(]?\d+[.、)）]|[A-D][.、)）])\s", line.lstrip()))
                   and not PASSAGE_BLANK.match(line.lstrip()) for line in lines) >= len(group)):
        return ""
    return body


def cloze_student_surface(group, body):
    """Use the same blank relabelling Word applies, starting at one within this passage."""
    positions = {q["no"]: i for i, q in enumerate(group, 1)}
    text = PASSAGE_BLANK.sub(lambda m: f"({positions[int(m[1] or m[2])]}) ____", body)
    return [{**q, "stem": f"第{i}空", "passage_body": text} for i, q in enumerate(group, 1)], text


def balance_cloze_options(group):
    """Relabel equivalent options when a strong, mechanically exploitable key pattern is present."""
    if any(q.get("draft_local_revision") or q.get("cloze_variant_job_id") for q in group):
        return group
    keys = [q["answers"][0] for q in group]
    fixed = len(keys) >= 4 and len(set(keys)) == 1
    dominant = len(keys) >= 8 and 5 * max(Counter(keys).values()) >= 4 * len(keys)
    alternating = len(keys) >= 6 and keys[0] != keys[1] and keys == [keys[i % 2] for i in range(len(keys))]
    if not (fixed or dominant or alternating):
        return group
    from tutoros.free_revision import _OPTION_DEPENDENCE
    if any(q.get("option_order") or any(_OPTION_DEPENDENCE.search(opt) for opt in q["options"]) for q in group):
        return group
    # This order avoids both a simple repeating cycle and the original concentration.
    positions = (2, 0, 1, 3, 1, 2, 0, 3, 0, 1, 3, 2, 1, 0, 2)
    result = []
    for i, q in enumerate(group):
        old = "ABCD".index(q["answers"][0])
        order = [j for j in range(4) if j != old]
        order.insert(positions[i % len(positions)], old)
        result.append(ordered_choice(q, order))
    return result


def confirmed_cloze_variants(conn, groups):
    """Reuse complete, confirmed variants while their original bank versions remain drawable."""
    from tutoros.free_documents import material_refs
    from tutoros.free_prep import free_export_blocked
    from tutoros.session_prep import paper_question_view

    originals = {q["id"]: q for group in groups for q in group if q["qtype"] == "cloze"}
    if not originals:
        return {}
    variants = {}
    for row in conn.execute("""SELECT id, result FROM jobs WHERE kind='free_prep' AND status='done'
            AND json_extract(params,'$.archived_at') IS NULL
            AND json_extract(result,'$.confirmed_at') IS NOT NULL
            AND json_array_length(json_extract(result,'$.material.local_repairs')) > 0 ORDER BY id DESC"""):
        material = json.loads(row["result"])["material"]
        if free_export_blocked(material):
            continue
        receipts = material["local_repairs"]
        eligible = [ref for ref in material_refs(material) if ref["id"] in originals]
        for passage, items in groupby(eligible, key=lambda ref: originals[ref["id"]]["passage_id"]):
            refs = list(items)
            if not passage or passage in variants or not any(ref.get("cloze_revision") for ref in refs):
                continue
            if any(ref["revision"] != originals[ref["id"]]["revision"] for ref in refs):
                continue
            reference_ids = {ref["id"] for ref in refs}
            relevant = [r for r in receipts if r["id"] in reference_ids]
            group = [paper_question_view(originals[ref["id"]], {**ref, "cloze_variant_job_id": row["id"]})
                     for ref in refs]
            body = group[0].get("passage_body")
            if not cloze_body(group) or any(q.get("passage_body") != body for q in group):
                continue
            for ref in refs:
                for key, value in ref.get("cloze_revision", {}).items():
                    if not any(r["after"].get(key) == value and (
                            key == "passage_body" or r["id"] == ref["id"])
                            and len(set(r["models"]) & set(r["blind"].get(str(ref["id"]), {}))) >= 2
                            for r in relevant):
                        break
                else:
                    continue
                break
            else:
                variants[passage] = group
    return variants
