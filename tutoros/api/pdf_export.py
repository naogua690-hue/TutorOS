"""PDF downloads using the same workspace asset directory as exam import."""
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Generic, TypeVar
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from .catalog import limited_body
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.exam_engine.ast_schema import ExamDocumentAST
from tutoros_typst.ast import LegacyWordPdfASTAdapter, RenderProfile, UniversalRenderAST
from tutoros_typst.renderer.pdf_renderer import TypstCompilationError, TypstPDFRenderer
from .workspace import Local

router = APIRouter(prefix="/api/v3/export", tags=["试卷 PDF 导出"])
Document = TypeVar("Document")
PDF = {200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}}


class ExportRequest(BaseModel, Generic[Document]):
    model_config = ConfigDict(extra="forbid")
    ast: Document
    profile: RenderProfile = Field(default_factory=RenderProfile)
    filename: str | None = None


LABELS = {"student_exam": "学生卷", "teacher_solution": "教师解析版", "error_notebook": "错题本"}


def edition_stem(title):
    return re.sub(r"(?:\s*-\s*(?:学生版|教师版|教师解析版|解析版|错题本|学生卷))+$", "", title.strip()).rstrip()


def disposition(filename, mode):
    leaf = re.split(r"[/\\]", filename)[-1]
    leaf = re.sub(r'[\x00-\x1f\x7f<>:"|?*]', "", leaf).strip(" .")
    stem = re.sub(r"(?i)\.pdf$", "", leaf).strip(" .")
    stem = edition_stem(stem).strip(" .")
    name = f"{stem[:100] or 'exam'}-{LABELS[mode]}.pdf"
    fallback = name if re.fullmatch(r"[a-zA-Z0-9 ._-]+", name) else "exam.pdf"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


async def download(ws, ast, profile, filename, *, assets=None):
    title = edition_stem(ast.header.title) or "试卷"
    ast = ast.model_copy(update={"header": ast.header.model_copy(update={"title": title})})
    renderer = TypstPDFRenderer(asset_root=assets or ws.database.parent / "exam_assets")
    try:
        result = await renderer.arender(ast, profile)
    except TypstCompilationError as exc:
        return JSONResponse(status_code=422, content={
            "error_code": "typst_compilation_failed", "message": "PDF 排版失败，请核对试卷内容。",
            "engine": exc.engine,
        })
    header = disposition(filename or ast.header.title, profile.mode)
    if ast.header.integrated_header:
        from tutoros.print_document import filename as paper_filename
        role = {"student_exam":"student", "teacher_solution":"teacher"}.get(profile.mode, profile.mode)
        name = paper_filename(ast.header.subject, ast.header.title, role, "pdf")
        header = "attachment; filename=\"exam.pdf\"; filename*=UTF-8''" + quote(name, safe="")
    return Response(result.pdf_bytes, media_type="application/pdf", headers={
        "Content-Disposition": header,
        "X-Typst-Engine": result.engine_used,
        "X-Typst-Compile-Ms": f"{result.compile_ms:.1f}",
        "X-Typst-Warnings-Count": str(len(result.warnings)),
    })


@router.post("/pdf", response_class=Response, responses=PDF)
async def export_pdf(body: ExportRequest[UniversalRenderAST], ws: Local):
    return await download(ws, body.ast, body.profile, body.filename)


@router.post("/exam-pdf", response_class=Response, responses=PDF)
async def export_exam_pdf(body: ExportRequest[ExamDocumentAST], ws: Local):
    if (body.profile.mode == "student_exam" and body.ast.unparsed_blocks
            and not any(section.questions for section in body.ast.sections)):
        return JSONResponse(status_code=422, content={
            "error_code": "unparsed_student_exam", "message": "请先核对并识别学生卷题目。",
        })
    ast = LegacyWordPdfASTAdapter().adapt(body.ast)
    return await download(ws, ast, body.profile, body.filename)


def edition_ast(raw, asset_root, title):
    """Preserve the order and audience of a finished TutorOS Word edition."""
    from tutoros.word_edition import read_edition
    return read_edition(raw,asset_root,title).ast


@router.post("/word-pdf", response_class=Response, responses=PDF)
async def export_word_pdf(request: Request, ws: Local, profile: str, title: str):
    raw = await limited_body(request, 128 * 1024 * 1024)
    with TemporaryDirectory(prefix="tutoros-word-pdf-") as directory:
        assets = Path(directory)
        try:
            settings = RenderProfile.model_validate_json(profile)
            ast = await run_in_threadpool(edition_ast, raw, assets, title)
            if ast.header.integrated_header and "font_size_pt" not in settings.model_fields_set:
                settings = settings.model_copy(update={"font_size_pt": 12.0})
        except (KeyError, ValueError) as exc:
            raise HTTPException(422, "无法读取排版设置或 Word 正文。") from exc
        return await download(ws, ast, settings, ast.header.title, assets=assets)
