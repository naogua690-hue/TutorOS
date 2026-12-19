from anyio import to_thread
from fastapi import APIRouter, Request, Response
from urllib.parse import quote

from backend.app.schemas.paper_engine import (
    DedupCandidateInput,
    DedupCheckResponse,
    PaperAssembleResponse,
    PaperBlueprint,
    PaperExport,
    GenerateItems,
)
from backend.app.services.cpsat_solver import CPSATPaperSolver
from backend.app.services.paper_store import ignore_auto_conflict

router = APIRouter(prefix="/api/v3/paper-engine")


@router.post("/generate")
def generate_items(body: GenerateItems, request: Request):
    return _generate(body,request.app.state.workspace,request.app.state.paper_indexes)


def _generate(body, workspace, indexes):
    from tutoros.library_jobs import _client
    from tutoros.qgen import generate_for_point
    db = workspace.database
    def duplicate(item):
        candidate = DedupCandidateInput(subject_id=body.subject_id,stem=item["stem"],options=item["options"])
        return indexes.check(candidate).status == "REJECT_EXACT"
    client = _client(db)
    point = body.point_id
    if point is None:
        from tutoros.api.catalog import TeacherPoint, add_teacher_point
        result = add_teacher_point(body.subject_id, TeacherPoint(topic="随堂练习",name="综合练习"),workspace)
        point = result["point"]
    return generate_for_point(db, client, point, subject_id=body.subject_id, count=body.count,
                              qtypes=(body.qtype,), topic=body.topic, stage=body.stage, dedup=duplicate)


@router.post("/generation-jobs",status_code=202)
def queue_generation(body:GenerateItems,request:Request):
    from tutoros.api.prep import require_worker
    from tutoros.jobs import enqueue
    db=request.app.state.workspace.database
    require_worker(db)
    return {"job_id":enqueue(db,"paper_generation",body.model_dump())}


@router.get("/generation-jobs/{ident}")
def generation_result(ident:int,request:Request):
    import json
    from fastapi import HTTPException
    from tutoros.database import connection
    with connection(request.app.state.workspace.database) as conn:
        row=conn.execute("SELECT status,error,result FROM jobs WHERE id=? AND kind='paper_generation'",(ident,)).fetchone()
    if not row:
        raise HTTPException(404,"未找到本次补题任务。")
    return {"status":row["status"],"error":row["error"],"result":json.loads(row["result"]) if row["result"] else None}


from tutoros.jobs import register


@register("paper_generation")
def generation_job(db,params,progress):
    from backend.app.services.dedup_service import BankIndexes
    from tutoros.api.workspace import Workspace
    progress("正在按本次要求生成并核对题目")
    body=GenerateItems.model_validate({k:v for k,v in params.items() if k in GenerateItems.model_fields})
    return _generate(body,Workspace(db),BankIndexes(db))


@router.post("/export")
def export_paper(body: PaperExport, request: Request):
    from backend.app.services.paper_export import render
    name, data = render(request.app.state.workspace.database, body)
    mime = {"zip":"application/zip","pdf":"application/pdf",
            "docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    return Response(data, media_type=mime[name.rsplit(".",1)[1]], headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})


@router.post("/dedup/check", response_model=DedupCheckResponse)
async def check(candidate: DedupCandidateInput, request: Request):
    return await to_thread.run_sync(request.app.state.paper_indexes.check, candidate)


@router.post("/dedup/rebuild-conflicts")
async def rebuild(request: Request, subject_id: str = "english", threshold: float = 0.85):
    if not 0 <= threshold <= 1:
        raise ValueError("语义阈值须在 0 至 1 之间。")
    count = await to_thread.run_sync(request.app.state.paper_indexes.rebuild, subject_id, threshold)
    return {"conflict_pair_count": count}


@router.post("/assemble", response_model=PaperAssembleResponse)
async def assemble(blueprint: PaperBlueprint, request: Request):
    solver = CPSATPaperSolver(request.app.state.workspace.database)
    def build():
        from tutoros.database import connection
        from tutoros.questions import read_question
        from backend.app.schemas.paper_engine import PreviewQuestion
        result = solver.assemble(blueprint)
        with connection(request.app.state.workspace.database) as conn:
            conn.execute("BEGIN")
            for ident in result.question_ids:
                row = read_question(conn, ident, subject_id=blueprint.subject_id)
                if not row or row["archived"]:
                    raise ValueError("选中题目已不可用，请重新组卷。")
                payload = row.get("payload") or {}
                result.questions.append(PreviewQuestion(id=ident, score=payload.get("rubric",{}).get("max_points",payload.get("points_value",1)), passage=row.get("passage_body") or "",
                    **{k:row[k] for k in ("qtype","stem","options","answers","explanation","points")}))
        return result
    return await to_thread.run_sync(build)


@router.put("/dedup/conflicts/{left}/{right}/ignored")
async def ignore_conflict(left: int, right: int, request: Request):
    forced = await to_thread.run_sync(ignore_auto_conflict, request.app.state.workspace.database, left, right)
    return {"ignored": True, "effective_conflict": forced}
