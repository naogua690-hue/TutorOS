"""A4 math papers rendered from saved items, with teacher-only fields isolated."""
from collections import Counter
from io import BytesIO
from math import isclose
import re
import unicodedata

from PIL import Image
from docx.enum.table import WD_ROW_HEIGHT_RULE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.shared import Cm, Pt, RGBColor

from tutoros.docx_export import choice_grid, paper_text, setup_document, shade, table
from tutoros.word_rich import _MARKUP, add_rich
from tutoros.math_omml import append_equation, equation, stack_legacy_fractions
from tutoros.paper_figures import figure as _figure
from tutoros.subjects import MATH


EDITIONS = ("student", "teacher", "teacher_quick")


def require_math_export_ready(db_path, material):
    """Check the saved student surface and answer key before confirmation and export."""
    if "paper" in material:
        from tutoros.paper_draft import refresh_draft
        refresh_draft(material, db_path=db_path)
        if material["release_errors"]:
            raise ValueError("".join(material["release_errors"]))
        return
    if material.get("release_errors"):
        raise ValueError("卷稿仍有缺题或错误，请先修正。")
    items = material.get("math_items") or []
    if not items:
        raise ValueError("卷稿没有可作答的题目。")
    expected = Counter(slot["kind"] for slot in material.get("math_slots", ()))
    if material.get("paper_kind") == "general":
        for section in material.get("spec", {}).get("sections", ()):
            expected[section["type"]] += section["count"]
    if expected and Counter(item["qtype"] for item in items) != expected:
        raise ValueError("实际题量或题型与卷型不符。")
    total = sum(item["points_value"] for item in items)
    if not isclose(material.get("total_score", total), total, rel_tol=0, abs_tol=1e-8):
        raise ValueError("卷面总分与各题分值不符。")
    for index, item in _questions(material):
        kind, score = item["qtype"], item["points_value"]
        answers, options = item.get("answers") or [], item.get("options") or []
        payload = item.get("payload") or {}
        if (item.get("no", index) != index or score < 0
                or not (paper_text(item.get("stem", "")) or payload.get("content"))
                or not answers or not all(answer.strip() for answer in answers)
                or (kind == "choice" and (len(options) != 4 or len(answers) != 1 or answers[0] not in tuple("ABCD")))
                or (payload.get("local_check") or {}).get("status") == "mismatch"):
            raise ValueError(f"第 {index} 题缺少有效题面、分值或答案，请先修正。")
        for block in payload.get("content", ()):
            try:
                if block.get("type") == "image":
                    _figure(db_path, payload, block, subject_id=item["subject_id"])
                elif block.get("type") == "math":
                    equation(stack_legacy_fractions(block["source"]))
            except (KeyError, ValueError, OSError) as exc:
                raise ValueError(f"第 {index} 题的图片或公式无法排版。{exc}") from exc


def _questions(material):
    subject = material.get("subject_id") or (material.get("resolved_spec") or {}).get("subject_id")
    for index, item in enumerate(material["math_items"], 1):
        payload = item.get("payload") or {}
        scope = subject or item.get("subject_id") or payload.get("subject_id")
        if not scope and material.get("paper_kind") != "general":
            scope = MATH  # Legacy math-only snapshots predate subject_id.
        yield index, dict(item, subject_id=scope)


def _math_text(text):
    return _MARKUP.sub(lambda match: match[0] if match[3] else stack_legacy_fractions(match[0]), text)


def _table_row(line):
    # A pipe inside an inline equation or escaped by Markdown belongs to its cell.
    spans = list(_MARKUP.finditer(line))
    boundaries = [match.start() for match in re.finditer(r"(?<!\\)\|", line)
                  if not any(span.start() <= match.start() < span.end() for span in spans)]
    if not boundaries:
        return []
    edges = [-1, *boundaries, len(line)]
    cells = [line[left + 1:right].strip() for left, right in zip(edges, edges[1:])]
    return cells[int(not cells[0]):len(cells) - int(not cells[-1])]


def _stem_blocks(text):
    lines = text.splitlines()
    pending = []
    index = 0
    while index < len(lines):
        header = _table_row(lines[index])
        separator = _table_row(lines[index + 1]) if header and index + 1 < len(lines) else []
        if len(separator) == len(header) and separator and all(re.fullmatch(r":?-{3,}:?", cell) for cell in separator):
            end = index + 2
            rows = []
            while end < len(lines) and len(row := _table_row(lines[end])) == len(header):
                rows.append(row)
                end += 1
            if rows:
                if pending:
                    yield "\n".join(pending)
                    pending = []
                yield header, rows
                index = end
                continue
        pending.append(lines[index])
        index += 1
    if pending:
        yield "\n".join(pending)


def _question_parts(stem, parts):
    """Drop repeated trailing questions while carrying any original condition into its scored part."""
    if not parts:
        return stem, parts

    def normalized(text):
        return re.sub(r"[\s。；;？?]", "", unicodedata.normalize("NFKC", text))

    labels = list(re.finditer(r"(?<![^\s。；;])[（(]([1-9]\d*)[）)]\s*", stem))
    for start, label in enumerate(labels):
        suffix = labels[start:]
        if [int(match[1]) for match in suffix] != list(range(1, len(parts) + 1)):
            continue
        printed = []
        for index, (part, marker) in enumerate(zip(parts, suffix)):
            end = suffix[index + 1].start() if index + 1 < len(suffix) else len(stem)
            original = stem[marker.end():end].strip().rstrip("；;")
            scored = part["text"]
            if normalized(original) == normalized(scored):
                printed.append(part)
                continue
            # The scored paraphrase may drop a condition and spell out the referent of “其中”.
            case = re.fullmatch(r"(?:若|如果)([^，,\n]+?)(?:共有|有)\s*(?:\$\d+\$|\d+)\s*(?:名|位|个)"
                                r"([^，,\n]+)[，,]\s*(估计|求|计算)其中(.+)", original)
            if case and normalized(scored) == normalized(case[3] + case[1] + case[2] + "中" + case[4]):
                printed.append({**part, "text": original})
                continue
            break
        else:
            return stem[:label.start()].rstrip(), printed
    return stem, parts


def _public_question(doc, db_path, no, item):
    payload = item.get("payload") or {}
    stem, parts = _question_parts(paper_text(item["stem"]), payload.get("subparts", []))
    tail = None
    for block in _stem_blocks(stem):
        if isinstance(block, str):
            prefix = "" if tail is not None else f"{no}.（{item['points_value']} 分）"
            tail = add_rich(doc, prefix + _math_text(block.strip()))
            tail.paragraph_format.keep_together = True
        else:
            if tail is None:
                tail = add_rich(doc, f"{no}.（{item['points_value']} 分）")
            tail.paragraph_format.keep_with_next = True
            header, rows = block
            table(doc, [_math_text(cell) for cell in header],
                  [[_math_text(cell) for cell in row] for row in rows],
                  [min(4.3, 17.2 / len(header))] * len(header), centered=True)
            tail = doc.paragraphs[-1]
    if tail is None:
        tail = add_rich(doc, f"{no}.（{item['points_value']} 分）")
    for block in payload.get("content", []):
        tail.paragraph_format.keep_with_next = True
        if block["type"] == "text":
            tail = add_rich(doc, _math_text(paper_text(block["text"])))
        elif block["type"] == "math":
            tail = doc.add_paragraph()
            try:
                append_equation(tail, stack_legacy_fractions(block["source"]))
            except ValueError as exc:
                raise ValueError(f"第 {no} 题公式无法排版。{exc}") from exc
            tail.paragraph_format.line_spacing = Pt(26)
            tail.paragraph_format.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
        else:
            tail = doc.add_paragraph()
            tail.alignment = WD_ALIGN_PARAGRAPH.CENTER
            source = _figure(db_path, payload, block, subject_id=item["subject_id"])
            with Image.open(BytesIO(source)) as image:
                width, height = image.size
            scale = min(15.5 / width, 5.3 / height)
            picture = tail.add_run().add_picture(BytesIO(source), width=Cm(width * scale))
            picture._inline.docPr.set("descr", block["alt"])
        tail.paragraph_format.keep_together = True
    for number, part in enumerate(parts, 1):
        tail.paragraph_format.keep_with_next = True
        tail = add_rich(doc, f"（{number}）{_math_text(paper_text(part['text']))}（{part['points']} 分）")
    if options := item.get("options"):
        tail.paragraph_format.keep_with_next = True
        tail = choice_grid(doc, [_math_text(paper_text(option)) for option in options])
    if item["qtype"] == "fill" and "____" not in item["stem"] and r"\underline" not in item["stem"]:
        tail.add_run("　____________")
    return tail


def _work_area(doc, points, lines=None):
    row = doc.add_table(rows=1, cols=1).rows[0]
    row.height = Cm(.62 * lines if lines is not None else 3.1 if points >= 10 else 2.3)
    row.height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
    row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))


def _teacher_answer(doc, number, item, *, quick=False):
    paragraphs = []

    def add(text):
        p = add_rich(doc, _math_text(text))
        paragraphs.append(p)
        p.paragraph_format.keep_together = True
        if quick:
            shade(p._p.get_or_add_pPr(), "F1F1F1")
        return p

    answers = "；".join(item.get("answers", []))
    add(f"{'' if quick else str(number) + '. '}【答案】{answers}")
    payload = item.get("payload") or {}
    if core := payload.get("core"):
        add(f"【核心模型/考点】{core}")
    if explanation := item.get("explanation"):
        add(f"【通法思路】{explanation}")
    for count, method in enumerate(payload.get("rubric", {}).get("methods", ()), 1):
        lead = add(f"【采分点】解法 {count} · {method.get('name') or '可接受解法'}")
        lead.paragraph_format.keep_with_next = True
        for step in method["steps"]:
            add(f"{step['points']} 分　{step['criterion']}")
    if trap := payload.get("pitfall"):
        add(f"【易错坑点】{trap}")
    for paragraph in paragraphs[:-1]:
        paragraph.paragraph_format.keep_with_next = True


def math_document(db_path, material, audience, *, name="", date="", minutes=None):
    from tutoros.job_progress import record
    unified = material.get("paper_kind") == "general"
    record("rendering_docx", "正在排版 Word")
    if audience not in EDITIONS:
        raise ValueError("这个 Word 版本不受支持。")
    quick = audience == "teacher_quick"
    doc = setup_document([], date if unified else "", None, exam_layout=True, unified=True)
    doc.core_properties.title = material["title"]
    section = doc.sections[0]
    section.left_margin = section.right_margin = Cm(1.9)
    normal = doc.styles["Normal"]
    preset = material.get("layout_preset") if unified else None
    normal.paragraph_format.line_spacing = Pt({"primary_grid": 32, "standard_a4": 24, "dense_a4": 22}.get(preset, 22))
    normal.paragraph_format.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
    normal.paragraph_format.space_before = normal.paragraph_format.space_after = Pt(2)
    if preset == "primary_grid":
        normal.font.size = Pt(16)
        normal._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "楷体")
    header = section.header.paragraphs[0]
    if audience != "student":
        header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        header.text = "【教师速讲版 · 内部使用】" if quick else "【教师版 · 内部使用】"
    for paragraph in (header, section.footer.paragraphs[0]):
        for run in paragraph.runs:
            run.font.size = Pt(10.5)
            run.font.color.rgb = RGBColor(0, 0, 0)
    title = doc.add_paragraph(material["title"], "Title")
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    total = material.get("total_score", sum(item["points_value"] for _, item in _questions(material)))
    duration = minutes or material.get("minutes")
    identity = doc.add_paragraph("　".join((f"姓名：{name or '________'}", "班级：________", f"满分：{total} 分",
                                              "用时：" + (f"{duration} 分钟" if duration else "________"))))
    identity.alignment = WD_ALIGN_PARAGRAPH.CENTER
    identity.paragraph_format.keep_with_next = True
    if unified:
        identity.runs[0].font.size = Pt(12)
        identity.runs[0]._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "宋体")
    previous = None
    previous_passage = None
    sections = material.get("sections", {})
    for number, item in _questions(material):
        kind = item["qtype"]
        group = item.get("section", kind)
        title = material.get("section_titles", {}).get(str(group)) if unified else sections.get(kind)
        if group != previous and title:
            doc.add_heading(title, 1)
        previous = group
        passage = (item.get("passage_body") or "").strip()
        passage_key = (group, item.get("passage_id"), passage)
        if passage and previous_passage != passage_key and not item["stem"].lstrip().startswith(passage):
            text = add_rich(doc, _math_text(paper_text(passage)))
            text.paragraph_format.keep_with_next = True
        previous_passage = passage_key
        last = _public_question(doc, db_path, number, item)
        if quick:
            last.paragraph_format.keep_with_next = True
            _teacher_answer(doc, number, item, quick=True)
        elif audience == "student" and unified:
            if lines := item["payload"].get("work_lines"):
                last.paragraph_format.keep_with_next = lines <= 8
                _work_area(doc, item["points_value"], lines)
        elif audience == "student" and (item.get("payload", {}).get("answer_space") or
                                          ("math_workspace" if kind == "solution" else None)) == "math_workspace":
            _work_area(doc, item["points_value"])
    if audience == "teacher":
        doc.add_heading("参考答案与评分", 1).paragraph_format.page_break_before = True
        for number, item in _questions(material):
            _teacher_answer(doc, number, item)
    output = BytesIO()
    doc.save(output)
    return output.getvalue()
