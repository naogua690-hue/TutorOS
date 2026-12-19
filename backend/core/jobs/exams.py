import asyncio
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from tutoros.api.prep import word_response as download_word
from pydantic import BaseModel, Field

from .handlers.batch_exam_handler import BatchExamHandler, ExamInput
from .models import CreateBatchJobRequest, JobItemInput, JobSnapshot


router = APIRouter(prefix="/api/exams")


class BatchExamRequest(BaseModel):
    papers: list[ExamInput] = Field(min_length=1)
    max_concurrency: int = Field(default=3, ge=1)


@router.post("/batch-generate", response_model=JobSnapshot, status_code=202)
async def generate(body: BatchExamRequest, request: Request):
    from tutoros.subject_packs import active_pack
    runner = request.app.state.job_runner
    db_path = getattr(getattr(runner, "store", None), "db_path", None)
    items = []
    for i, paper in enumerate(body.papers, 1):
        payload = paper.model_dump(mode="json", exclude_unset=True)
        if db_path and not payload.get("pack_ref"):
            pack = active_pack(db_path, paper.subject_id, allow_unregistered=True)
            if pack is not None:
                payload["pack_ref"] = [pack.manifest["id"], pack.manifest["version"], pack.digest]
        items.append(JobItemInput(seq_no=i, payload=payload))
    job = await runner.store.create_job_with_items(CreateBatchJobRequest(
        job_type=BatchExamHandler.job_type, max_concurrency=body.max_concurrency, items=items))
    runner.enqueue(job.job_id)
    return job


@router.get("/{job_id}/items/{seq_no}/word/{edition}")
async def download(job_id: str, seq_no: int, edition: Literal["student", "teacher"], request: Request):
    store = request.app.state.job_runner.store
    rows = await store.reader.execute_fetchall("""SELECT json_extract(i.result_json, ?) FROM job_items i
        JOIN batch_jobs b USING(job_id) WHERE i.job_id=? AND i.seq_no=? AND i.status='COMPLETED'
        AND b.job_type=?""", (f"$.{edition}_docx_path", job_id, seq_no, BatchExamHandler.job_type))
    if not rows or not rows[0][0]:
        raise HTTPException(404, "这份 Word 文件尚不可下载。")
    path = Path(rows[0][0])
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as exc:
        raise HTTPException(404, "这份 Word 文件已移走或删除。") from exc
    return download_word(data, path.name)
