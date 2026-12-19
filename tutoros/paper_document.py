"""A paper owns its question snapshots. Legacy layouts are projections, never inputs to generation."""
from tutoros.english_stock import stock_ref
from tutoros.session_prep import _ref
from tutoros.spec_exam import _DEFAULT_DIRECTIONS, _SECTION_QTYPE


def groups(rows):
    result = []
    for q in rows:
        pid = q.get("passage_id")
        if not pid or not result or result[-1]["passage_id"] != pid:
            result.append({"passage_id": pid, "passage_body": q.get("passage_body") or "", "questions": []})
        result[-1]["questions"].append(q)
    return result


def questions(material, chapter=None):
    for i, section in enumerate(material["paper"]["sections"]):
        if chapter is None or chapter == i:
            for group in section["groups"]:
                yield from group["questions"]


def skeleton(spec):
    return dict(title=spec["title"], kind="试卷", subject_id=spec["subject_id"], paper_mode=spec["paper_mode"],
                resolved_spec=spec, paper={"sections": [{"groups": []} for _ in spec["sections"]]},
                minutes=spec.get("minutes"), generation_errors=[], generating=True,
                enable_blind_review=False, reviews=[], warnings=[], selections=[])


def project(material):
    """Keep old Word and lesson readers compatible, without consulting the current subject defaults."""
    spec = material["resolved_spec"]
    english = spec["subject_id"] == "english"
    chapters, items, slots, targets = [], [], [], []
    total = 0
    for i, section in enumerate(spec["sections"]):
        kind = section["section_type"]
        rows = list(questions(material, i))
        score = section["score_each"]
        title = section["title"]
        if not english:
            slots.extend(section.get("slots", []))
            for q in rows:
                q["section"] = i
                items.append(q)
                total += q.get("points_value", score)
            continue
        total += sum(q.get("points_value", score) for q in rows)
        passages = [g for g in material["paper"]["sections"][i]["groups"] if g.get("passage_id")]
        label = kind if not any(t["id"] == kind for t in targets) else f"{kind}_{i+1}"
        block = dict(id=label, section_index=i, type="题库", title=title, qtypes=[_SECTION_QTYPE[kind]],
                     points=list(dict.fromkeys(p for q in rows for p in q.get("points", []))),
                     score_each=score, count=section["count"], actual_items=len(rows),
                     passage_count=len(passages), actual_passages=len(passages),
                     item_mode={"word_bank": "word_bank", "translation": "chinese_cue"}.get(kind, ""),
                     student_direction=section.get("student_direction") or _DEFAULT_DIRECTIONS[kind],
                     questions=[{**(stock_ref(q) if q.get("english_stock") else _ref(q)),
                                 **({"points_value":q["points_value"]} if "points_value" in q else {})}
                                for q in rows])
        if kind == "reading":
            block["reading_slots"] = [dict(passage_slot=j, passage_id=g["passage_id"], theme="",
                                            count=len(g["questions"]), actual_items=len(g["questions"]))
                                      for j, g in enumerate(passages)]
        chapters.append(dict(title=title, methods=[], blocks=[block]))
        targets.append({k: block[k] for k in ("id", "title", "qtypes", "count", "passage_count", "score_each")})
    material.update(scored_total=round(total, 2), total_score=round(total, 2))
    if english:
        from tutoros.exam_standard import ASSESSMENT_STANDARD_ID
        material.update(assessment_standard=ASSESSMENT_STANDARD_ID, chapters=chapters, exam_spec=dict(subject_id="english", paper_mode=spec["paper_mode"],
                                                         sections=targets))
    else:
        material.update(paper_kind="general", math_items=items, math_slots=slots,
                        spec={"sections":[dict(s, type=_SECTION_QTYPE[s["section_type"]]) for s in spec["sections"]]},
                        section_titles={str(i): s["title"] for i, s in enumerate(spec["sections"])})
    return material
