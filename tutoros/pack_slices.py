"""Incremental teaching materials derived from the active book and the actual question bank."""
import json
from math import ceil

from tutoros.database import connection
from tutoros.ai_task import AITaskError
from tutoros.knowledge import generate_general_cards, insert_card
from tutoros.job_progress import save_card_receipt, check_cancelled
from tutoros.pack_audit import CallUncertain, PackCall, digest, pack_operation
from tutoros.llm import LLMError
from tutoros.qgen import generate_for_point
from tutoros.students import timestamp
from tutoros.subject_packs import active_pack


def inventory(db, subject, *, reference=None):
    pack = active_pack(db, subject, reference=reference)
    if not pack or not pack.manifest.get("constitution"):
        return []
    catalog = pack.section("catalog", {})
    rows = []
    with connection(db) as conn:
        prefix = subject + ":"
        existing_cards = {row[0][len(prefix):] for row in conn.execute(
            "SELECT module_id FROM kp_cards WHERE substr(module_id,1,?)=?",
            (len(prefix), prefix))}
        for book, units in catalog.get("books", {}).items():
            for index, unit in enumerate(units):
                ids = set(unit["points"])
                modules = [m for m in catalog["modules"] if any(p["id"] in ids for p in m["points"])]
                card_ids = [m["id"] for m in modules if m["id"] in existing_cards]
                count = conn.execute("""SELECT count(DISTINCT q.id) FROM questions q JOIN question_points p ON q.id=p.question_id
                    WHERE q.subject_id=? AND q.archived=0 AND q.source_kind='ai_original'
                    AND json_valid(q.verify_info) AND json_extract(q.verify_info,'$.local_check_status')='ai_local_checked'
                    AND p.point_id IN (SELECT value FROM json_each(?))""",(subject,json.dumps(sorted(ids)))).fetchone()[0]
                rows.append(dict(book=book,index=index,title=unit["title"],points=unit["points"],
                                 modules=modules,card_ids=card_ids,questions=count,
                                 binding_status=unit.get("binding_status","verified"),
                                 review_points=unit.get("review_points",[])))
    return rows


def targets(tier, module_count):
    if tier == "light":
        return 0, 0
    if tier == "deep":
        return min(4, max(3, module_count)), 6 if module_count <= 3 else 8
    return min(3, module_count), 5


def estimate_work(cards, questions):
    low = cards * 600 + questions * 500
    high = cards * 1200 + questions * 950
    return {"cards":cards, "questions":questions, "token_min":low, "token_max":high,
            "minute_min":ceil(low/4500), "minute_max":ceil(high/2600)}


def _question_plan(db, subject, points, count):
    with connection(db) as conn:
        existing = dict(conn.execute("""SELECT p.point_id, count(*)
            FROM question_points p JOIN questions q ON q.id=p.question_id
            WHERE coalesce(q.subject_id,'english')=? AND q.archived=0
            AND p.point_id IN (SELECT value FROM json_each(?))
            GROUP BY p.point_id""", (subject, json.dumps(list(points)))))
    loads = {point: existing.get(point, 0) for point in points}
    plan = []
    for _ in range(count):
        point = min(loads, key=loads.__getitem__)
        plan.append((point, points[point]))
        loads[point] += 1
    return plan


@pack_operation
def fill(db, client, subject, tier, requested, mode, progress, *, reference=None):
    pack = active_pack(db,subject,reference=reference)
    catalog = pack.section("catalog", {})
    rows = inventory(db,subject,reference=reference)
    selected = [r for r in rows if (r["book"],r["index"]) in requested]
    if len(selected)!=len(set(requested)):
        raise ValueError("目录已更新，请重新选择单元。")
    total_cards = total_questions = 0
    gaps = []
    incomplete = []
    for row in selected:
        title = row["book"]+" · "+row["title"]
        progress("正在补全 "+title)
        card_target, target = targets(tier, len(row["modules"]))
        modules = row["modules"][:card_target]
        if mode in ("all","cards") and len(modules) < card_target:
            gaps.append(title+" 教材目录的独立知识模块不足，请先校准目录。")
            incomplete.append([row["book"],row["index"]])
        unit_id = digest([subject,pack.digest,row["book"],row["index"],list(row["points"]),[m["id"] for m in modules]])
        if mode in ("cards","all"):
            total_cards += _fill_cards(db,client,subject,row,modules,pack,catalog,unit_id)
            current = next(r for r in inventory(db,subject,reference=reference) if (r["book"],r["index"])==(row["book"],row["index"]))
            absent = [m["name"] for m in modules if m["id"] not in current["card_ids"]]
            if absent:
                gaps.append(title+" 待补知识卡："+"、".join(absent))
                incomplete.append([row["book"], row["index"]])
        if mode in ("questions","all"):
            current = next(r for r in inventory(db,subject,reference=reference) if (r["book"],r["index"])==(row["book"],row["index"]))
            need = max(0,target-current["questions"])
            if need:
                progress("正在为 "+title+" 补题")
                plan = _question_plan(db, subject, row["points"], need)
                audit = PackCall(db,client,unit_id,unit_info=[subject,row["book"],row["index"]+1,row["title"]])
                with audit:
                    made = generate_for_point(db,audit,plan[0][0],count=need,qtypes=("choice",),subject_id=subject,
                      stage=pack.manifest["layout"].get("stage","初中"),topic=title,max_repairs=0,point_plan=plan)
                if made.get("skipped") or made["added"] < need:
                    audit.reason({"requested":need,"added":made["added"],"skipped":made.get("skipped",[])})
                total_questions += made["added"]
                after = next(r for r in inventory(db,subject,reference=reference) if (r["book"],r["index"])==(row["book"],row["index"]))
                if after["questions"]<target:
                    audit.reason({"reason":"question_shortfall","target":target,"usable":after["questions"],
                                  "added":made["added"],"skipped":made.get("skipped",[])})
                    gaps.append(title+" 仍缺 "+str(target-after["questions"])+" 题")
                    if [row["book"], row["index"]] not in incomplete:
                        incomplete.append([row["book"], row["index"]])
    return {"cards":total_cards,"questions":total_questions,"gaps":gaps,
            "incomplete":[list(pair) for pair in dict.fromkeys(map(tuple,incomplete))]}

def _store_fallback(conn,subject,point,module,body):
    from tutoros.knowledge import GENERAL_FIELDS
    fingerprint = digest({field:body[field] for field in GENERAL_FIELDS})
    added = conn.execute("""INSERT INTO subject_card_assignments(subject_id,point_id,fingerprint)
        VALUES(?,?,?) ON CONFLICT DO NOTHING""",(subject,point,fingerprint)).rowcount
    if not added:
        return 0
    key = subject+":"+module
    original = conn.execute("SELECT body FROM kp_cards WHERE module_id=?",(key,)).fetchone()
    if original is None:
        assigned={**body,"assignment_warning":"未能唯一匹配，已归本单元首考点，请核对。","point_id":point}
        return insert_card(conn,key,json.dumps(assigned,ensure_ascii=False),"draft","ai_draft","",timestamp())
    existing=json.loads(original[0])
    if all(existing.get(field)==body[field] for field in GENERAL_FIELDS):
        return 0
    ident=conn.execute("""INSERT INTO subject_memory_cards(subject_id,point_id,front,meaning,example,pitfall,created_at)
        VALUES(?,?,?,?,?,?,?)""",(subject,point,body["core_explanation"],body["exam_focus"]+"\n"+body["strategy_template"],
        body["worked_example"],body["pitfalls"],timestamp())).lastrowid
    conn.execute("""UPDATE subject_card_assignments SET memory_card_id=?
        WHERE subject_id=? AND point_id=? AND fingerprint=?""",(ident,subject,point,fingerprint))
    return 1


def _fill_cards(db,client,subject,row,modules,pack,catalog,unit_id):
    check_cancelled()
    remaining=[dict(m,slot_index=i,points=[p for p in m["points"] if p["id"] in row["points"]])
               for i,m in enumerate(modules,1) if m["id"] not in row["card_ids"]]
    total=0
    default_point=next(iter(row["points"]))
    default_module=next(m["id"] for m in row["modules"] if any(p["id"]==default_point for p in m["points"]))
    for phase in ("initial","repair"):
        check_cancelled()
        targets=[m["id"] for m in remaining]
        audit=PackCall(db,client,unit_id,phase=phase,targets=targets,
                       unit_info=[subject,row["book"],row["index"]+1,row["title"]])
        receipt={"book":list(catalog["books"]).index(row["book"])+1,"unit":row["index"]+1,
                 "phase":phase,"requested_modules":[m["slot_index"] for m in remaining],
                 "requested":len(remaining),"matched":0,"validated":0,"added":0,"issues":[]}
        bodies, fallback = {}, []
        uncertain=False
        if remaining:
            if audit.covered():
                receipt["issues"].append({"reason":"repair_already_attempted"})
                with connection(db) as conn:
                    save_card_receipt(conn,receipt)
                break
            if phase=="initial" and (audit.attempted_repair() or audit.covered("initial")):
                continue
            with audit:
                try:
                    bodies=generate_general_cards(audit,remaining,pack.manifest["subject_category"],"prefilled",
                        catalog.get("teaching_scope",{}),pack.manifest["constitution"],repairs=0,partial=True,
                        diagnostics=receipt,fallback_cards=fallback)
                except (AITaskError,LLMError) as exc:
                    uncertain=isinstance(exc,CallUncertain)
                    receipt["issues"].append({"reason":getattr(exc,"reason","request_failed")})
                    audit.reason(str(exc))
                receipt["call_id"]=audit.ident
        receipt["validated"]=len(bodies)+len(fallback)
        if fallback:
            receipt.update(default_point=default_point,fallback_count=len(fallback))
        if receipt["issues"]:
            audit.reason(receipt)
        with audit, connection(db) as conn:
            conn.execute("BEGIN IMMEDIATE")
            check_cancelled()
            for key,body in bodies.items():
                receipt["added"]+=insert_card(conn,subject+":"+key,json.dumps(body,ensure_ascii=False),
                                              "draft","ai_draft","",timestamp())
            for body in fallback:
                receipt["added"]+=_store_fallback(conn,subject,default_point,default_module,body)
            save_card_receipt(conn,receipt)
            existing={m["id"] for m in remaining if conn.execute("SELECT 1 FROM kp_cards WHERE module_id=?",
                      (subject+":"+m["id"],)).fetchone()}
        if audit.ident:
            audit.save(unit_receipt=receipt)
        total+=receipt["added"]
        remaining=[m for m in remaining if m["id"] not in existing]
        if not remaining or uncertain:
            break
    return total
