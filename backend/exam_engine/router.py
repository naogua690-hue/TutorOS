from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from zipfile import BadZipFile
from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from tutoros.api.workspace import Local
from tutoros.api.catalog import current_subject, limited_body
from tutoros.subject_rules import read_rules
from tutoros.subjects import list_subjects
from .assets import AssetStore
from .ast_schema import PaperMetadata, SubjectType
from .repository import ExamRepository
from .parsers.docx_parser import DocxParser

router = APIRouter(prefix="/api/v3/exam-engine", tags=["试卷导入与排版"])
SUBJECT_NAMES = dict(
    zip(
        "语文 数学 物理 化学 生物 科学 社会 历史 地理 道德与法治 英语".split(),
        "chinese math physics chemistry biology science social_studies history geography morality english".split(),
    )
)


def context(ws, request):
    explicit = request.query_params.get("subject_id") or request.headers.get("X-TutorOS-Subject")
    if explicit:
        selected = next((row for row in list_subjects(ws.database) if row["id"] == explicit), None)
        if selected is None:
            raise HTTPException(404, "没有找到指定学科。")
    else:
        selected = current_subject(ws, request) or {}
    token = selected.get("id", "general")
    base = read_rules(ws.database, token)["base_card_id"] if selected else "generic"
    base = {"politics": "morality", "zj_science": "science", "zj_social": "social_studies"}.get(base, base)
    subject = base if base in SubjectType.__members__ else SUBJECT_NAMES.get(selected.get("name"), "general")
    return token, subject


class JSONClient:
    def __init__(self, client, rules=""):
        self.client = client
        self.rules = rules

    def complete_json(self, system_prompt, user_prompt, json_schema):
        reply = self.client.chat(
            [
                {
                    "role": "system",
                    "content": system_prompt + "\n" + self.rules
                    + "\n"
                    + json.dumps(json_schema, ensure_ascii=False),
                },
                {"role": "user", "content": user_prompt},
            ],
            purpose="exam_import",
        )
        return json.loads(reply.content)


def ingest(db, scope, subject, raw, filename, use_model):
    from .parsers.pdf_import import flag_incomplete_groups

    destination = AssetStore(db.parent / "exam_assets")
    page_count = None
    digest, failed = sha256(raw).hexdigest(), []
    meta = PaperMetadata(subject=subject, title=Path(filename).stem)
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / ("source" + Path(filename).suffix.lower())
        path.write_bytes(raw)
        assets = AssetStore(Path(tmp) / "assets")
        if path.suffix == ".docx":
            try:
                ast = DocxParser(assets).parse(path, meta)
            except (BadZipFile, KeyError) as exc:
                raise ValueError("Word 文件损坏，无法读取。") from exc
        elif path.suffix == ".pdf":
            from tutoros.runtime_database import workspace_library
            from .parsers.pdf_import import read_pdf

            # PDF checkpoints must never mix recognition results from two subjects or modes.
            digest = sha256(f"{db.name}:{scope}:{use_model}:{digest}".encode()).hexdigest()
            folder = workspace_library(db) / "pdf_import" / digest
            client = None
            if use_model:
                from tutoros.library_jobs import _client
                from tutoros.subject_rules import RuleCompiler
                rules = RuleCompiler.compile(read_rules(db, scope), "", (), task="ocr") if scope != "general" else ""
                client = JSONClient(_client(db), rules)
            ast, page_count, failed = read_pdf(path, meta, destination, folder, client)
            if len(failed) == page_count and not (ast.sections or ast.unparsed_blocks):
                return {"status": "unavailable", "pages": page_count, "failed_pages": failed,
                        "detail": "没有可提取的页面，请对照原页框选题目或仅重试失败页。",
                        "warnings": [w.model_dump() for w in ast.parse_warnings]}
        else:
            raise ValueError("请选择 .docx 或 .pdf 文件。")
        flag_incomplete_groups(ast)
        from contextlib import nullcontext
        from tutoros.job_progress import check_cancelled, preview_control
        control = preview_control.get()
        with control.commit_lock if control is not None else nullcontext():
            check_cancelled()
            for staged in assets.root.glob("*"):
                destination.put(staged.read_bytes())
            repo = ExamRepository(db)
            paper_id = repo.save(ast, digest, scope, resume=page_count is not None or any(
                q.anchor_blank_id and q.options for s in ast.sections for q in s.questions
            ))
    stored = repo.get(paper_id, scope)
    return {
        "status": "imported",
        "paper_id": paper_id,
        "pages": page_count,
        "failed_pages": failed,
        "subject": stored.metadata.subject,
        "questions": sum(len(s.questions) for s in stored.sections),
        "warnings": [w.model_dump() for w in stored.parse_warnings],
    }


@router.post("/import")
async def import_paper(
    request: Request, ws: Local, filename: str, use_model: bool = False
):
    raw = await limited_body(request, 128 * 1024 * 1024)
    scope, subject = context(ws, request)
    return await run_in_threadpool(
        ingest, ws.database, scope, subject, raw, filename, use_model
    )


def load_paper(ws, request, paper_id):
    ast = ExamRepository(ws.database).get(paper_id, context(ws, request)[0])
    if ast is None:
        raise HTTPException(404, "当前学科没有这份试卷。")
    return ast


@router.get("/{paper_id}/ast")
def get_ast(paper_id: str, ws: Local, request: Request):
    return load_paper(ws, request, paper_id)


@router.get("/{paper_id}/figures/{digest}")
def paper_figure(paper_id:str,digest:str,ws:Local,request:Request):
    ast=load_paper(ws,request,paper_id)
    def contains(node):
        if isinstance(node,dict):
            return node.get("asset_id")==digest or any(contains(v) for v in node.values())
        return isinstance(node,list) and any(contains(v) for v in node)
    if not contains(ast.model_dump()):
        raise HTTPException(404,"当前试卷未引用此图。")
    from tutoros.subject_library import page_image,png
    raw=AssetStore(ws.database.parent/"exam_assets").read(digest)
    return Response(png(page_image(raw)),media_type="image/png")


@router.get("/{paper_id}/render")
def render(
    paper_id: str,
    ws: Local,
    request: Request,
    mode: Literal["student", "teacher"] = "student",
):
    from .renderers.docx_renderer import DocxExamRenderer
    from .renderers.config import RenderConfig

    ast = load_paper(ws, request, paper_id)
    if (
        mode == "student"
        and not any(s.questions for s in ast.sections)
        and ast.unparsed_blocks
    ):
        raise HTTPException(422, "尚未识别可用于学生卷的题目，请先核对教师版。")
    with TemporaryDirectory() as folder:
        path = Path(folder) / (mode + ".docx")
        DocxExamRenderer(AssetStore(ws.database.parent / "exam_assets")).render(
            ast, path, RenderConfig(mode=mode)
        )
        return Response(
            path.read_bytes(),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{mode}.docx"'},
        )
