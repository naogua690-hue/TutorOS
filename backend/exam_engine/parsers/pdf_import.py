"""Keep successful PDF pages across retries, scoped to the current workspace and subject."""

from hashlib import sha256
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from docx import Document
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from tutoros.job_progress import check_cancelled, PreviewCancelled

from ..ast_schema import ExamDocumentAST, ParseWarning, SectionNode
from .docx_parser import DocxParser
from .llm_structurer import LLMQuestionStructurer
from .pdf_adapter import PDFParserRouter, PDFParserUnavailable
from .raw_layout import RawLayoutBlock, RawLayoutDocument


def _save(path, model):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(model.model_dump_json().encode())
    Path(file.name).replace(path)


class _Sections:
    """One failed model request must not cause previously completed sections to be billed again."""

    def __init__(self, client, folder):
        self.client = client
        self.folder = folder

    def complete_json(self, system, prompt, schema):
        check_cancelled()
        path = self.folder / (sha256(prompt.encode()).hexdigest() + ".json")
        if path.exists():
            return SectionNode.model_validate_json(path.read_bytes()).model_dump()
        section = SectionNode.model_validate(self.client.complete_json(system, prompt, schema))
        check_cancelled()
        _save(path, section)
        return section.model_dump()


def _page(reader, number, path, adapter):
    page = reader.pages[number - 1]
    if adapter:
        single = path.with_name("page.pdf")
        try:
            writer = PdfWriter()
            writer.add_page(page)
            writer.write(single)
            layout = adapter.extract_layout(single)
            if layout.blocks:
                for block in layout.blocks:
                    block.page_no = number
                return layout
        except PDFParserUnavailable:
            pass
    text = (page.extract_text() or "").strip()
    if not text:
        raise ValueError("本页缺少文字层，请用画框识题。")
    return RawLayoutDocument(source="pdf_text", blocks=[
        RawLayoutBlock(type="text", page_no=number, text=line) for line in text.splitlines()
    ])


def _text_ast(layout, meta, path, assets):
    doc = Document()
    for block in layout.blocks:
        if not re.fullmatch(r"\s*第\s*\d+\s*页\s*/\s*共\s*\d+\s*页\s*", block.text):
            # Typst's justified Latin text can have full-width inter-word spacing.
            doc.add_paragraph(re.sub(r"(?<=[A-Za-z.,!?])　+(?=[A-Za-z])", " ", block.text))
    extracted = path.with_suffix(".docx")
    doc.save(extracted)
    return DocxParser(assets).parse(extracted, meta.model_copy(deep=True))


def read_pdf(path, meta, assets, folder, client=None):
    try:
        reader = PdfReader(path)
        count = len(reader.pages)
    except (PdfReadError, ValueError) as exc:
        raise ValueError("PDF 无法读取，请先核对文件或解除打开密码。") from exc
    if not count:
        raise ValueError("这个 PDF 没有页面。")
    meta.source = "pdf_text"
    ast = ExamDocumentAST(metadata=meta)
    adapter = PDFParserRouter(assets=assets) if client else None
    if adapter and not any(a.is_available() for a in adapter.adapters):
        adapter = None
    structurer = LLMQuestionStructurer(_Sections(client, folder), attempts=1) if client else None
    failed, spans = set(), []
    # Never stitch the end of one passage onto the beginning of another across a missing page.
    for n in range(1, count + 1):
        check_cancelled()
        saved = folder / f"page-{n}.json"
        try:
            layout = (RawLayoutDocument.model_validate_json(saved.read_bytes()) if saved.exists()
                      else _page(reader, n, path, adapter))
        except PreviewCancelled:
            raise
        except Exception as exc:
            failed.add(n)
            issue = str(exc) if isinstance(exc, ValueError) else f"无法读取本页（{type(exc).__name__}）"
            ast.parse_warnings.append(ParseWarning(location=f"第{n}页", message=issue))
            continue
        if not saved.exists():
            _save(saved, layout)
        if not spans or n - 1 in failed:
            spans.append([])
        spans[-1].append(layout)

    for span in spans:
        layout = RawLayoutDocument(source=span[0].source, blocks=[b for page in span for b in page.blocks])
        ast.parse_warnings.extend(w for page in span for w in page.parse_warnings)
        if structurer:
            part = structurer.structure(layout, meta)
            check_cancelled()
            failed.update(structurer.failed_pages)
        else:
            part = _text_ast(layout, meta, path, assets)
        ast.metadata.source = layout.source
        ast.metadata.instructions = list(dict.fromkeys(ast.metadata.instructions + part.metadata.instructions))
        ast.sections.extend(part.sections)
        ast.unparsed_blocks.extend(part.unparsed_blocks)
        ast.parse_warnings.extend(part.parse_warnings)
    if spans and ast.metadata.source == "pdf_text":
        ast.parse_warnings.append(ParseWarning(message="已读取 PDF 文字层。请对照原页检查公式、表格和题图，含图题可用画框识题。"))
    return ast, count, sorted(failed)


def flag_incomplete_groups(ast):
    """Keep an incomplete shared passage visible without making it eligible for batch import."""
    for section in ast.sections:
        starts = sorted({s.before_question_index or 0 for s in section.stimuli})
        for start, stop in zip(starts, starts[1:] + [len(section.questions)]):
            group = section.questions[start:stop]
            materials = [s for s in section.stimuli if (s.before_question_index or 0) == start]
            anchored = [q for q in group if q.anchor_blank_id]
            if any(q.options for q in anchored):
                for q in anchored:
                    labels = [o.label for o in q.options]
                    if len(labels) < 2 or labels != list("ABCDEFG"[:len(labels)]):
                        q.extra["import_issue"] = f"第 {q.number} 空的选项缺失或顺序不完整，请对照原卷核对。"
            numbers = [int(q.number) for q in group if q.number.isdecimal()]
            missing = any(b > a + 1 for a, b in zip(numbers, numbers[1:]))
            declared = re.search(r"共\s*(\d+)\s*(?:小)?题", section.title) if len(starts) == 1 else None
            empty = not any(s.blocks for s in materials)
            if missing or empty or not group or (declared and int(declared[1]) > len(group)):
                message = "共享材料或小题不完整，已单独留待核对。"
                for q in group:
                    q.extra["import_issue"] = message
                ast.parse_warnings.append(ParseWarning(location=section.title, message=message))
