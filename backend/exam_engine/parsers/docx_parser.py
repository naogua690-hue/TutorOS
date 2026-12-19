"""Parse external Word documents without dropping unclassified body content."""

from pathlib import Path
import re
from .word_package import open_document
from docx.table import Table
from ..assets import AssetStore
from ..ast_schema import (
    AnswerAnalysis,
    AnswerBoxBlock,
    BlankNode,
    ExamDocumentAST,
    ImageBlock,
    InlineImageNode,
    OptionItem,
    PaperMetadata,
    ParagraphBlock,
    ParseWarning,
    QuestionNode,
    SectionNode,
    StimulusBlock,
    TextRun,
)
from .docx_xml import iter_body_nodes, NumberingResolver, RunCoalescer, TableClassifier

SECTION = re.compile(
    r"^\s*(?:第[一二三四五六七八九十百\d]+(?:部分|大题)|[一二三四五六七八九十百]+[、．.])"
)
QUESTION = re.compile(r"^\s*(\d{1,3})[．、.)）]\s*(?!\d)")
SUB = re.compile(r"^\s*[(（](\d+)[)）]\s*")
OPTION = re.compile(r"(?:^|\s+)([A-G])[.．、)）]\s*")
CARD = re.compile(
    r"【(答案|参考答案|解析|采分点|考点|评分标准|难度|解析\s*[/／]\s*易错点|易错点|评分参考|参考范文)】"
)
MATERIAL = re.compile(r"^\s*材料[一二三四五六七八九十\d]+")
KEYS = re.compile(r"^\s*(?:参考答案(?:及解析)?|答案与解析|答案解析|答案汇总)\s*[:：]?$")


def classify(text):
    for term, kind in (
        ("多选", "multiple_choice"),
        ("多项选择", "multiple_choice"),
        ("判断", "true_false"),
        ("选择", "single_choice"),
        ("填空", "fill_blank"),
        ("匹配", "matching"),
        ("连线", "matching"),
        ("书面表达", "essay"),
        ("写作", "essay"),
        ("作文", "essay"),
    ):
        if term in text:
            return kind
    return "short_answer"


def linestring(nodes):
    return "".join(n.text if isinstance(n, TextRun) else "\ufffc" for n in nodes)


def slice_nodes(nodes, start, end=None):
    result = []
    pos = 0
    for node in nodes:
        size = len(node.text) if isinstance(node, TextRun) else 1
        left = max(start - pos, 0)
        right = size if end is None else min(end - pos, size)
        if left < right:
            result.append(
                node.model_copy(update={"text": node.text[left:right]})
                if isinstance(node, TextRun)
                else node
            )
        pos += size
    return result


def parse_card(analysis, text):
    fields = {
        "答案": "answer",
        "参考答案": "answer",
        "解析": "explanation",
        "采分点": "scoring_rubric",
        "评分标准": "scoring_rubric",
        "考点": "knowledge_tags",
        "难度": "difficulty",
    }
    pieces = CARD.split(text)
    for key, content in zip(pieces[1::2], pieces[2::2]):
        name = fields.get(key, "scoring_rubric" if key == "评分参考" else "explanation")
        value = getattr(analysis, name)
        if isinstance(value, list):
            value.extend(
                part.strip() for part in re.split(r"[；;\n]", content) if part.strip()
            )
        else:
            setattr(analysis, name, "\n".join(filter(None, [value, content.strip()])))


class DocxParser:
    def __init__(self, assets=None):
        self.assets = (
            assets
            if isinstance(assets, AssetStore)
            else AssetStore(assets or "data/exam_assets")
        )

    def parse(self, path, metadata_hint=None):
        from .native_roundtrip import read_native

        doc, recovered = open_document(path)
        native = read_native(doc, self.assets)
        if native is not None:
            if metadata_hint:
                native.metadata.subject = PaperMetadata.model_validate(
                    metadata_hint
                ).subject
            return native
        meta = PaperMetadata.model_validate(metadata_hint or {})
        supplied_title = bool(meta.title)
        if not meta.title:
            meta.title = doc.core_properties.title or (
                Path(path).stem if isinstance(path, (str, Path)) else ""
            )
        ast = ExamDocumentAST(metadata=meta)
        if recovered:
            ast.parse_warnings.append(
                ParseWarning(
                    message="原 Word 压缩目录损坏，已逐项校验并从原文件内容恢复。"
                )
            )
        reader = RunCoalescer(self.assets)
        tables = TableClassifier(reader)
        numbering = NumberingResolver(doc)
        section = question = parent = material = None
        answer_key = False
        by_number = {}
        blanks = {}
        anchors = {}  # Only the current passage can own a numbered option row.
        teacher_tail = None
        explicit_answer_rows = set()

        def ensure_section():
            nonlocal section
            if section is None:
                section = SectionNode(title="")
                ast.sections.append(section)
            return section

        def add_material(block):
            current = ensure_section()
            anchors.clear()
            block.before_question_index = len(current.questions)
            current.stimuli.append(block)
            return block

        def indexed_options(block):
            if block.type != "table" or not block.rows:
                return False
            groups = []
            for row in block.rows:
                if len(row) < 3:
                    return False
                first = linestring(row[0].inlines)
                label = re.fullmatch(r"\s*(\d+)[.．、)]?\s*", first) or QUESTION.match(first)
                target = anchors.get(label[1]) if label else None
                if not target or target.options or any(q is target for q, _ in groups):
                    return False
                cells = [cell.inlines for cell in row[1:]]
                # Four columns share the first cell between the number and option A.
                if first[label.end():].strip():
                    cells.insert(0, slice_nodes(row[0].inlines, label.end()))
                options = []
                for cell in cells:
                    match = OPTION.match(linestring(cell))
                    if match is None or match[1] != chr(ord("A") + len(options)):
                        return False
                    options.append(
                        OptionItem(
                            label=match[1],
                            inlines=slice_nodes(cell, match.end()),
                        )
                    )
                groups.append((target, options))
            for target, options in groups:
                target.type = "single_choice"
                target.options = options
            return True

        def answer_row():
            if (
                question.answer_box is None
                or question.number not in explicit_answer_rows
            ):
                question.answer_box = AnswerBoxBlock(kind="lined", rows=1)
                explicit_answer_rows.add(question.number)
            else:
                question.answer_box.rows += 1

        def retain(block, index):
            ast.unparsed_blocks.append(block)
            ast.parse_warnings.append(
                ParseWarning(location=str(index), message="未识别结构，已保留原块。")
            )

        for index, p in enumerate(iter_body_nodes(doc), 1):
            if isinstance(p, Table):
                block = tables.read(p)
                if isinstance(block, list):
                    if question is not None:
                        question.options.extend(block)
                        if question.type == "short_answer":
                            question.type = "single_choice"
                    else:
                        for opt in block:
                            retain(
                                ParagraphBlock(
                                    inlines=[
                                        TextRun(text=opt.label + ". "),
                                        *opt.inlines,
                                    ]
                                ),
                                index,
                            )
                elif indexed_options(block):
                    continue
                elif isinstance(block, StimulusBlock):
                    add_material(block)
                elif question is not None and isinstance(block, AnswerBoxBlock):
                    question.answer_box = block
                elif material is not None and block.type == "table":
                    material.blocks.append(block)
                elif question is not None:
                    question.blocks.append(block)
                else:
                    retain(block, index)
                continue
            nodes = reader.read(p)
            if not nodes:
                if question and p._p.xpath("./w:pPr/w:pBdr/w:bottom"):
                    answer_row()
                continue
            raw = linestring(nodes)
            text = raw.strip()
            if section is None:
                if p.style.name == "Title" or text == meta.title:
                    if not supplied_title:
                        meta.title = text
                    continue
                if re.search(
                    r"(?:答题|考试)时间|满分|姓名\s*[:：]|班级\s*[:：]", p.text
                ) or (
                    re.match(r"^(?:根据|阅读|请|从|用|在|选择|按)", text)
                    and re.search(r"填|写出|选择|作答|回答|每空|每题|完成", text)
                ):
                    meta.instructions.append(p.text)
                    continue
            if (
                (p.style.name or "").startswith("Heading")
                and not SECTION.match(text)
                and re.search(r"(?:讲解|速讲|逐题解析)\s*$", text)
            ):
                # The following numbered analysis cards attach to existing questions.
                continue
            numbered_blanks = []
            preceding_text = ""
            for node in nodes:
                if isinstance(node, TextRun):
                    preceding_text = (preceding_text + node.text)[-40:]
                elif isinstance(node, BlankNode):
                    match = re.search(r"[(（](\d+)[)）]\s*$", preceding_text)
                    if match and not node.question_no:
                        node.question_no = match[1]
                    if node.question_no:
                        blanks[node.question_no] = node
                        numbered_blanks.append(node)
                    preceding_text = ""
                else:
                    preceding_text = ""
            if text in {"参考范文", "评分参考", "评分标准", "参考答案及评分标准"}:
                teacher_tail = (
                    "scoring_rubric" if text.startswith("评分") else "explanation"
                )
                continue
            if teacher_tail:
                if SECTION.match(text) or QUESTION.match(text):
                    teacher_tail = None
                else:
                    if question is None:
                        retain(ParagraphBlock(inlines=nodes), index)
                        continue
                    field = getattr(question.analysis, teacher_tail)
                    if isinstance(field, list):
                        field.append(text)
                    else:
                        setattr(question.analysis, teacher_tail, field + "\n" + text)
                    continue
            keyed = QUESTION.match(raw)
            if keyed and CARD.match(raw[keyed.end() :]):
                candidates = by_number.get(keyed[1], [])
                target = candidates[-1] if candidates else None
                if target is None and keyed[1] in blanks:
                    # A passage can contain all numbered blanks in one paragraph.
                    analysis = AnswerAnalysis()
                    parse_card(analysis, raw[keyed.end() :])
                    blanks[keyed[1]].answer = analysis.answer
                    if question:
                        if analysis.explanation:
                            question.analysis.explanation += (
                                "\n" + keyed[1] + ". " + analysis.explanation
                            )
                    continue
                if target:
                    question = target
                    parse_card(target.analysis, raw[keyed.end() :])
                    if target.anchor_blank_id and keyed[1] in blanks:
                        blanks[keyed[1]].answer = target.analysis.answer
                    continue
                retain(ParagraphBlock(inlines=nodes), index)
                continue
            if KEYS.fullmatch(text):
                answer_key = True
                question = None
                continue
            if answer_key:
                parts = list(re.finditer(r"(?:^|\s)(\d+)[.．、)）]\s*", raw))
                if parts:
                    for j, m in enumerate(parts):
                        targets = by_number.get(m[1], [])
                        value = raw[
                            m.end() : parts[j + 1].start()
                            if j + 1 < len(parts)
                            else None
                        ].strip()
                        if len(targets) == 1:
                            question = targets[0]
                            if CARD.search(value):
                                parse_card(question.analysis, value)
                            else:
                                question.analysis.answer = value
                        else:
                            question = None
                            ast.parse_warnings.append(
                                ParseWarning(
                                    location=str(index),
                                    message="卷末答案题号无法唯一匹配。",
                                )
                            )
                            ast.parse_warnings[-1].message += " 原文：" + value
                elif question and CARD.search(text):
                    parse_card(question.analysis, text)
                else:
                    ast.parse_warnings.append(
                        ParseWarning(
                            location=str(index), message="卷末答案需核对。原文：" + text
                        )
                    )
                    if question:
                        question.analysis.explanation += "\n" + text
                continue
            label = numbering.label(p)
            passage = re.fullmatch(r"(?:Passage|Text)\s+(\d+)", text, re.I)
            if passage:
                section = SectionNode(title=text)
                ast.sections.append(section)
                question = parent = None
                material = add_material(StimulusBlock(kind="passage"))
                continue
            subheading = re.fullmatch(r"[A-G]", text)
            instruction = re.match(
                r"^[A-G][.．、)]\s*[\u3400-\u9fff]", text
            ) and re.search(r"阅读|根据|填空|选词|选用|选出|选择|适当形式", text)
            if MATERIAL.match(text) or subheading or instruction:
                material = add_material(
                    StimulusBlock(
                        title=text, kind="passage" if subheading else "material"
                    )
                )
                question = parent = None
                continue
            if (
                SECTION.match(text)
                or (p.style.name or "").startswith("Heading")
                and not QUESTION.match(text)
            ):
                anchors.clear()
                section = SectionNode(title=text)
                ast.sections.append(section)
                question = parent = material = None
                continue
            if CARD.match(text):
                if question:
                    parse_card(question.analysis, text)
                else:
                    # A keyed annotation can follow an embedded blank without
                    # there being a standalone question paragraph.
                    retain(ParagraphBlock(inlines=nodes), index)
                continue
            match = QUESTION.match(raw)
            sub = SUB.match(raw)
            if sub and numbered_blanks and numbered_blanks[0].question_no == sub[1]:
                sub = None  # A gap at the start of a passage is still part of that passage.
            if (
                match
                and question
                and question.type == "essay"
                and match[1] in by_number
            ):
                # Writing prompts often enumerate their requirements from 1 again.
                match = None
            auto = QUESTION.match(label)
            # PDF text rows have a number followed immediately by labelled options.
            target = anchors.get(match[1]) if match else None
            if target and not target.options and (first_option := OPTION.match(raw[match.end():])) and first_option[1] == "A":
                question = target
                question.type = "single_choice"
                nodes = slice_nodes(nodes, match.end())
                raw = linestring(nodes)
            elif match or auto or sub and parent is not None:
                anchors.clear()
                number = (match or auto or sub)[1]
                question = QuestionNode(
                    number=number, type=classify(ensure_section().title)
                )
                if sub and parent is not None and not (match or auto):
                    parent.sub_questions.append(question)
                else:
                    section.questions.append(question)
                    parent = question
                    by_number.setdefault(number, []).append(question)
                nodes = slice_nodes(
                    nodes, (match or sub).end() if (match or sub) else 0
                )
                raw = linestring(nodes)
                material = None
            if not match and not auto and not sub and section is not None:
                if numbered_blanks and (material is None or any(q.options for q in anchors.values())) and (
                    question is None or question.anchor_blank_id
                ):
                    material = add_material(StimulusBlock(kind="passage"))
                    question = parent = None
                for blank in numbered_blanks:
                    if blank.question_no not in anchors:
                        embedded = QuestionNode(
                            number=blank.question_no,
                            type="fill_blank",
                            anchor_blank_id=blank.blank_id,
                        )
                        anchors[embedded.number] = embedded
                        section.questions.append(embedded)
                        by_number.setdefault(embedded.number, []).append(embedded)
            if (
                question
                and len(nodes) == 1
                and isinstance(nodes[0], BlankNode)
                and not nodes[0].question_no
                and nodes[0].width_chars >= 20
            ):
                answer_row()
                continue
            options = list(OPTION.finditer(raw)) if question else []
            if options:
                for j, m in enumerate(options):
                    question.options.append(
                        OptionItem(
                            label=m[1],
                            inlines=slice_nodes(
                                nodes,
                                m.end(),
                                options[j + 1].start()
                                if j + 1 < len(options)
                                else None,
                            ),
                        )
                    )
                nodes = slice_nodes(nodes, 0, options[0].start())
                if question.type == "short_answer":
                    question.type = "single_choice"
            if not nodes:
                continue
            block = ParagraphBlock(inlines=nodes)
            if (
                question
                and len(nodes) == 1
                and isinstance(nodes[0], InlineImageNode)
                and p._p.xpath(".//wp:anchor")
            ):
                question.side_media.append(
                    ImageBlock(image=nodes[0], float_position="right")
                )
            elif question:
                question.blocks.append(block)
                if question.type == "short_answer" and any(
                    isinstance(n, BlankNode) for n in nodes
                ):
                    question.type = "fill_blank"
            elif material:
                material.blocks.append(block)
            elif section:
                material = add_material(StimulusBlock(kind="material", blocks=[block]))
            else:
                retain(block, index)
        for group in ast.sections:
            for q in group.questions:
                if q.answer_box is not None or q.anchor_blank_id or q.options:
                    continue
                if q.type == "essay":
                    q.answer_box = AnswerBoxBlock(kind="lined", rows=9)
                elif q.type == "short_answer" and q.analysis.answer:
                    q.answer_box = AnswerBoxBlock(kind="lined", rows=1)
        return ast

    def extract_layout(self, path):
        from .raw_layout import RawLayoutBlock, RawLayoutDocument
        from ..ast_schema import AnnotationNode, MathNode

        doc, recovered = open_document(path)
        reader = RunCoalescer(self.assets)
        blocks = []
        page = 1
        for node in iter_body_nodes(doc):
            if isinstance(node, Table):
                text = "\n".join(
                    "\t".join(c.text for c in row.cells) for row in node.rows
                )
                blocks.append(RawLayoutBlock(type="table", text=text, page_no=page))
                continue
            kind = (
                "heading"
                if SECTION.match(node.text) or node.style.name.startswith("Heading")
                else "text"
            )
            parts = []

            def flush():
                if parts:
                    blocks.append(
                        RawLayoutBlock(type=kind, text="".join(parts), page_no=page)
                    )
                    parts.clear()

            for item in reader.read(node):
                if isinstance(item, InlineImageNode):
                    flush()
                    blocks.append(
                        RawLayoutBlock(
                            type="image",
                            text=item.alt,
                            asset_id=item.asset_id,
                            page_no=page,
                        )
                    )
                elif isinstance(item, MathNode):
                    flush()
                    blocks.append(
                        RawLayoutBlock(
                            type="math",
                            text=item.latex or item.raw_omml or "",
                            asset_id=item.fallback_asset_id,
                            page_no=page,
                        )
                    )
                elif isinstance(item, AnnotationNode):
                    parts.append(item.base_text + item.annotation)
                elif isinstance(item, BlankNode):
                    parts.append("_" * item.width_chars)
                else:
                    parts.append(item.text)
            flush()
            page += len(node._p.xpath('.//w:br[@w:type="page"]'))
        warnings = [ParseWarning(message="已恢复 Word 压缩目录。")] if recovered else []
        return RawLayoutDocument(
            source="docx_native", blocks=blocks, parse_warnings=warnings
        )
