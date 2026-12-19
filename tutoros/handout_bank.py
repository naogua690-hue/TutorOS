"""从已保存讲义抽取可独立使用的公开练习，个人错词、教师话术不入库。"""
import re

from tutoros.questions import fingerprint, save_questions_in_transaction, validate_question


def drill_groups(drills):
    def fill(item, stem, point):
        return dict(qtype="fill", no=item["no"], stem=stem, answers=[item["answer"]],
                    points=[point], explanation=item["explanation"])

    box = drills["vocab_usage_a"]
    body = "词框：" + " | ".join(box["word_bank"]) + "\n" + "\n".join(
        re.sub(r"_{2,}", f"({q['no']}) ____", q["sentence"], count=1) for q in box["questions"])
    yield "vocab_usage_a", body, [fill(q, q["sentence"], "Q03.2") for q in box["questions"]]
    for q in drills["vocab_usage_b"]:
        stem = q["sentence"]
        if q["hint"] not in stem:
            stem += f"（{q['hint']}）"
        yield "vocab_usage_b", "", [fill(q, stem, "Q03.1")]
    grammar = drills["grammar_fill"]
    body = grammar["passage_with_blanks"]
    questions = []
    for q in grammar["answers"]:
        cue = re.search(r"\("+str(q["no"])+r"\)\s*_{2,}\s*[（(][a-z]", body, re.I)
        questions.append(fill(q, f"第{q['no']}空：____", "Q02.1" if cue else "Q02.2"))
    yield "grammar_fill", body, questions
    micro = drills["reading_or_cloze_micro"]
    kind = {"阅读":"reading", "完形":"cloze", "连词成句":"choice"}[micro["type"]]
    rows = []
    for q in micro["questions"]:
        point = {"cloze":"Q01.1", "reading":"R01.1", "choice":"G01.1"}[kind]
        rows.append(dict(qtype=kind, no=q["no"], stem=q["q"], options=q["options"], answers=[q["answer"]],
                         explanation=q["explanation"], points=[point]))
    yield "reading_or_cloze_micro", micro["content"], rows


def collect_handout(conn, plan_id, revision, body, generation_model=None):
    drills = body["student_handout"]["part3_wenzhou_drills"]
    names = [r[0] for r in conn.execute("SELECT name FROM students") if r[0]]
    counts = {"added": 0, "duplicate": 0, "held": 0}
    for part, passage, rows in drill_groups(drills):
        text = passage + " ".join(str(q) for q in rows)
        if (len(passage) > 30000 or any(len(q["explanation"]) > 3000 for q in rows)
                or any(n in text for n in names) or re.search(r"Student_[AB]\b", text, re.I)):
            counts["held"] += len(rows)
            continue
        try:
            rows = [validate_question(q) for q in rows]
        except ValueError:
            counts["held"] += len(rows)
            continue
        keys = [fingerprint(q, passage) for q in rows]
        found = [conn.execute("SELECT passage_id FROM questions WHERE fingerprint=?", (key,)).fetchone() for key in keys]
        if any(found) or len(set(keys)) != len(keys):
            if all(found) and len({row[0] for row in found}) == 1:
                counts["duplicate"] += len(rows)
            else:
                counts["held"] += len(rows)
            continue
        saved = save_questions_in_transaction(conn, rows, source_kind="ai_original" if generation_model else "workbook",
            passage={"kind": rows[0]["qtype"], "body": passage} if passage else None,
            require_complete=True, verify_info={"origin": "lesson_handout", "plan_id": plan_id,
            "plan_revision": revision, "part": part, "points_provisional": True,
            **({"generation_model": generation_model} if generation_model else {})})
        counts["added"] += saved["added"]
    return counts
