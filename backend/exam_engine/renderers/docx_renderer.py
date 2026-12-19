"""Render each field to ordinary Word paragraphs, runs and tables."""

from itertools import count
from collections import defaultdict
import re
import json
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt, RGBColor
from docx.oxml.ns import qn

from ..assets import AssetStore
from ..ast_schema import InlineImageNode
from .config import RenderConfig
from .word_markers import persist_markers
from .ooxml_styles import (
    RED,
    apply_marks,
    child,
    insert_picture,
    mark,
    native_math,
    style_row,
)


class DocxExamRenderer:
    def __init__(self, assets=None):
        self.assets = assets if assets is not None else AssetStore()

    def render(self, ast, path, config=None):
        writer = _Writer(self.assets, config or RenderConfig())
        writer.paper(ast)
        persist_markers(writer.doc)
        path = Path(path)
        writer.doc.save(path)
        return path


class _Writer:
    def __init__(self, assets, config):
        self.assets = assets
        self.config = config
        self.teacher = config.mode == "teacher"
        self.doc = Document()
        self.ids = count(1)
        section = self.doc.sections[0]
        w, h = (210, 297) if config.paper_size == "A4" else (250, 353)
        section.page_width, section.page_height = Mm(w), Mm(h)
        section.left_margin = section.right_margin = Mm(20)
        section.gutter = Mm(config.gutter_mm)
        section.header.paragraphs[0].text = config.header
        section.footer.paragraphs[0].text = config.footer
        if not config.footer:
            footer = section.footer.paragraphs[0]
            footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
            footer.add_run("第 ")
            child(footer._p, "w:fldSimple", **{"w:instr":"PAGE"})
            footer.add_run(" 页 / 共 ")
            child(footer._p, "w:fldSimple", **{"w:instr":"NUMPAGES"})
            footer.add_run(" 页")
        title_style = self.doc.styles["Title"]
        title_style.font.color.rgb = RGBColor.from_string("202020")
        borders = title_style.element.xpath("./w:pPr/w:pBdr")
        for border in borders:
            border.getparent().remove(border)
        normal = self.doc.styles["Normal"]
        normal.font.size = Pt(11)
        normal.paragraph_format.line_spacing = 1.3
        normal.paragraph_format.space_after = Pt(4)
        normal.font.name = "Cambria"
        normal.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")

    def paper(self, ast):
        meta = ast.metadata
        title = self.doc.add_paragraph(meta.title, style="Title")
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        mark(title._p, "paper", subject=meta.subject, source=meta.source)
        for instruction in meta.instructions:
            mark(self.doc.add_paragraph(instruction)._p, "paper_instruction")
        for section in ast.sections:
            key = str(next(self.ids))
            heading = self.doc.add_heading(section.title, 1)
            mark(heading._p, "section", key=key)
            positions = defaultdict(list)
            for stimulus in section.stimuli:
                positions[
                    min(stimulus.before_question_index or 0, len(section.questions))
                ].append(stimulus)
            for index in range(len(section.questions) + 1):
                for stimulus in positions[index]:
                    self.block(stimulus, key, "stimuli")
                if index < len(section.questions):
                    self.question(section.questions[index], key)
        if self.teacher:
            for block in ast.unparsed_blocks:
                self.block(block, "paper", "unparsed")
            for warning in ast.parse_warnings:
                p = self.doc.add_paragraph(warning.message)
                mark(p._p, "warning", location=warning.location)

    def question(self, q, owner):
        key = str(next(self.ids))
        p = self.doc.add_paragraph()
        p.paragraph_format.keep_with_next = True
        compact = bool(q.anchor_blank_id and q.options and self.config.option_columns)
        implicit = compact or (q.anchor_blank_id and not q.options and not self.teacher)
        mark(
            p._p,
            "question",
            key=key,
            owner=owner,
            kind=q.type,
            subtype=q.subtype,
            anchor=q.anchor_blank_id,
            embedded_number=q.number,
            inline_stem=int(bool(not implicit and q.blocks and q.blocks[0].type == "paragraph")),
        )
        if implicit:
            # The printed number is already part of the passage.
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.line_spacing = Pt(1)
            p.paragraph_format.keep_with_next = False
        else:
            number = p.add_run(q.number)
            number.bold = True
            mark(number._r, "question_number")
            mark(p.add_run(". ")._r, "separator")
        blocks = q.blocks
        if not implicit and blocks and blocks[0].type == "paragraph":
            self.inlines(p, blocks[0].inlines)
            p.paragraph_format.keep_together = True
            blocks = blocks[1:]
            p.paragraph_format.keep_with_next = bool(q.options or (blocks and blocks[0].type == "image") or (not blocks and q.side_media))
        for block in blocks:
            self.block(block, key)
        if q.options and q.blocks and q.blocks[-1].type == "paragraph":
            self.doc.paragraphs[-1].paragraph_format.keep_with_next = True
        for image in q.side_media:
            self.block(image, key, "side_media")
        if q.options:
            longest = max(sum(len(getattr(node,"text",getattr(node,"latex",""))) for node in opt.inlines) for opt in q.options)
            cols = min((4 if longest <= 10 else 2 if longest <= 32 else 1) if self.config.option_columns else 1, len(q.options))
            table = self.doc.add_table(
                rows=(len(q.options) + cols - 1) // cols, cols=cols
            )
            mark(table._tbl, "options", owner=key)
            for row in table.rows:
                style_row(row)
            for i, opt in enumerate(q.options):
                para = table.cell(i // cols, i % cols).paragraphs[0]
                para.paragraph_format.keep_with_next = i // cols < len(table.rows) - 1
                para.paragraph_format.left_indent = Mm(5)
                para.paragraph_format.first_line_indent = Mm(-5)
                mark(para._p, "option")
                if compact and i == 0:
                    mark(para.add_run(q.number)._r, "question_number")
                    mark(para.add_run(". ")._r, "separator")
                mark(para.add_run(opt.label)._r, "label")
                mark(para.add_run(". ")._r, "separator")
                self.inlines(para, opt.inlines)
        if q.answer_box:
            self.block(q.answer_box, key, "answer_box")
        for sub in q.sub_questions:
            self.question(sub, key)
        if self.teacher:
            fields = (
                ("answer", "答案"),
                ("scoring_rubric", "采分点"),
                ("knowledge_tags", "考点"),
                ("explanation", "解析"),
                ("difficulty", "难度"),
            )
            for field, title in fields:
                value = getattr(q.analysis, field)
                for item in (
                    value if isinstance(value, list) else ([value] if value else [])
                ):
                    para = self.doc.add_paragraph()
                    mark(para._p, "analysis", owner=key, field=field)
                    child(para._p.get_or_add_pPr(), "w:shd", **{"w:fill": "FFF8E7"})
                    mark(para.add_run(f"【{title}】")._r, "label")
                    for part in re.split(r"(\$[^$\n]+\$)", item):
                        if len(part)>2 and part.startswith("$") and part.endswith("$"):
                            from tutoros.math_omml import append_equation
                            append_equation(para, part[1:-1])
                        elif part:
                            run = para.add_run(part)
                            if field == "answer":
                                run.font.color.rgb = RED
            if q.extra:
                para = self.doc.add_paragraph(json.dumps(q.extra, ensure_ascii=False))
                mark(para._p, "extra", owner=key)

    def inlines(self, p, nodes, floating=False):
        preceding_text = ""
        for n in nodes:
            if n.type == "text":
                preceding_text = (preceding_text + n.text)[-40:]
                apply_marks(p.add_run(n.text), n.marks)
            elif n.type == "inline_image":
                r = p.add_run()
                mark(
                    r._r,
                    "image",
                    width_set=int(n.width_mm is not None),
                    height_set=int(n.height_mm is not None),
                )
                insert_picture(r, n, self.assets, floating)
            elif n.type == "blank":
                key = str(next(self.ids))
                printed = n.question_no and re.search(
                    r"[（(]" + re.escape(n.question_no) + r"[）)]\s*$", preceding_text
                )
                preceding_text = ""
                if n.question_no is not None and not printed:
                    mark(p.add_run(n.question_no)._r, "blank_number", key=key)
                filled = self.teacher and bool(n.answer)
                r = p.add_run(n.answer if filled else "_" * n.width_chars)
                mark(
                    r._r,
                    "blank",
                    key=key,
                    blank_id=n.blank_id,
                    width=n.width_chars,
                    printed_number=n.question_no if printed else None,
                    filled=int(filled),
                )
                r.underline = True
                if filled:
                    r.font.color.rgb = RED
                if n.clue:
                    mark(p.add_run(f"({n.clue})")._r, "clue", key=key)
            elif n.type == "annotation":
                r = p.add_run()
                mark(
                    r._r, "annotation", kind=n.kind, raw=n.raw_text, font=n.source_font
                )
                if n.kind in ("pinyin", "ruby"):
                    ruby = child(r._r, "w:ruby")
                    props = child(ruby, "w:rubyPr")
                    for tag, val in (
                        ("rubyAlign", "center"),
                        ("hps", "12"),
                        ("hpsRaise", "20"),
                        ("hpsBaseText", "22"),
                        ("lid", "zh-CN"),
                    ):
                        child(props, "w:" + tag, **{"w:val": val})
                    for tag, value in (("rt", n.annotation), ("rubyBase", n.base_text)):
                        child(child(child(ruby, "w:" + tag), "w:r"), "w:t").text = value
                else:
                    if n.base_text:
                        mark(p.add_run(n.base_text)._r, "base")
                        p._p.remove(r._r)
                        p._p.append(r._r)
                    r.text = n.annotation
                    r.font.name = "Charis SIL"
                    fonts = r._r.rPr.rFonts
                    fonts.set(qn("w:eastAsia"), "宋体")
                    fonts.set(qn("w:cs"), "Arial")
                    if n.kind == "footnote_ref":
                        r.font.superscript = True
            elif n.type == "math":
                if n.raw_omml:
                    element = native_math(n.raw_omml)
                    p._p.append(element)
                elif n.fallback_asset_id:
                    run = p.add_run()
                    insert_picture(
                        run, InlineImageNode(asset_id=n.fallback_asset_id), self.assets
                    )
                    element = run._r
                else:
                    from tutoros.math_omml import equation
                    element = equation(n.latex)
                    p._p.append(element)
                mark(
                    element,
                    "math",
                    xml_kind=element.tag.split("}")[-1] if n.raw_omml else None,
                    display=int(n.display_mode),
                    chem=int(n.is_chemistry),
                    ocr=int(n.needs_formula_ocr),
                    latex=n.latex,
                )
                if n.raw_omml and n.fallback_asset_id:
                    run = p.add_run()
                    insert_picture(
                        run, InlineImageNode(asset_id=n.fallback_asset_id), self.assets
                    )
                    mark(run._r, "math_preview")

    def block(self, b, owner, slot="blocks"):
        attrs = {"owner": owner, "slot": slot}
        if b.type == "stimulus":
            key = str(next(self.ids))
            p = self.doc.add_paragraph(b.title)
            p.paragraph_format.keep_with_next = True
            mark(
                p._p,
                "stimulus",
                **attrs,
                key=key,
                kind=b.kind,
                before=b.before_question_index,
            )
            for item in b.blocks:
                self.block(item, key)
                if item.type=="paragraph":
                    self.doc.paragraphs[-1].paragraph_format.keep_with_next = True
        elif b.type == "paragraph":
            p = self.doc.add_paragraph()
            mark(p._p, b.type, **attrs)
            self.inlines(p, b.inlines)
        elif b.type == "image":
            p = self.doc.add_paragraph()
            if b.float_position == "center":
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            mark(p._p, b.type, **attrs)
            self.inlines(p, [b.image], b.float_position == "right")
        elif b.type == "answer_box":
            grid = b.kind in ("grid", "essay_grid")
            t = self.doc.add_table(rows=b.rows, cols=b.columns if grid else 1)
            mark(t._tbl, b.type, **attrs, kind=b.kind, columns=b.columns)
            if grid:
                t.style = "Table Grid"
            for i, row in enumerate(t.rows):
                row.height = Mm(8 if b.kind != "blank" else 12)
                if i == b.rows - 2:
                    for cell in row.cells:
                        cell.paragraphs[0].paragraph_format.keep_with_next = True
                style_row(row)
                if b.kind == "lined":
                    borders = child(row.cells[0]._tc.get_or_add_tcPr(), "w:tcBorders")
                    child(
                        borders,
                        "w:bottom",
                        **{"w:val": "single", "w:sz": "4", "w:color": "909090"},
                    )
        elif b.type == "table":
            occupied = set()
            placements = []
            width = 1
            for i, row in enumerate(b.rows):
                j = 0
                for cell in row:
                    while (i, j) in occupied:
                        j += 1
                    placements.append((i, j, cell))
                    for y in range(i, i + cell.rowspan):
                        for x in range(j, j + cell.colspan):
                            occupied.add((y, x))
                    j += cell.colspan
                    width = max(width, j)
            t = self.doc.add_table(rows=len(b.rows), cols=width)
            t.style = "Table Grid"
            mark(t._tbl, b.type, **attrs)
            for i, row in enumerate(t.rows):
                style_row(row, bool(b.rows[i]) and all(c.is_header for c in b.rows[i]))
            for i, j, cell in placements:
                dest = t.cell(i, j)
                if cell.rowspan > 1 or cell.colspan > 1:
                    dest = dest.merge(
                        t.cell(i + cell.rowspan - 1, j + cell.colspan - 1)
                    )
                mark(dest._tc, "cell", header=int(cell.is_header))
                self.inlines(dest.paragraphs[0], cell.inlines)
