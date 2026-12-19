"""A finished Word edition and its shared AST. Retain native formatting for Word output."""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from tempfile import TemporaryDirectory
from pathlib import Path

from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from backend.exam_engine.assets import AssetStore
from backend.exam_engine.ast_schema import MathNode, ParagraphBlock, TextRun
from backend.exam_engine.parsers.docx_xml import NumberingResolver, RunCoalescer, TableClassifier
from backend.exam_engine.parsers.word_package import open_document
from backend.exam_engine.renderers.ooxml_styles import native_math
from tutoros_typst.ast import LegacyWordPdfASTAdapter
from tutoros_typst.ast import schema


_LATEX = {"≈": r"\approx ", "ρ": r"\rho ", "Ω": r"\Omega ", "α": r"\alpha ", "β": r"\beta ",
          "π": r"\pi ", "μ": r"\mu ", "θ": r"\theta ", "≤": r"\le ", "≥": r"\ge ", "≠": r"\ne ",
          "−": "-", "→": r"\rightarrow ", "⟶": r"\rightarrow ", "⇌": r"\rightleftharpoons ",
          "⇒": r"\Rightarrow ", "⇐": r"\Leftarrow ", "⇔": r"\Leftrightarrow ",
          "⟹": r"\Rightarrow ", "⟸": r"\Leftarrow ", "⟺": r"\Leftrightarrow ",
          "×": r"\times ", "÷": r"\div ", "{": r"\{", "}": r"\}"}


def _equation(node):
    """Reverse the structural OMML emitted by math_omml without editing the Word XML."""
    tag = node.tag.split("}")[-1]

    def part(name):
        child = node.find(qn("m:" + name))
        if child is None:
            raise ValueError("公式结构不完整。")
        return _equation(child)

    if tag == "r":
        value = "".join(t.text or "" for t in node.findall(qn("m:t")))
        if value and not value.strip("＿"):
            return r"\text{" + value + "}"
        style = node.find(qn("m:rPr") + "/" + qn("m:sty"))
        if style is not None and style.get(qn("m:val")) == "p":
            # OMML uses identical upright runs for units and function names (e.g. min).
            # Preserve that typography without guessing a LaTeX command from the text.
            if any(c.isalpha() for c in value) and not any(c in value for c in r"\{}$#"):
                return r"\mathrm{" + value + "}"
        return _LATEX.get(value, value)
    if tag in ("oMath", "oMathPara", "e", "num", "den", "deg", "sub", "sup"):
        return "".join(_equation(c) for c in node if not c.tag.endswith("Pr"))
    if tag in ("sSub", "sSup", "sSubSup"):
        return (part("e") + ("_{" + part("sub") + "}" if tag != "sSup" else "")
                + ("^{" + part("sup") + "}" if tag != "sSub" else ""))
    if tag == "f":
        return r"\frac{" + part("num") + "}{" + part("den") + "}"
    if tag == "rad":
        degree = part("deg") if node.find(qn("m:deg")) is not None else ""
        return r"\sqrt" + ("[" + degree + "]" if degree else "") + "{" + part("e") + "}"
    if tag == "box":
        return "{" + part("e") + "}"
    if tag == "bar":
        pos = node.find(qn("m:barPr") + "/" + qn("m:pos"))
        cmd = r"\overline" if pos is not None and pos.get(qn("m:val")) == "top" else r"\underline"
        return cmd + "{" + part("e") + "}"
    if tag == "acc":
        chr_node = node.find(qn("m:accPr") + "/" + qn("m:chr"))
        cmd = r"\vec" if chr_node is not None and chr_node.get(qn("m:val")) == "⃗" else r"\hat"
        return cmd + "{" + part("e") + "}"
    if tag == "d":
        props = node.find(qn("m:dPr"))
        bounds = {c.tag: c.get(qn("m:val"), "") for c in props} if props is not None else {}
        left, right = bounds.get(qn("m:begChr"), "("), bounds.get(qn("m:endChr"), ")")
        if left == "{" and not right:
            return part("e").replace("{matrix}", "{cases}")
        return left + part("e") + right
    if tag == "m":
        rows = ["&".join(_equation(cell) for cell in row.findall(qn("m:e"))) for row in node.findall(qn("m:mr"))]
        return r"\begin{matrix}" + r"\\".join(rows) + r"\end{matrix}"
    raise ValueError("外部公式结构不受支持。")


class _EditionRuns(RunCoalescer):
    def read(self, paragraph):
        nodes = super().read(paragraph)
        for node in nodes:
            if isinstance(node, TextRun) and "\t" in node.text:
                # Typst gives literal tab characters zero width.
                node.text = node.text.replace("\t", "　　　")
            elif isinstance(node, MathNode) and node.raw_omml and not node.latex:
                try:
                    node.latex = _equation(native_math(node.raw_omml))
                except ValueError:
                    # Keep the adapter's original fallback for external, unsupported Word objects.
                    pass
        return nodes


@dataclass
class WordEdition:
    ast: schema.UniversalRenderAST
    document: object
    native_blocks: dict
    native_title: object | None = None

    def word(self):
        """Write selected AST blocks in order, retaining fields, styles, native math and images."""
        body=self.document.element.body
        for element in list(body):
            if element.tag!=qn("w:sectPr"):
                body.remove(element)
        if self.native_title is not None:
            body.insert_element_before(self.native_title, "w:sectPr")
        emitted=set()
        for section in self.ast.sections:
            for block in section.children:
                element,original=self.native_blocks[id(block)]
                if original!=block.model_dump():
                    raise ValueError("请在卷稿中修改内容，然后重新生成排版。")
                if element not in emitted:
                    body.insert_element_before(element,"w:sectPr")
                    emitted.add(element)
        stream=BytesIO()
        self.document.save(stream)
        return stream.getvalue()


def read_edition(raw,assets,title=""):
    doc,_=open_document(BytesIO(raw))
    reader=_EditionRuns(AssetStore(assets))
    numbering=NumberingResolver(doc)
    tables=TableClassifier(reader)
    adapter=LegacyWordPdfASTAdapter()
    children,bindings=[],{}
    header_title = title.strip() or doc.core_properties.title or "教学材料"
    native_title = None
    native_identity = False
    printed = doc.core_properties.keywords == "TutorOS/Print:1"
    if printed:
        header_title = doc.core_properties.title or header_title
    for element in doc.element.body:
        if element.tag==qn("w:sectPr"):
            continue
        blocks=[]
        role = ""
        if element.tag == qn("w:tbl") and printed and getattr(Table(element, doc).style, "style_id", "") == "TOSEssay":
            grid = Table(element, doc)
            child = schema.TableBlock(essay_rows=len(grid.rows), essay_columns=len(grid.columns),
                                      essay_cell_mm=round(grid.rows[0].height.mm, 2))
            children.append(child)
            bindings[id(child)] = (element, child.model_dump())
            continue
        if element.tag==qn("w:tbl") and printed and getattr(Table(element,doc).style,"style_id","") in ("TOSCloze", "TOSChoices"):
            # Keep the native four columns as a table; legacy table sniffing would flatten them.
            rows = [[schema.TableCell(inlines=adapter._inlines(
                [node.model_dump(mode="json") for node in reader.read(cell.paragraphs[0])]))
                     for cell in row.cells] for row in Table(element,doc).rows]
            choice = Table(element,doc).style.style_id == "TOSChoices"
            child = schema.TableBlock(rows=rows, cloze_grid=not choice, choice_grid=choice, repeat_header=False)
            children.append(child)
            bindings[id(child)] = (element, child.model_dump())
            continue
        if element.tag==qn("w:tbl"):
            table=tables.read(Table(element,doc))
            blocks=([ParagraphBlock(inlines=[TextRun(text=o.label+". "),*o.inlines]) for o in table]
                    if isinstance(table,list) else [table])
        elif element.tag==qn("w:p"):
            para=Paragraph(element,doc)
            inlines=reader.read(para)
            if printed and (style := getattr(para.style, "style_id", "")).startswith("TOS"):
                role = style[3:]
            # Typst draws the header itself. Keep the native title for Word, including draft warnings.
            if (not children and native_title is None and getattr(para.style, "style_id", "") == "Title"
                    and para.text.strip() and all(isinstance(node, TextRun) for node in inlines)
                    and (not title.strip() or para.text.strip().endswith(header_title))):
                header_title = para.text.strip()
                native_title = element
                continue
            if not children and para.text.lstrip().startswith(("姓名：", "姓名:")) and "班级" in para.text:
                native_identity = True
            label=numbering.label(para)
            if label:
                inlines.insert(0,TextRun(text=label+" "))
            blocks=[ParagraphBlock(inlines=inlines)]
        converted=[node for block in blocks for node in adapter._blocks(block.model_dump(mode="json"))]
        # A blank line, native section break or other Word object still occupies a position.
        for child in converted or [schema.ParagraphBlock(inlines=[])]:
            if role and isinstance(child, schema.ParagraphBlock):
                # Preserve run boundaries. The legacy reader joins the first form label to the title.
                if role in ("Header", "Section") and len(para.runs) == 2:
                    child.inlines = [schema.TextRun(text=run.text) for run in para.runs]
                child.print_role = role
                child.page_break_before = bool(para.paragraph_format.page_break_before)
                child.keep_next = bool(para.paragraph_format.keep_with_next)
            children.append(child)
            bindings[id(child)]=(element,child.model_dump())
    if not children and native_title is not None:
        placeholder = schema.ParagraphBlock(inlines=[])
        children.append(placeholder)
        bindings[id(placeholder)] = (native_title, placeholder.model_dump())
        native_title = None
    measures = None
    if printed:
        # The native styles are the single source for both print targets.
        try:
            sec = doc.sections[0]
            measures = schema.PrintMeasures(x_mm=round(sec.left_margin.mm, 2), y_mm=round(sec.top_margin.mm, 2),
                answer_mm=round(doc.styles["TOSLine"].paragraph_format.line_spacing.mm, 2),
                title_pt=doc.styles["TOSHeader"].font.size.pt, section_pt=doc.styles["TOSSection"].font.size.pt,
                article_pt=doc.styles["TOSArticle"].font.size.pt)
        except (AttributeError, KeyError, IndexError, ValueError):
            measures = schema.PrintMeasures()
    ast=schema.UniversalRenderAST(document_id=sha256(raw).hexdigest()[:16],
        header=schema.DocumentHeader(title=header_title,subject=doc.core_properties.subject if printed else "",
             show_student_info_bar=not (native_identity or printed), integrated_header=printed, print_measures=measures),
        sections=[schema.SectionBlock(number="",title="",children=children)])
    return WordEdition(ast,doc,bindings,native_title)


def render_saved_word(raw):
    with TemporaryDirectory(prefix="tutoros-edition-") as folder:
        return read_edition(raw,Path(folder)).word()
