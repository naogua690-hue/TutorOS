"""题库与讲解卡的后台处理。"""
from pathlib import Path

from tutoros import knowledge, qgen, qimport
from tutoros.database import connection
from tutoros.jobs import DEFAULT_DB_PATH, register
from tutoros.llm import DeepSeekClient, load_settings
from tutoros.questions import DRAW_TRUSTS, DuplicateMaterialError, find_material_by_hash, notes_for_module

ROOT = Path(__file__).resolve().parents[1]
TARGET = 8


def _client(db_path, *, slot="text"):
    settings = load_settings(ROOT, db_path) if slot=="text" else load_settings(ROOT, db_path, slot=slot)
    if settings is None:
        raise ValueError("请先在「API 设置」连接服务商，再重新发起任务。")
    if slot == "vision" and settings.use_vision_model:
        from tutoros.local_api import require_vision
        require_vision(settings)
    path = Path(db_path).resolve()
    failures = ROOT / ".tmp" if path == DEFAULT_DB_PATH.resolve() else path.parent
    return DeepSeekClient(settings, usage_log=path.parent / "llm_usage.jsonl", failure_log_dir=failures / "llm_failures")


def usable_counts(db_path, subject_id="english") -> dict[str, int]:
    with connection(db_path) as conn:
        rows = conn.execute(
            """SELECT qp.point_id, count(*) FROM question_points qp JOIN questions q ON q.id=qp.question_id
               WHERE q.archived=0 AND coalesce(q.subject_id,'english')=?
                 AND q.passage_id IS NULL AND q.qtype IN ('choice','fill')
                 AND q.trust IN (?,?,?) GROUP BY qp.point_id""",
            (subject_id,*DRAW_TRUSTS),
        )
        return dict(rows)


@register("import_pdf")
def import_pdf_job(db_path, params, progress):
    path = Path(params["path"]).resolve()
    from tutoros.runtime_database import workspace_library
    library = workspace_library(db_path) if params.get("workspace_upload") else None
    inbox = library / "inbox" if library else qimport.INBOX
    if path.parent != inbox.resolve() or path.suffix.lower() != ".pdf" or not path.is_file():
        raise ValueError("收件箱里找不到这份 PDF，请检查文件后重新发起。")
    digest = qimport.file_hash(path)
    if params.get("digest", digest) != digest:
        raise ValueError("PDF 在排队后被替换了，请刷新收件箱后重新发起。")
    subject = params.get("subject_id","english")
    retry = bool(params.get("retry_failed"))
    old = find_material_by_hash(db_path, digest,subject_id=subject)
    if old and not (retry and qimport.failed_pages(old)):
        return {"summary": f"《{path.name}》已导入过。"}
    try:
        report = qimport.import_pdf(db_path, _client(db_path, slot="vision"), path, kind=params["kind"],
                                    **({"subject_id":subject} if subject!="english" else {}), region=params.get("region", ""), year=params.get("year", ""),
                                    **({"title": params.get("title", ""), "pages_directory": library / "pages"} if library else {}),
                                    on_progress=progress, retry_failed=retry)
    except DuplicateMaterialError:
        return {"summary": f"《{path.name}》已导入过。"}
    trust = report["by_trust"]
    failed = report.get("failed_pages", [])
    return {
        "summary": f"《{report['title']}》已识别 {report['pages'] - len(failed)}/{report['pages']} 页，新增 {report['added']} 道题、{report['notes']} 条讲解摘录。"
                   f"印刷答案 {trust.get('printed', 0)}，存疑 {trust.get('flagged', 0)}，"
                   f"未验证 {trust.get('unverified', 0)}，跳过 {report['duplicate']} 道重复题。"
                   + ("第 " + "、".join(map(str, failed)) + " 页识别失败，可单独重试。" if failed else ""),
        "failed_pages": failed,
        "details": report["gaps"] + report["cautions"] + report["unreadable"] +
                   [f"第 {item['no']} 题未入库：{item['reason']}" for item in report["skipped"]],
        "material_id": report["material_id"],
    }


@register("draft_card")
def draft_card_job(db_path, params, progress):
    module_id = params["module_id"]
    subject = params.get("subject_id","english")
    if subject != "english":
        from tutoros.subject_adapters import catalog
        spec = next(m for m in catalog(db_path,subject)["modules"] if m["id"]==module_id)
        key = subject+":"+module_id
        if knowledge.get_card(db_path,key):
            return {"summary":"该模块已有讲解卡。"}
        return knowledge.draft_scoped_card(db_path,key,spec)
    module = knowledge.get_module(module_id)
    current = knowledge.get_card(db_path, module_id)
    if current and not params.get("force"):
        return {"summary": f"「{module['name']}」已有讲解卡。"}
    body, review = knowledge.draft_card(_client(db_path), module_id, on_progress=progress,
                                        notes=notes_for_module(db_path, module_id))
    knowledge.save_card(db_path, module_id, body, status="draft", source="ai_draft", review=review,
                        expected_revision=current["revision"] if current else None)
    return {"summary": f"「{module['name']}」已起草，请到“待我处理”核对。", "module_id": module_id}


@register("fill_point")
def fill_point_job(db_path, params, progress):
    point = params["point_id"]
    target = params.get("target", TARGET)
    subject = params.get("subject_id","english")
    from tutoros.subject_adapters import catalog
    module = next((m for m in catalog(db_path,subject).get("modules",[]) if any(p["id"]==point for p in m["points"])),None)
    if not module:
        raise ValueError("当前学科没有此考点。")
    if point not in {p["id"] for p in module["points"]} or type(target) is not int or target < 1:
        raise ValueError("细分点或目标题量无效，请重新选择。")
    card = knowledge.get_card(db_path, module["id"] if subject=="english" else subject+":"+module["id"])
    if not card or card["status"] != "confirmed":
        raise ValueError(f"请先确认「{module['name']}」的讲解卡。")
    usable = usable_counts(db_path,subject).get(point, 0)
    counts = {"added": 0, "verified": 0, "flagged": 0, "failed_batches": 0}
    if usable >= target:
        return {**counts, "usable": usable, "summary": f"{point} 已够，目前 {usable} 道可用题。"}
    client = _client(db_path)
    models = qgen.verification_models(client)
    for attempt in (1, 2):
        progress(f"{point} 第 {attempt} 轮补题，目前 {usable}/{target} 道可用。")
        made = qgen.generate_for_point(db_path, client, point, count=min(target - usable + 2, 20),
                                       **({"subject_id":subject} if subject!="english" else {}), on_progress=progress)
        counts["added"] += made["added"]
        if made["ids"]:
            stats = qgen.verify_questions(db_path, client, question_ids=made["ids"], models=models,
                                         **({"subject_id":subject} if subject!="english" else {}), on_progress=progress)
            for key in ("verified", "flagged", "failed_batches"):
                counts[key] += stats[key]
        usable = usable_counts(db_path,subject).get(point, 0)
        if usable >= target:
            break
    summary = (f"{point} 新增 {counts['added']} 道，验证通过 {counts['verified']} 道，"
               f"存疑 {counts['flagged']} 道，目前 {usable}/{target} 道可用。")
    if counts["failed_batches"]:
        summary += f"有 {counts['failed_batches']} 组盲解未完成，题目仍为未验证。"
    return {**counts, "usable": usable, "summary": summary}
