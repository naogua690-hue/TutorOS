"""Offline A/B audit for explicitly selected inventory. Run with python -m tutoros.bank_audit."""
import argparse
import json
from pathlib import Path

from tutoros.ai_task import run_json_task
from tutoros.database import connection
from tutoros.exam_standard import bank_item_problems, item_gives_grammar_away
from tutoros.module_export import PASSAGE_BLANK
from tutoros.prompts.objective_review import rendered_objective_surface
from tutoros.qgen import SOLVABLE, answers_match
from tutoros.questions import read_question
from tutoros.teaching_methods import skill_prompt, stage_context
from tutoros.word_bank import bank_words, scoring_view


def structural_defect(items, expected=None):
    body = items[0].get("passage_body") or ""
    if expected is not None and len(items) != expected:
        return f"题组应有 {expected} 题，实有 {len(items)} 题。"
    if any(bank_item_problems(q) or item_gives_grammar_away(q["stem"]) for q in items):
        return "缺少有效题面、材料或答案，或学生题面已提示答案。"
    slots = [int(m[1] or m[2]) for m in PASSAGE_BLANK.finditer(body)]
    if all(q["qtype"] == "task" for q in items):
        # A question after the shared text has no corresponding blank in it.
        expected_slots = [q["no"] for q in items if PASSAGE_BLANK.search(q["stem"])]
    else:
        expected_slots = [q["no"] for q in items] if slots else []
    if slots != expected_slots or len(slots) != len(set(slots)):
        return "语篇空位与题号未对齐。"
    if bank_words(body) and any(q.get("word_bank_pending") or q["answers"] != old["answers"]
                                for old, q in zip(items, scoring_view(items))):
        return "词框答案无法组成每词限一次的完整分配。"
    return ""


def set_bank_audit(conn, item, grade, evidence):
    row = conn.execute("SELECT revision,verify_info FROM questions WHERE id=?", (item["id"],)).fetchone()
    if not row or row["revision"] != item["revision"]:
        raise ValueError(f"题 #{item['id']} 在核对后已更新，请重审。")
    proof = json.loads(row["verify_info"] or "{}")
    proof["bank_audit"] = {"grade": grade, "evidence": evidence}
    conn.execute("UPDATE questions SET verify_info=? WHERE id=?", (json.dumps(proof, ensure_ascii=False), item["id"]))


def audit_inventory(db_path, client, ids, *, expected=None, apply=False):
    with connection(db_path) as conn:
        groups = {}
        for ident in dict.fromkeys(ids):
            item = read_question(conn, ident)
            if item is None or item["archived"] or (item.get("verify_info") or {}).get("paper_scope"):
                raise ValueError(f"题 #{ident} 不是当前在用的题库题。")
            if pid := item.get("passage_id"):
                key = ("passage", pid)
                if key not in groups:
                    groups[key] = [read_question(conn, r[0]) for r in conn.execute(
                        "SELECT id FROM questions WHERE passage_id=? AND archived=0 ORDER BY no,id", (pid,))]
            else:
                groups["question", ident] = [item]
    results = []
    for items in groups.values():
        reason = structural_defect(items, expected if items[0].get("passage_id") else None)
        problems = {q["id"]: reason for q in items} if reason else {}
        if not problems:
            ids_here = {str(q["id"]) for q in items}
            def decode(data):
                if not isinstance(data, dict) or not isinstance(data.get("defects"), dict):
                    raise ValueError("离线审库需要 defects 对象。")
                answers = data.get("answers") or {}
                if any(str(q["id"]) not in answers for q in items if q["qtype"] in SOLVABLE):
                    raise ValueError("离线审库缺少客观题独立作答。")
                return {int(ident): detail for ident, detail in data["defects"].items()
                        if ident in ids_here and isinstance(detail, str) and detail.strip()}, answers
            surfaces = [rendered_objective_surface(q) for q in items]
            packet = {"题面": [{key: q[key] for key in ("id", "qtype", "stem", "options", "passage_body")}
                               for q in surfaces]}
            problems, answers = run_json_task(client, model=client.settings.review_model, purpose="bank_audit", max_repairs=0,
                messages=[{"role": "system", "content": "只根据学生面先独立做题。只有"
                           "多项均自然成立的单选、实际泄答或缺材料才列缺陷。"
                           "说明原句及能成立的反例。可接受的填空异形和措辞建议不列。"
                           '只返回 JSON {answers:{题号:["首选答案"]},defects:{题号:具体证据}}；无缺陷则为空。'
                           + skill_prompt(stage_context(db_path, "verify"))},
                          {"role": "user", "content": json.dumps(packet, ensure_ascii=False)}], validate=decode).data
            for item in items:
                ident = item["id"]
                if item["qtype"] in ("choice", "cloze", "reading") and not answers_match(item, answers[str(ident)]):
                    problems.setdefault(ident, f"独立首答 {answers[str(ident)]} 与教师键 {item['answers']} 冲突。")
        if problems and items[0].get("passage_id"):
            # A grouped item is available only as the complete set.
            reason = "；".join(dict.fromkeys(problems.values()))
            problems = {q["id"]: reason for q in items}
        results.extend((q, "B" if q["id"] in problems else "A", problems.get(q["id"], "通过结构和离线核验"))
                       for q in items)
    if apply:
        with connection(db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for item, grade, evidence in results:
                set_bank_audit(conn, item, grade, evidence)
    return [{"id": item["id"], "grade": grade, "evidence": evidence} for item, grade, evidence in results]


if __name__ == "__main__":
    from tutoros.library_jobs import _client
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("ids", type=int, nargs="+")
    parser.add_argument("--expected", type=int, help="指定语篇应有的小题数")
    parser.add_argument("--apply", action="store_true", help="把审库等级写入所选数据库")
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("数据库不存在")
    print(json.dumps(audit_inventory(args.database, _client(args.database), args.ids,
                                     expected=args.expected, apply=args.apply), ensure_ascii=False, indent=2))
