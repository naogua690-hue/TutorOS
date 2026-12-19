"""Read labelled native Word content. Text, marks, images and formulas come from the page."""

from copy import deepcopy
import json

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.text.run import Run
from lxml import etree

from ..ast_schema import (
    AnnotationNode,
    AnswerBoxBlock,
    BlankNode,
    ExamDocumentAST,
    ImageBlock,
    MathNode,
    OptionItem,
    PaperMetadata,
    ParagraphBlock,
    ParseWarning,
    QuestionNode,
    SectionNode,
    StimulusBlock,
    TableBlock,
    TableCell,
    TextMarks,
    TextRun,
)
from ..renderers.ooxml_styles import NS, attr
from .docx_xml import FormulaAndMediaExtractor, iter_body_nodes
from ..renderers.word_markers import has_markers, restore_markers


def _text(node):
    control = {qn("w:br"): "\n", qn("w:cr"): "\n", qn("w:tab"): "\t"}
    return "".join(
        (el.text or "") if el.tag == qn("w:t") else control.get(el.tag, "")
        for el in node.iter()
    )


def _text_run(run):
    font = run.font
    rgb = font.color.rgb
    return TextRun(
        text=run.text,
        marks=TextMarks(
            bold=bool(run.bold),
            italic=bool(run.italic),
            underline=bool(run.underline),
            strike=bool(font.strike),
            superscript=bool(font.superscript),
            subscript=bool(font.subscript),
            color_hex=str(rgb) if rgb is not None else None,
            emphasis_dot=bool(run._r.xpath('./w:rPr/w:em[@w:val="dot"]')),
        ),
    )


def _inlines(p, media):
    result, numbers, blanks = [], {}, {}
    base = ""
    for element in p._p:
        role = attr(element, "role")
        key = attr(element, "key")
        if role == "blank_number":
            numbers[key] = _text(element)
        elif role == "clue":
            blanks[key].clue = _text(element).removeprefix("(").removesuffix(")")
        elif role == "blank":
            b = BlankNode(
                blank_id=attr(element, "blank_id"),
                width_chars=int(attr(element, "width")),
                question_no=numbers.get(key) or attr(element, "printed_number"),
                answer=_text(element) if attr(element, "filled") == "1" else "",
            )
            result.append(b)
            blanks[key] = b
        elif role == "base":
            base = _text(element)
        elif role == "annotation":
            ruby = element.find(".//" + qn("w:ruby"))
            result.append(
                AnnotationNode(
                    kind=attr(element, "kind"),
                    base_text=_text(ruby.find(qn("w:rubyBase")))
                    if ruby is not None
                    else base,
                    annotation=_text(ruby.find(qn("w:rt")))
                    if ruby is not None
                    else _text(element),
                    raw_text=attr(element, "raw", ""),
                    source_font=attr(element, "font", ""),
                )
            )
            base = ""
        elif role == "math" or element.tag in (qn("m:oMath"), qn("m:oMathPara")):
            formula = MathNode(
                display_mode=attr(element, "display") == "1",
                is_chemistry=attr(element, "chem") == "1",
                needs_formula_ocr=attr(element, "ocr") == "1",
            )
            if element.tag in (qn("m:oMath"), qn("m:oMathPara")):
                source = element
                if attr(element, "xml_kind") == "oMath" and element.tag == qn(
                    "m:oMathPara"
                ):
                    nested = element.find(qn("m:oMath"))
                    if nested is not None:
                        source = nested
                omml = deepcopy(source)
                for name in list(omml.attrib):
                    if name.startswith("{" + NS + "}"):
                        del omml.attrib[name]
                etree.cleanup_namespaces(omml)
                formula.raw_omml = etree.tostring(omml, encoding="unicode")
                formula.latex = attr(element, "latex", "")
            elif element.find(".//" + qn("w:drawing")) is not None:
                formula.fallback_asset_id = media.read(element, p.part).asset_id
                formula.latex = attr(element, "latex", "")
            else:
                formula.latex = _text(element)
            result.append(formula)
        elif role == "math_preview":
            result[-1].fallback_asset_id = media.read(element, p.part).asset_id
        elif role not in ("label", "separator", "question_number") and element.tag == qn("w:r"):
            drawing = element.find(".//" + qn("w:drawing"))
            if drawing is not None:
                img = media.read(drawing, p.part)
                if img is None:
                    continue
                props = drawing.find(".//" + qn("wp:docPr"))
                img.alt = props.get("descr", "") if props is not None else ""
                if attr(element, "width_set") == "0":
                    img.width_mm = None
                if attr(element, "height_set") == "0":
                    img.height_mm = None
                result.append(img)
            else:
                result.append(_text_run(Run(element, p)))
    return result


def _data_table(table, media):
    rows, seen = [], set()
    grid = [row.cells for row in table.rows]
    for i, row in enumerate(grid):
        cells = []
        for j, c in enumerate(row):
            if c._tc in seen:
                continue
            seen.add(c._tc)
            if attr(c._tc, "role") != "cell" and not c.text:
                continue
            span = 1
            while (
                i + span < len(grid)
                and j < len(grid[i + span])
                and grid[i + span][j]._tc is c._tc
            ):
                span += 1
            inlines = []
            for pi, p in enumerate(c.paragraphs):
                if pi:
                    inlines.append(TextRun(text="\n"))
                inlines.extend(_inlines(p, media))
            cells.append(
                TableCell(
                    inlines=inlines,
                    rowspan=span,
                    colspan=c._tc.grid_span,
                    is_header=attr(c._tc, "header") == "1",
                )
            )
        rows.append(cells)
    return TableBlock(rows=rows)


def is_native(doc):
    return has_markers(doc) or any(
        attr(p._p, "role") == "paper" for p in doc.paragraphs
    )


def read_native(doc, assets):
    if not is_native(doc):
        return None
    restore_markers(doc)
    ast = ExamDocumentAST()
    owners = {"paper": ast}
    media = FormulaAndMediaExtractor(assets)
    for item in iter_body_nodes(doc):
        el = item._element
        role = attr(el, "role")
        owner = owners.get(attr(el, "owner"))
        key = attr(el, "key")
        if role == "paper":
            ast.metadata = PaperMetadata(
                title=item.text, subject=attr(el, "subject"), source=attr(el, "source")
            )
        elif role == "paper_instruction":
            ast.metadata.instructions.append(item.text)
        elif role == "section":
            section = SectionNode(title=item.text)
            ast.sections.append(section)
            owners[key] = section
        elif role == "warning":
            ast.parse_warnings.append(
                ParseWarning(message=item.text, location=attr(el, "location", ""))
            )
        elif role == "question" and owner is not None:
            q = QuestionNode(
                number=attr(el, "embedded_number") or item.text.removesuffix(". "),
                anchor_blank_id=attr(el, "anchor"),
                type=attr(el, "kind"),
                subtype=attr(el, "subtype", ""),
            )
            (
                owner.questions
                if isinstance(owner, SectionNode)
                else owner.sub_questions
            ).append(q)
            owners[key] = q
            if attr(el, "inline_stem") == "1":
                q.blocks.append(ParagraphBlock(inlines=_inlines(item, media)))
        elif role == "analysis" and isinstance(owner, QuestionNode):
            field = attr(el, "field")
            value = "".join(r.text for r in item.runs if attr(r._r, "role") != "label")
            if field in ("knowledge_tags", "scoring_rubric"):
                getattr(owner.analysis, field).append(value)
            elif field in ("answer", "difficulty", "explanation"):
                setattr(owner.analysis, field, value)
        elif role == "extra" and isinstance(owner, QuestionNode):
            owner.extra = json.loads(item.text)
        elif role == "options" and isinstance(owner, QuestionNode):
            for row in item.rows:
                for cell in row.cells:
                    for p in cell.paragraphs:
                        if attr(p._p, "role") == "option":
                            for run in p.runs:
                                if attr(run._r, "role") == "question_number":
                                    owner.number = run.text
                            label = "".join(
                                r.text for r in p.runs if attr(r._r, "role") == "label"
                            )
                            owner.options.append(
                                OptionItem(label=label, inlines=_inlines(p, media))
                            )
        elif (
            role in ("paragraph", "table", "image", "stimulus", "answer_box")
            and owner is not None
        ):
            if role == "paragraph":
                block = ParagraphBlock(inlines=_inlines(item, media))
            elif role == "table":
                block = _data_table(item, media)
            elif role == "image":
                position = (
                    "right"
                    if el.find(".//" + qn("wp:anchor")) is not None
                    else (
                        "center"
                        if item.alignment == WD_ALIGN_PARAGRAPH.CENTER
                        else "inline"
                    )
                )
                block = ImageBlock(
                    image=_inlines(item, media)[0], float_position=position
                )
            elif role == "stimulus":
                before = attr(el, "before")
                block = StimulusBlock(
                    title=item.text,
                    kind=attr(el, "kind"),
                    before_question_index=int(before) if before is not None else None,
                )
                owners[key] = block
            else:
                kind = attr(el, "kind")
                cols = (
                    len(item.columns)
                    if kind in ("essay_grid", "grid")
                    else int(attr(el, "columns"))
                )
                block = AnswerBoxBlock(kind=kind, rows=len(item.rows), columns=cols)
            slot = attr(el, "slot", "blocks")
            if slot == "answer_box":
                owner.answer_box = block
            elif slot == "unparsed":
                ast.unparsed_blocks.append(block)
            elif slot in ("stimuli", "blocks", "side_media"):
                getattr(owner, slot).append(block)
        elif role is None and hasattr(item, "runs") and item.text:
            ast.unparsed_blocks.append(ParagraphBlock(inlines=_inlines(item, media)))
            ast.parse_warnings.append(
                ParseWarning(message="新增段落待确认归属", location=item.text[:24])
            )
    return ast
