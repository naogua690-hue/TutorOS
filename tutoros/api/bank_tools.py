"""Teacher verification and offline library-building jobs from the English question bank."""

from hashlib import sha256
from typing import Literal
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, PositiveInt

from tutoros import jobs, knowledge, qgen, questions, qimport
from tutoros.api.catalog import limited_body
from tutoros.api.prep import require_worker
from tutoros.api.workspace import Local
from tutoros.database import connection
from tutoros.library_jobs import TARGET, _client, usable_counts
from tutoros.runtime_database import workspace_library

router = APIRouter(prefix="/{subject_id}/bank")


@router.get("")
def overview(ws: Local, subject_id: str="english"):
    from tutoros.subject_adapters import catalog
    counts = usable_counts(ws.database, subject_id)
    statuses = knowledge.card_statuses(ws.database)
    missing, gaps = [], []
    for module in catalog(ws.database,subject_id).get("modules",[]):
        key = module["id"] if subject_id=="english" else subject_id+":"+module["id"]
        if key not in statuses:
            missing.append(module["id"])
        elif statuses[key] == "confirmed":
            gaps.extend(
                p["id"] for p in module["points"] if counts.get(p["id"], 0) < TARGET
            )
    total, rows = questions.review_queue(ws.database,subject_id=subject_id)
    with connection(ws.database) as conn:
        work = [
            dict(row)
            for row in conn.execute("""SELECT id,kind,status,progress,error FROM jobs
                WHERE coalesce(subject_id,'english')=? AND kind IN ('import_pdf','draft_card','fill_point') ORDER BY id DESC LIMIT 50""",(subject_id,))
        ]
    return {
        "missing": missing,
        "gaps": gaps,
        "target": TARGET,
        "coverage": questions.coverage(ws.database,subject_id=subject_id),
        "review_count": total,
        "review": rows,
        "jobs": work,
        "materials": [{**m, "failed_pages": qimport.failed_pages(m)}
                      for m in questions.list_materials(ws.database,subject_id=subject_id)],
    }


class Selection(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


@router.post("/build/{kind}", status_code=202)
def build(kind: Literal["draft_card", "fill_point"], body: Selection, ws: Local, subject_id: str):
    require_worker(ws.database)
    client = _client(ws.database)
    if kind == "fill_point":
        qgen.verification_models(client)
    snapshot = overview(ws,subject_id)
    allowed = set(snapshot["missing" if kind == "draft_card" else "gaps"])
    ids = []
    for item in dict.fromkeys(body.ids):
        if item in allowed:
            params, key = (
                ({"module_id": item}, "draft:")
                if kind == "draft_card"
                else ({"point_id": item, "target": TARGET}, "fill:")
            )
            ids.append(jobs.enqueue(ws.database, kind, (params if subject_id == "english" else {**params, "subject_id": subject_id}), dedupe_key=key + item))
    return {"ids": ids}


@router.post("/import", status_code=202)
async def upload(
    request: Request,
    subject_id: str,
    ws: Local,
    kind: Literal["real_exam", "workbook", "handout", "other"],
    title: str = "",
):
    require_worker(ws.database)
    _client(ws.database, slot="vision")
    raw = await limited_body(request, 64 * 1024 * 1024)
    if not raw.startswith(b"%PDF-"):
        raise ValueError("请选择公开的 PDF 试题或讲义。")
    digest = sha256(raw).hexdigest()
    existing = questions.find_material_by_hash(ws.database, digest, subject_id=subject_id)
    if existing and not qimport.failed_pages(existing):
        return {"material_id": existing["id"]}
    inbox = workspace_library(ws.database) / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    file = inbox / (digest + ".pdf")
    from tempfile import NamedTemporaryFile
    from pathlib import Path

    with NamedTemporaryFile(dir=inbox, delete=False) as staging:
        staging.write(raw)
    Path(staging.name).replace(file)
    params = {
        "path": str(file),
        "workspace_upload": True,
        **({"subject_id": subject_id} if subject_id != "english" else {}),
        "kind": kind,
        "title": title[:180],
        "digest": digest,
        "retry_failed": bool(existing),
    }
    return {
        "job_id": jobs.enqueue(
            ws.database, "import_pdf", params, dedupe_key="import:" + digest
        )
    }


@router.post("/materials/{material_id}/retry", status_code=202)
def retry_pages(material_id: int, ws: Local, subject_id: str):
    material = questions.get_material(ws.database, material_id, subject_id=subject_id)
    if not material:
        raise HTTPException(404, "没有找到当前学科的资料。")
    pages = qimport.failed_pages(material)
    if not pages:
        raise HTTPException(409, "此资料没有待重试的页面。")
    digest = material["file_hash"]
    file = workspace_library(ws.database) / "inbox" / (digest + ".pdf")
    if not file.is_file():
        raise HTTPException(409, "原 PDF 不在收件箱，请重新选择同一文件，仅重试失败页。")
    require_worker(ws.database)
    _client(ws.database, slot="vision")
    params = {"path": str(file), "workspace_upload": True, "kind": material["kind"],
              "digest": digest, "retry_failed": True}
    if subject_id != "english":
        params["subject_id"] = subject_id
    return {"job_id": jobs.enqueue(ws.database, "import_pdf", params, dedupe_key="import:" + digest),
            "failed_pages": pages}


class QuestionEdit(BaseModel):
    expected_revision: PositiveInt
    stem: str
    options: list[str]
    answers: list[str]
    explanation: str


@router.put("/questions/{qid}")
def edit(qid: int, body: QuestionEdit, ws: Local, subject_id: str):
    return {
        "revision": questions.update_question(
            ws.database,
            qid,
            body.model_dump(exclude={"expected_revision"}),
            expected_revision=body.expected_revision, subject_id=subject_id,
        )
    }


@router.put("/questions/{qid}/archived")
def archive(qid: int, archived: bool, revision: PositiveInt, ws: Local, subject_id: str):
    if not questions.get_question(ws.database, qid, subject_id=subject_id):
        raise HTTPException(404, "没有找到当前学科的题目。")
    return {
        "revision": questions.set_archived(
            ws.database, qid, archived, expected_revision=revision
        )
    }


@router.post("/questions/{qid}/verify")
def blind(qid: int, ws: Local, subject_id: str):
    if not questions.get_question(ws.database, qid, subject_id=subject_id):
        raise HTTPException(404, "没有找到当前学科的题目。")
    return qgen.verify_questions(ws.database, _client(ws.database), question_ids=[qid],subject_id=subject_id)


@router.post("/jobs/{ident}/cancel")
def cancel_job(ident: int, ws: Local, subject_id: str):
    with connection(ws.database) as conn:
        row = conn.execute("SELECT kind FROM jobs WHERE id=? AND coalesce(subject_id,'english')=?", (ident,subject_id)).fetchone()
    if not row or row[0] not in {"import_pdf", "draft_card", "fill_point"}:
        raise HTTPException(404, "没有找到这项建库任务。")
    return {"cancelled": jobs.cancel(ws.database, ident)}
