"""Version-checked replacement of one independent math slot; keep all other bytes."""
import json

from tutoros.database import connection
from tutoros.free_prep import encode
from tutoros.free_slot_swap import _edit_json, _paper, version_digest
from tutoros.library_jobs import _client
from tutoros.jobs import ExamBudget, enqueue, register
from tutoros.math_exam import _draft, _slot, swap_item
from tutoros.math_sources import locked_variant, materialize_figure
from tutoros.students import timestamp
from tutoros.subjects import MATH


def queue_math_repair(db_path, paper, raw):
    with connection(db_path) as conn:
        _, params, _ = _paper(conn, paper, version_digest(raw), None, subject_id=MATH)
    return enqueue(db_path, "math_fill_missing",
                   {"paper_id": paper, "version": version_digest(raw), "subject_id": MATH,
                    "students": params.get("students", [])},
                   dedupe_key=f"math:fill:{paper}:{version_digest(raw)}", reuse_completed=True)


@register("math_fill_missing")
def repair_math_exam(db_path, params, progress):
    from tutoros.free_prep import _redactions
    from tutoros.prep import replace_text

    paper = params["paper_id"]
    with connection(db_path) as conn:
        raw, original, _ = _paper(conn, paper, params["version"], None, subject_id=MATH)
    result = json.loads(raw)
    material = result["material"]
    if "paper" in material:
        from tutoros.paper_document import questions
        from tutoros.paper_draft import revise
        for i, spec in enumerate(material["resolved_spec"]["sections"]):
            if sum(1 for _ in questions(material, i)) < spec["count"]:
                child = revise(db_path, paper, raw, MATH, "fill", i, 0, {})
                return {"summary": "已补入" + spec["title"], "paper_id": paper, "child_id": child}
        raise ValueError("当前卷稿没有缺题。")
    items = {item["no"]: item for item in material["math_items"]}
    missing = [slot for slot in material.get("math_slots", ()) if slot["no"] not in items]
    if not missing or "original" not in material.get("sources", []):
        raise ValueError("当前稿件没有可用 AI 补齐的题位。")
    client = _client(db_path)
    client.exam_budget = ExamBudget(db_path, paper)
    if not client.exam_budget.remaining():
        raise ValueError("本卷模型请求额度已用完。")
    brief = replace_text(original["brief"], _redactions(db_path))
    progress("保留原稿已通过题目，正在补齐缺失题位")
    drafted, failures = _draft(db_path, client, missing[:6], material["pack_ref"], focus=brief,
                               excluded=tuple(item["stem"] for item in items.values()),
                               error={slot["no"]: "补充题面和完整答案，使用文字条件" for slot in missing[:6]})
    if not drafted:
        raise ValueError("本次补题未取得可用结果。" + " ".join(failures.values()))
    for item in drafted:
        materialize_figure(db_path, item)
        items[item["no"]] = item
    for item in drafted:
        item["blind"] = {"status": "unreviewed", "findings": []}
    material.update(math_items=[items[i] for i in sorted(items)],
                    total_score=sum(item["points_value"] for item in items.values()),
                    release_errors=[f"第 {slot['no']} 题未完成。{failures.get(slot['no'], '')}" for slot in missing
                                    if slot["no"] not in items])
    result.pop("confirmed_at", None)
    child_params = {key: value for key, value in original.items() if key not in {"archived_at", "_worker_job_id"}}
    child_params.update(revises_job_id=paper, revision_action="math_fill_missing", _exam_requests=[])
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _paper(conn, paper, version_digest(raw), None, subject_id=MATH)
        now = timestamp()
        child = conn.execute("""INSERT INTO jobs(kind,status,params,result,created_at,finished_at,subject_id,pack_ref)
                              SELECT 'free_prep','done',?,?,?,?,subject_id,pack_ref FROM jobs WHERE id=?""",
                             (encode(child_params), encode(result), now, now, paper)).lastrowid
    return {"summary": f"已补齐 {len(drafted)} 道数学题", "paper_id": paper, "child_id": child}


def replace_math_slot(db_path, paper_id, slot_id, version, swap_job_id, session_id, progress, *, mode=None):
    if session_id is not None:
        raise ValueError("请从数学备课列表打开独立卷稿换题。")
    if not isinstance(slot_id, str) or not slot_id.isascii() or not slot_id.isdecimal() or not 1 <= int(slot_id) <= 24:
        raise ValueError("无效的数学题位。")
    number = int(slot_id)
    with connection(db_path) as conn:
        first, params, _ = _paper(conn, paper_id, version, None, subject_id=MATH)
    material = json.loads(first)["material"]
    items = material["math_items"]
    index = next((i for i, item in enumerate(items) if item["no"] == number), None)
    if index is None:
        raise ValueError("数学卷的题位已变更。")

    client = _client(db_path)
    client.slot_swap_usage = {"swap_job_id": swap_job_id, "paper_id": paper_id, "request_number": 1, "slot_id": slot_id}
    progress(f"正在独立更换数学第 {number} 题")
    slot = next((entry for entry in material.get("math_slots", ()) if entry["no"] == number), None) or _slot(number)
    if mode == "locked":
        replacement = locked_variant(db_path, client, items[index], slot)
    else:
        replacement = swap_item(db_path, client, items[index], items[:index] + items[index + 1:],
                                material.get("pack_ref"), slot=slot)
    updated = _edit_json(first, ("material", "math_items"), [((index,), replacement)])
    child_params = {key: value for key, value in params.items() if key not in {"archived_at", "_worker_job_id"}}
    child_params.update(revises_job_id=paper_id, revision_action="slot_swap", _exam_requests=[], swap_job_id=swap_job_id)
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _paper(conn, paper_id, version_digest(first), None, subject_id=MATH)
        now = timestamp()
        child = conn.execute("""INSERT INTO jobs(kind,status,params,result,created_at,finished_at,subject_id,pack_ref)
                                SELECT 'free_prep','done',?,?,?,?,subject_id,pack_ref FROM jobs WHERE id=?""",
                             (encode(child_params), updated, now, now, paper_id)).lastrowid
    return {"summary": f"已独立更换数学第 {number} 题", "paper_id": paper_id, "slot_id": slot_id, "child_id": child}
