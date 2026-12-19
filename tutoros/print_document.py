"""Print the frozen paper snapshot. Native paragraph roles survive conversion to the PDF AST."""
from io import BytesIO
from itertools import groupby
from copy import deepcopy
import re

from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt

from tutoros.docx_export import paper_text, setup_document, table
from tutoros.paper_figures import figure as _figure, passage_payload
from tutoros.math_documents import _question_parts, _stem_blocks
from tutoros.math_omml import append_equation, stack_legacy_fractions
from tutoros.paper_layout import _scale_math
from tutoros.paper_document import groups
from tutoros.print_rules import (ESSAY_CELL_MM, ESSAY_COLUMNS, answer_area, essay_cell_mm,
                                 print_profile, section_break)
from tutoros.word_rich import rich_text


def filename(subject, title, audience, extension):
    def clean(s):
        return re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "", s).strip(" .")[:72]
    label = {"student": "学生卷", "teacher": "教师版", "teacher_quick": "教师速讲版",
             "error_notebook": "错题本"}.get(audience, "教师版")
    return f"{clean(subject) or '综合'}_{clean(title) or '练习'}_{label}.{extension}"


def _native(text, style):
    """Format unambiguous unmarked formulae as well as the model's delimited math."""
    # Match complete commands only and consume existing delimiters first.
    arg = r"\{(?:[^{}\n$]|\{[^{}\n$]*\})+\}"
    text = re.sub(r"(?<!\\)\${1,2}[^$\n]+\${1,2}|(?<!\\)\\(?:frac" + arg + arg + "|mathrm" + arg + ")",
                  lambda m: m[0] if m[0].startswith("$") else "$" + m[0] + "$", text)
    if not style.get("equations"):
        return text
    from tutoros.subject_rules import normalize_option
    def math(source):
        source = re.sub(r"\\mathrm\{\s*\^\{?\\circ\}?\s*C\}", "℃", source)
        source = re.sub(r"_{3,}", lambda m: r"\text{＿＿＿＿}", source)
        if style.get("chemistry"):
            # Apply a subscript to the atom, not to an entire literal 'CaCO3' run.
            source = re.sub(r"\\mathrm\{((?:[A-Z][a-z]?\d*)+)\}",
                lambda m: r"\ce{" + m[1] + "}" if re.search(r"\d", m[1]) else m[0], source)
            source = re.sub(r"(?<![\\A-Za-z{])((?:[A-Z][a-z]?\d*){2,})(?![A-Za-z}])",
                lambda m: r"\ce{" + m[0] + "}" if re.search(r"\d", m[0]) else m[0], source)
            source = re.sub(r"(?<=\d)\s*(m/s|km/h|kg|cm|mm|kW|kJ|mL|[gmsVAWJN])\b",
                            lambda m: r"\,\mathrm{" + m[1] + "}", source)
        source = re.sub(r"\\(?:left|right)(?=[()\[\]])", "", source)
        source = re.sub(r"(?<!\\)\b(sin|cos|tan|log|ln)(?=\s|[({])", r"\\\1", source)
        return "$" + stack_legacy_fractions(source) + "$"

    def convert(m):
        raw = m[0]
        if raw.startswith("$"):
            return math(raw.strip("$"))
        return normalize_option(raw, chemistry=style.get("chemistry", False))

    return re.sub(r"(?<!\\)\${1,2}[^$\n]+\${1,2}|(?<![a-zA-Z0-9\\])(?:[A-Za-z0-9]+\^-?\d+|"
                  r"(?:√|sqrt)\d+|(?:[A-Z][a-z]?[₀-₉\d]*){1,5}[₀-₉\d]+|[a-zA-Z0-9]+/[0-9]+)(?![a-zA-Z0-9])",
                  convert, text)


def _styles(doc, profile):
    normal = doc.styles["Normal"]
    normal.font.size = Pt(profile["body_pt"])
    fmt = normal.paragraph_format
    fmt.line_spacing = Pt(profile["line_pt"])
    fmt.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
    fmt.space_before, fmt.space_after = Pt(0), Pt(profile["gap_pt"])
    fmt.widow_control = True
    for role in ("Header", "Section", "Direction", "Passage", "Article", "Prose", "Poem", "Material",
                 "Stem", "Option", "Part", "Answer", "Analysis", "Criterion", "Line", "Space", "Working"):
        style = doc.styles.add_style("TOS" + role, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = normal
        fmt = style.paragraph_format
        if role in {"Header", "Section", "Article", "Direction"}:
            fmt.keep_with_next = True
            if role != "Direction":
                style.font.bold = False  # Blackface already provides the CJK heading weight.
                size = {"Header": "title_pt", "Section": "section_pt", "Article": "article_pt"}[role]
                style.font.size = Pt(profile[size])
                style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "黑体")
                fmt.space_before = Pt(9 if role == "Section" else 5)
                fmt.space_after = Pt(5 if role != "Header" else 8)
        if role in {"Header", "Article", "Poem"}:
            fmt.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if role in {"Direction", "Analysis", "Criterion"}:
            style.font.size = Pt(profile["direction_pt"])
        if role in {"Prose", "Passage"}:
            fmt.first_line_indent = Pt(profile["indent"] * profile["body_pt"])
        if role in {"Stem", "Answer"}:
            fmt.space_before = Pt(7 if role == "Answer" else 5)
        if role in {"Material", "Criterion", "Option", "Part", "Analysis"}:
            fmt.left_indent = Mm(6)
        if role in {"Analysis", "Criterion"}:
            fmt.space_after = Pt(2)
            fmt.line_spacing = Pt(18)
            fmt.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
        if role == "Option":
            fmt.space_after = Pt(0)
            fmt.line_spacing = Pt(18)
            fmt.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
        if role in {"Line", "Space", "Working"}:
            fmt.space_after = Pt(0)
            fmt.line_spacing = Mm(profile["answer_mm"])
            fmt.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    for name in ("TOSCloze", "TOSChoices", "TOSEssay"):
        doc.styles.add_style(name, WD_STYLE_TYPE.TABLE)


def _choice_columns(options):
    """Conservative advance in half-em units. Long choices keep the full measure."""
    if len(options) != 4 or any("\n" in o for o in options):
        return 1
    def span(o):
        plain = re.sub(r"\\(?:frac|mathrm|text)|[$}{]", "", o)
        return sum(1 if c.isascii() else 2 for c in plain)
    limit = max(map(span, options))
    return 4 if limit <= 13 else 2 if limit <= 32 else 1


def _choice_grid(doc, options, columns, profile):
    grid = doc.add_table(rows=4 // columns, cols=columns, style="TOSChoices")
    grid.autofit = False
    section = doc.sections[0]
    width = (section.page_width - section.left_margin - section.right_margin) // columns
    for col in grid.columns:
        col.width = width
    for j, row in enumerate(grid.rows):
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for k, cell in enumerate(row.cells):
            i = j * columns + k
            cell.width = width
            line = cell.paragraphs[0]
            line.paragraph_format.keep_together = True
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            line.paragraph_format.line_spacing = Pt(18)
            line.paragraph_format.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
            line.paragraph_format.keep_with_next = j + 1 < len(grid.rows)
            line.paragraph_format.space_after = Pt(1)
            line.add_run("ABCD"[i] + ".\u00a0")
            rich_text(line, _native(paper_text(options[i]), profile))


def _cloze_grid(doc, rows, start, profile):
    """No tabs or auto-fit. The number is part of the left cell, not a fifth option."""
    columns = profile["columns"]
    grid = doc.add_table(rows=len(rows), cols=columns, style="TOSCloze")
    grid.autofit = False
    section = doc.sections[0]
    width = (section.page_width - section.left_margin - section.right_margin) // columns
    for col in grid.columns:
        col.width = width
    for no, (row, q) in enumerate(zip(grid.rows, rows), start):
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for n, (cell, option) in enumerate(zip(row.cells, q["options"])):
            cell.width = width
            line = cell.paragraphs[0]
            line.paragraph_format.space_after = Pt(1)
            line.paragraph_format.keep_together = True
            line.paragraph_format.keep_with_next = len(rows) <= 16 and no+1 < start+len(rows)
            prefix = (str(no).rjust(2, "\u2007") + ".  ") if not n else ""
            rich_text(line, prefix + "ABCD"[n] + ". " + option)


def _essay_grid(doc, rows, cell_mm):
    # Equal square cells. Fixed row heights prevent font metrics from pushing out the last row.
    grid = doc.add_table(rows=rows, cols=ESSAY_COLUMNS, style="TOSEssay")
    grid.alignment = WD_TABLE_ALIGNMENT.CENTER
    grid.autofit = False
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        edge = OxmlElement("w:" + side)
        for key, value in {"val": "single", "sz": "4", "color": "999999"}.items():
            edge.set(qn("w:" + key), value)
        borders.append(edge)
    grid._tbl.tblPr.append(borders)
    for col in grid.columns:
        col.width = Mm(cell_mm)
    for row in grid.rows:
        row.height = Mm(cell_mm)
        row.height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
        for cell in row.cells:
            cell.width = Mm(cell_mm)


def _space(doc, count, *, working=False, follow=False):
    for index in range(count):
        p = doc.add_paragraph(style="TOSWorking" if working and not index else "TOSSpace" if working else "TOSLine")
        if working and not index:
            p.add_run("解：")
        else:
            p.add_run("\u00a0")
        if not working:
            # Each paragraph needs a between border as well as a bottom border in Word.
            border = OxmlElement("w:pBdr")
            for side in ("bottom", "between"):
                edge = OxmlElement("w:" + side)
                for key, value in {"val": "single", "sz": "4", "color": "777777", "space": "1"}.items():
                    edge.set(qn("w:" + key), value)
                border.append(edge)
            p._p.get_or_add_pPr().append(border)
        p.paragraph_format.keep_with_next = follow or (index < count - 1 and (count <= 8 or index == 0 or index == count - 2))


def _passage(doc, body, title, kind, index, first, profile):
    if kind == "reading":
        doc.add_paragraph(chr(65 + index), "TOSArticle")
    if kind in ("cloze", "grammar", "word_bank", "translation"):
        def replace(m):
            n = first + int(m[1] or m[2] or m[3]) - 1
            return f"___{n}___" if kind == "cloze" else f"({n}) __________"
        body = re.sub(r"(?:[（(](\d+)[)）]\s*_{2,}|_{2,}(\d+)_{2,}|\[\[(\d+)\]\])", replace, body)
    lines = [s.strip() for s in body.splitlines() if s.strip()]
    count = 0
    for pos, line in enumerate(lines):
        role = "Passage"
        if profile.get("numbered_paragraphs"):
            if "现代文" in title:
                if pos == 0 and len(lines) > 1 and len(line) < 24 and not re.search(r"[，。？！①]", line):
                    role = "Article"
                else:
                    role = "Prose"
                    count += 1
                    if not re.match(r"[①-⑳]|^（\d+）", line):
                        line = (chr(0x245F + count) if count <= 20 else f"（{count}）") + line
            elif "古诗" in title and len(line) < 45:
                role = "Poem"
        p = doc.add_paragraph(style="TOS" + role)
        if role == "Passage" and kind in ("reading", "cloze", "grammar"):
            p.paragraph_format.first_line_indent = Pt(2 * profile["body_pt"])
        rich_text(p, _native(line, profile))
        wrap = OxmlElement("w:wordWrap")
        wrap.set(qn("w:val"), "1")
        p._p.get_or_add_pPr().append(wrap)
        if role == "Article" or (role == "Poem" and pos < len(lines) - 1):
            p.paragraph_format.keep_with_next = True


def _picture(p, db, payload, block, subject_id):
    from PIL import Image
    raw = _figure(db, payload, block, subject_id=subject_id)
    with Image.open(BytesIO(raw)) as img:
        scale = min(85 / img.width, 32 / img.height)
        pic = p.add_run().add_picture(BytesIO(raw), width=Mm(img.width * scale))
        pic._inline.docPr.set("descr", block.get("alt", "题图"))
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER


def _student(doc, db, no, q, score, kind, profile, *, direction="", subsequent=False):
    payload = q.get("payload") or {}
    stem, parts = _question_parts(paper_text(q["stem"]), payload.get("subparts", []))
    options = q.get("options")
    if len(parts) == 1 and (options or kind == "fill"):
        if parts[0]["text"].strip() not in stem:
            stem += parts[0]["text"]
        parts = []
    if len(parts) == 1 and parts[0]["text"].strip() in stem:
        parts = []
    area, lines = answer_area(q, kind, profile)
    short = area in ("lines", "working") and kind != "writing"
    if profile.get("materials"):
        stem = re.sub(r"(?<!^)(?<!\n)(?=材料[一二三四五六七八九十\d]+[：:])", "\n", stem)
    if kind == "choice" and not re.search(r"[（(][\s　]*[）)]|_{2,}|[?？:：]$", stem):
        stem += "（　　）"
    if kind == "fill" and not parts and not re.search(r"_{2,}|[（(]\s+[）)]|\\underline", stem):
        stem += "　________"
    head = f"{no}.\u00a0" if score is None else f"{no}.（{score:g} 分）"
    chain = []
    for block in _stem_blocks(stem):
        if not isinstance(block, str):
            if head:
                chain.append(doc.add_paragraph(head, "TOSStem"))
                head = ""
            columns, data = block
            table(doc, columns, data, [min(4.2, 17 / len(columns))] * len(columns), centered=True)
            continue
        for line in block.splitlines():
            if not line.strip():
                continue
            material = profile.get("materials") and re.match(r"材料[一二三四五六七八九十\d]+", line)
            p = doc.add_paragraph(style="TOSMaterial" if material else "TOSStem")
            if head:
                p.add_run(head).bold = True
                head = ""
            rich_text(p, _native(line.strip(), profile), blank_width=9)
            chain.append(p)
    if head:
        chain.append(doc.add_paragraph(head, "TOSStem"))
    for block in payload.get("content", []):
        p = doc.add_paragraph(style="TOSStem")
        if block["type"] == "text":
            rich_text(p, _native(paper_text(block["text"]), profile))
        elif block["type"] == "math":
            append_equation(p, stack_legacy_fractions(block["source"]))
        elif block["type"] == "image":
            _picture(p, db, payload, block, q["subject_id"])
        chain.append(p)
    if subsequent and area == "essay_grid" and chain:
        chain[0].paragraph_format.page_break_before = True
    columns = _choice_columns(options) if options else 1
    if options and columns == 1:
        for i, opt in enumerate(options):
            p = doc.add_paragraph(style="TOSOption")
            p.add_run(chr(65 + i) + ".\u00a0")
            rich_text(p, _native(paper_text(opt), profile))
            chain.append(p)
    compact = short and lines <= 8 and len(stem) + sum(len(part["text"]) for part in parts) <= 360 and len(parts) <= 3
    for i, p in enumerate(chain):
        p.paragraph_format.keep_together = len(p.text) <= 360
        p.paragraph_format.keep_with_next = len(stem) <= 360 and bool(columns > 1 or (options and i < len(chain)-1) or
            compact or (parts and profile.get("materials") and len(stem) <= 360) or
            (i == len(chain)-1 and (parts or short or kind == "writing")))
    if columns > 1:
        _choice_grid(doc, options, columns, profile)

    from tutoros.print_rules import part_lines
    allocations = part_lines(parts, lines) if short else []
    for i, part in enumerate(parts, 1):
        p = doc.add_paragraph(style="TOSPart")
        if len(parts) > 1:
            p.add_run(f"（{i}）").bold = True
        body = re.sub(r"^\s*[(（]\d+[)）]\s*", "", part["text"])
        if part.get("points"):
            body = re.sub(rf"[（(]\s*{re.escape(str(part['points']))}\s*分\s*[）)]\s*$", "", body)
        rich_text(p, _native(body, profile))
        if part.get("points") and len(parts) > 1:
            p.add_run(f"（{part['points']:g}\u00a0分）").bold = True
        p.paragraph_format.keep_together = len(body) <= 360
        p.paragraph_format.keep_with_next = True
        if short:
            _space(doc, allocations[i-1], working=area == "working", follow=compact and lines <= 8 and i < len(parts))
    if area == "essay_grid":
        height = essay_cell_mm(stem, direction, profile, lines)
        if lines > 45 or (height == 5 and lines > 40):
            first = lines // 2
            _essay_grid(doc, first, essay_cell_mm(stem, direction, profile, first))
            doc.add_paragraph(style="TOSSpace").paragraph_format.page_break_before = True
            _essay_grid(doc, lines - first, ESSAY_CELL_MM)
        else:
            _essay_grid(doc, lines, height)
    elif area in ("working", "lines") and (not parts or not short):
        _space(doc, lines, working=area == "working")


def _teacher_text(value):
    # Provider field labels can also appear inside a string. Keep natural English prose intact.
    return re.sub(r'(?i)\A\s*["\x27]?(?:answers?|explanation)["\x27]?\s*[:：]\s*', "", value).strip()


def _teacher(doc, no, q, score, profile, quick):
    answers = [_teacher_text(a) for a in q.get("answers") or []]
    payload = q.get("payload") or {}
    parts = payload.get("subparts") or []
    multi = len(answers) > 1 and (len(parts) == len(answers) or q["qtype"] == "solution")
    p = doc.add_paragraph(style="TOSAnswer")
    p.add_run(f"{no}.（{score:g} 分）").bold = True
    p.paragraph_format.keep_together = sum(map(len, answers)) <= 360
    if multi:
        p.add_run("参考答案").bold = True
        p.paragraph_format.keep_with_next = True
        for j, answer in enumerate(answers, 1):
            sub = doc.add_paragraph(style="TOSCriterion")
            if not re.match(r"^\s*[（(]\d+[)）]", answer):
                sub.add_run(f"（{j}）").bold = True
            rich_text(sub, _native(answer, profile))
            sub.paragraph_format.keep_together = True
    else:
        content = "；".join(answers)
        if q.get("options") and len(answers) == 1 and answers[0] in tuple("ABCDE"):
            content += "　" + q["options"][ord(answers[0])-65]
        rich_text(p, _native(content, profile), bold=len(content) < 12)
    explanation = re.sub(r"(?:【|\[)?题库\s*#\s*\d+(?:】|\])?", "", q.get("explanation") or "").strip()
    explanation = _teacher_text(explanation)
    answer_text = "；".join(answers)
    if explanation and answer_text and (q.get("qtype") == "writing" or len(answer_text) >= 80):
        if "【参考范文】" in explanation and answer_text[:60] in explanation:
            explanation = re.sub(r"\n*【参考范文】[\s\S]*$", "", explanation).strip()
    if explanation and explanation not in answers:
        if not multi and len("".join(answers)) < 280:
            p.paragraph_format.keep_with_next = True
        a = doc.add_paragraph(style="TOSAnalysis")
        rich_text(a, _native(explanation, profile))
    if quick or q.get("options"):
        return
    methods = payload.get("rubric", {}).get("methods", [])
    for i, method in enumerate(methods, 1):
        if len(methods) > 1:
            label = doc.add_paragraph(method.get("name") or f"解法 {i}", "TOSCriterion")
            label.paragraph_format.keep_with_next = True
        steps = method.get("steps") or []
        for j, step in enumerate(steps):
            sub = doc.add_paragraph(style="TOSCriterion")
            sub.add_run(f"{step['points']:g} 分　").bold = True
            rich_text(sub, _native(_teacher_text(step["criterion"]), profile))
            sub.paragraph_format.keep_together = True
            sub.paragraph_format.keep_with_next = j < len(steps)-1 and len(steps) <= 5


def _sections(material):
    spec = material["resolved_spec"]
    if "math_items" in material:
        for i, items in groupby(material["math_items"], key=lambda q: q["section"]):
            yield spec["sections"][i], groups(items), spec["sections"][i].get("student_direction", "")
    else:
        for i, s in enumerate(spec["sections"]):
            yield s, material["paper"]["sections"][i]["groups"], material["chapters"][i]["blocks"][0]["student_direction"]


def print_document(db, material, audience, *, name="", date=""):
    """Render only the printable copy. No bank or model calls are needed to lay out a draft."""
    from tutoros.job_progress import record
    record("rendering_docx", "正在排版 Word")
    if audience not in ("student", "teacher", "teacher_quick"):
        raise ValueError("这个 Word 版本不受支持。")
    spec = material["resolved_spec"]
    profile = {**print_profile(spec["base_card_id"]), **(spec.get("print_profile") or {})}
    student = audience == "student"
    doc = setup_document([], "", None, exam_layout=True, unified=True)
    doc.sections[0].left_margin = doc.sections[0].right_margin = Mm(profile["margin_x_mm"])
    doc.sections[0].top_margin = doc.sections[0].bottom_margin = Mm(profile["margin_y_mm"])
    doc.core_properties.title = material["title"]
    doc.core_properties.subject = spec.get("subject_name") or "综合"
    doc.core_properties.keywords = "TutorOS/Print:1"
    _styles(doc, profile)
    p = doc.add_paragraph(style="TOSHeader")
    title = material["title"]
    total = material.get("total_score", 0)
    title_run = p.add_run(title)
    title_run.font.size = Pt(profile["title_pt"] if len(title) <= 13 or not student else 13)
    border = OxmlElement("w:pBdr")
    edge = OxmlElement("w:bottom")
    for key, value in {"val": "single", "sz": "6", "color": "333333", "space": "5"}.items():
        edge.set(qn("w:" + key), value)
    border.append(edge)
    p._p.get_or_add_pPr().append(border)
    title_run.bold = False
    if student:
        identity = f"　姓名：{name or '______'}　班级：_____　日期：_______　得分：____/{total:g} 分"
        run = p.add_run(identity)
        run.font.size, run.bold = Pt(10.5), False
    else:
        run = p.add_run(f"　{'教师速讲版' if audience == 'teacher_quick' else '教师解析版'} · {total:g} 分")
        run.font.size = Pt(12)
    no = section_no = 0
    for section, bundles, direction in _sections(material):
        rows = [q for g in bundles for q in g["questions"]]
        if not rows:
            continue
        kind = section["section_type"]
        section_no += 1
        number = "一二三四五六七八九十"[section_no-1] if section_no <= 10 else str(section_no)
        scores = [q.get("points_value", section["score_each"]) for q in rows]
        score_note = f"每题 {scores[0]:g} 分，" if len(set(scores)) == 1 and len(scores) > 1 else ""
        heading = doc.add_paragraph(style="TOSSection")
        heading.paragraph_format.keep_with_next = True
        if student and section_break(kind, rows[0], profile, section_no > 1):
            heading.paragraph_format.page_break_before = True
        heading.add_run(f"{number}、{section['title']}").bold = False
        points = heading.add_run(f"（{score_note}共 {sum(scores):g} 分）")
        points.bold, points.font.size = False, Pt(profile["direction_pt"])
        points._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "宋体")
        if student and direction:
            doc.add_paragraph(direction, "TOSDirection").paragraph_format.keep_with_next = True
        for index, group in enumerate(bundles):
            questions = group["questions"]
            passage = group.get("passage_body")
            shared = passage_payload(questions[0]) if student else {}
            if student and passage:
                _passage(doc, passage, section["title"], kind, index, no+1, profile)
            if student and shared:
                for block in shared.get("content", []):
                    if block.get("type") == "image":
                        _picture(doc.add_paragraph(style="TOSStem"), db, shared, block, spec["subject_id"])
            if student and kind == "cloze" and profile.get("cloze_grid") and all(
                    not (q.get("payload") or {}).get("content") for q in questions) and all(
                    len(q.get("options", [])) == 4 for q in questions):
                _cloze_grid(doc, questions, no + 1, profile)
                no += len(questions)
                continue
            for q in questions:
                no += 1
                score = q.get("points_value", section["score_each"])
                subsequent = q is not rows[0]
                q = deepcopy(q)
                q["subject_id"] = spec.get("subject_id") or material.get("subject_id")
                _scale_math(q, score)
                if not student:
                    before = len(doc.paragraphs)
                    _teacher(doc, no, q, score, profile, audience == "teacher_quick")
                    # Keep ordinary answers and their marking points together. Long essays may flow.
                    solution = doc.paragraphs[before:]
                    if len(solution) <= 9 and sum(len(p.text) for p in solution) <= 450:
                        for p in solution[:-1]:
                            p.paragraph_format.keep_with_next = True
                elif not (passage and kind in {"translation", "grammar", "word_bank"}):
                    _student(doc, db, no, dict(q, section_title=section["title"]),
                             score if len(set(scores)) > 1 else None, kind, profile,
                             direction=direction or "", subsequent=subsequent)
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()
