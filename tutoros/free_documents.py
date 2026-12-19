"""按自由课章节顺序输出师生 Word，题号与课后作答共用。"""
from copy import deepcopy
from io import BytesIO
from tutoros.word_rich import add_rich, rich_text
from itertools import groupby
import re
from zipfile import BadZipFile, ZipFile
from docx import Document
from lxml.etree import XMLSyntaxError
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from tutoros.database import connection
from tutoros.docx_export import clear_numbering, exam_text, line, paper_text, setup_document, table
from tutoros.exam_standard import NO_CUE_DIRECTION, no_cue_body
from tutoros.free_form_constraints import bounded_fill_view
from tutoros.module_export import (CLOZE_DIRECTION, CLOZE_PRINT_DIRECTION, COMPLETION_DIRECTION, _answer_pages,
                                  _card_pages, _question_pages, _writing_space, clean_stem, cloze_passage_view,
                                  completion_stem, print_writing_task, printed_passages)
from tutoros.session_prep import _read_items
from tutoros.teaching import RecordConflictError
from tutoros.word_bank import scoring_view, uses_word_bank


_GIVEN_WORD_DIRECTION = "用括号中所给词的适当形式填空。"
_GIVEN_WORD_PREFIX = re.compile(r"^(?:请)?用括号(?:中|内)(?:所给)?(?:动词|单词|词)(?:的)?适当形式填空(?P<limit>[（(]每空一词[）)])?[。．：:]\s*")
_GIVEN_WORD = re.compile(r"_{2,}[^\n]*?[（(][a-z]+(?:[ -][a-z]+){0,3}[）)]", re.I)


def _given_word_stem(question):
    if question["qtype"] != "fill" or question.get("passage_id"):
        return None
    stem = clean_stem(question["stem"])
    prefix = _GIVEN_WORD_PREFIX.match(stem)
    if prefix and prefix["limit"]:
        return None
    return _GIVEN_WORD_PREFIX.sub("", stem) if _GIVEN_WORD.search(stem) else None


def material_refs(material):
    return [ref for c in material["chapters"] for b in c["blocks"] for ref in b.get("questions", [])]


def material_guides(material):
    return [g for c in material["chapters"] for b in c["blocks"] for g in b.get("guides", [])]


def validate_guides(conn, guides):
    for guide in guides:
        card = conn.execute("SELECT status,revision FROM kp_cards WHERE module_id=?", (guide["module_id"],)).fetchone()
        if not card or card["status"] != "confirmed" or card["revision"] != guide["revision"]:
            raise RecordConflictError("讲解卡已修改或撤回，请重新备课。")


def word_quiz(doc, entries, direction, teacher):
    if teacher and direction == "看中写英" and any(re.search(r"\.{3}|…", word["en"]) for word in entries):
        doc.add_paragraph("成对连词按两部分的用词和顺序评分，连接处的空格或省略号均可。")
    if len(entries) >= 8 and all(w.get("source") == "TutorOS 基础语法词表" for w in entries):
        labels = ["中文", "英语"] if direction == "看中写英" else ["英语", "中文"]
        cells = []
        for n, word in enumerate(entries, 1):
            cue, answer = (word["cn"], word["en"]) if direction == "看中写英" else (word["en"], word["cn"])
            cells.append([f"{n}. {cue}", answer if teacher else ""])
        table(doc, labels * 2, [cells[i] + (cells[i+1] if i+1 < len(cells) else ["", ""])
                               for i in range(0, len(cells), 2)], [4.15, 4.45] * 2, compact=True)
        return
    for n, word in enumerate(entries, 1):
        left, right = (word["en"], word["cn"]) if direction == "看英写中" else (word["cn"], word["en"])
        add_rich(doc, f"{n}. {left}　{right if teacher else '________________'}")
        if teacher and (usage := word.get("usage")):
            add_rich(doc, usage)


def display_chapter(chapter, by_id, *, teacher=False):
    """Prepare shared headings and student-facing text without changing stored questions."""
    blocks = []
    for block in chapter["blocks"]:
        if block["type"] != "题库":
            if (block.get("entries") or block.get("guides") or paper_text(block.get("instruction", ""))
                    or (teacher and block.get("teacher"))):
                blocks.append(block)
            continue
        if not block.get("questions"):
            continue
        items = [by_id.get(ref["id"]) for ref in block["questions"]]
        if any("points_value" in ref for ref in block["questions"]):
            items = [{**q, "_paper_points":ref.get("points_value",block.get("score_each",0))} if q else q
                     for q,ref in zip(items,block["questions"])]
            block = {k:v for k,v in block.items() if k!="score_each"}
        if teacher and uses_word_bank(block):
            items = scoring_view(items)
        if block.get("allowed_fill_forms"):
            items = [bounded_fill_view(block, q) if q is not None else None for q in items]
        direction = paper_text(block.get("student_direction", ""))

        items = printed_passages(items, direction)
        if direction:
            given = _GIVEN_WORD_PREFIX.fullmatch(direction)
            for index, q in enumerate(items):
                if not q or q.get("qtype") != "fill" or q.get("passage_id"):
                    continue
                stem = clean_stem(q["stem"])
                prefix = _GIVEN_WORD_PREFIX.match(stem)
                if given and prefix and _GIVEN_WORD.search(stem):
                    if prefix["limit"] and not given["limit"]:
                        if not all(x and x.get("answers") and all(len(a.split()) == 1 for a in x["answers"])
                                   for x in items):
                            continue
                        direction = direction.rstrip("。") + "（每空一词）。"
                        given = _GIVEN_WORD_PREFIX.fullmatch(direction)
                    stem = stem[prefix.end():]
                else:
                    stem = stem.removeprefix(direction)
                if stem.strip():
                    items[index] = {**q, "stem":stem.strip()}

        def presentation(question):
            if question is None or block.get("unhinted"):
                return None
            if direction in ("", COMPLETION_DIRECTION) and completion_stem(question) is not None:
                return COMPLETION_DIRECTION
            if direction in ("", _GIVEN_WORD_DIRECTION) and _given_word_stem(question) is not None:
                return _GIVEN_WORD_DIRECTION
            return None

        for task, rows in groupby(items, key=presentation):
            group = list(rows)
            part = {**block, "items": group,
                    "student_direction": CLOZE_PRINT_DIRECTION if direction == CLOZE_DIRECTION else direction}
            if task:
                body = completion_stem if task == COMPLETION_DIRECTION else _given_word_stem
                part.update(title=task, student_direction="", shared_instruction=task,
                            items=[{**q, "stem": body(q)} for q in group])
                if (blocks and blocks[-1].get("shared_instruction") == task
                        and blocks[-1].get("score_each") == part.get("score_each")):
                    blocks[-1]["items"].extend(part["items"])
                    continue
            blocks.append(part)
    title = chapter["title"]
    if len(blocks) == 1 and blocks[0].get("shared_instruction") == COMPLETION_DIRECTION:
        title = COMPLETION_DIRECTION
    elif len(blocks) == 1 and blocks[0].get("response_format") == "writing":
        label = blocks[0]["title"]
        if re.search(r"[（(]\d+\s*分[）)]$", label) and not re.search(r"\d+\s*分", title):
            title = label
    return title, blocks


TEACHER_QUICK_LABEL = "教师速讲版"
DOWNLOAD_EDITIONS = (("student", "学生卷"), ("teacher", "教师版"), ("teacher_quick", TEACHER_QUICK_LABEL))


def _note_text(value):
    if isinstance(value, (list, tuple)):
        return " / ".join(_note_text(item) for item in value if item)
    if isinstance(value, dict):
        labels = {"answers": "参考答案", "answer": "参考答案", "explanation": "解析", "rubric": "评分标准"}
        return "；".join(f"{labels.get(key, key)}：{_note_text(item)}" for key, item in value.items() if item)
    return str(value).strip() if value else ""


def _teaching_notes(doc, numbered):
    if doc.paragraphs:
        doc.paragraphs[-1].paragraph_format.keep_with_next = True
    _, mapping = cloze_passage_view([q for _, q in numbered], numbered[0][0]) if numbered[0][0] else ("", {})
    for number, question in numbered:
        answer = _note_text(question.get("answers") or question.get("answer"))
        if (options := question.get("options")) and answer in list("ABCDE"[:len(options)]):
            answer += f"（{options[ord(answer) - ord('A')]}）"
        point = _note_text(question.get("knowledge_point") or question.get("grammar_point"))
        details = list(dict.fromkeys(
            value for key in ("explanation", "analysis", "error_trap")
            if (value := _note_text(question.get(key)))
        ))
        if answer and (question.get("qtype") == "writing" or len(answer) >= 80):
            deduped = []
            for value in details:
                if "【参考范文】" in value and answer[:60] in value:
                    value = re.sub(r"\n*【参考范文】[\s\S]*$", "", value).strip()
                if value and value != answer:
                    deduped.append(value)
            details = deduped
        if mapping:
            details = [re.sub(r"(第\s*[（(]?\s*)(\d+)(?=\s*[）)]?\s*(?:空|小题|题))",
                              lambda m: m[1] + str(mapping.get(int(m[2]), int(m[2]))), value) for value in details]
        if not (answer or point or details):
            continue
        paragraph = doc.add_paragraph()
        paragraph.paragraph_format.keep_together = len(answer) + sum(map(len, details)) < 230
        paragraph.paragraph_format.space_after = Pt(2)
        paragraph.paragraph_format.left_indent = Cm(.18)
        shade = OxmlElement("w:shd")
        shade.set(qn("w:fill"), "F2F2F2")
        paragraph._p.get_or_add_pPr().insert_element_before(shade, "w:spacing")
        if number is not None:
            paragraph.add_run(f"{number}. ").bold = True
        if answer:
            rich_text(paragraph, "【答案】" + answer, bold=True)
        if point:
            rich_text(paragraph, "　【考点】" + point)
        if details:
            rich_text(paragraph, "　【解析 / 易错点】" + "；".join(details))


def render_teacher_edition_docx(material, questions, output_path=None, **metadata):
    """Render the saved wording and teacher fields entirely locally."""
    data = document(material, questions, "teacher", quick_teacher=True, **metadata)
    if output_path is not None:
        from pathlib import Path
        Path(output_path).write_bytes(data)
    return data


def document(material, questions, audience, *, name="", date="", minutes=None, paper_id=None, draft=False,
             quick_teacher=False):
    from tutoros.job_progress import record
    if "paper" in material:
        from tutoros.paper_draft import printable
        material, questions = printable(material)
    record("rendering_docx", "正在排版 Word")
    if audience == "teacher_quick":
        if draft:
            raise ValueError("缺口待补时请下载教师工作稿。")
        audience, quick_teacher = "teacher", True
    for attempt in range(2):
        data = _render_document(material, questions, audience, name=name, date=date, minutes=minutes,
                                paper_id=paper_id, draft=draft, quick=quick_teacher and audience == "teacher")
        try:
            with ZipFile(BytesIO(data)) as package:
                if package.testzip():
                    raise BadZipFile("文件校验失败")
            Document(BytesIO(data))
            return data
        except (BadZipFile, KeyError, XMLSyntaxError) as exc:
            if attempt:
                label = "教师版" if audience == "teacher" else "学生卷"
                raise ValueError(f"{label} Word 文件损坏，按原稿重新排版后仍无法读取。") from exc


def _render_document(material, questions, audience, *, name, date, minutes, paper_id, draft, quick=False):
    if "paper" in material:
        from tutoros.print_document import print_document
        return print_document(None, material, "teacher_quick" if quick else audience, name=name, date=date)
    from tutoros.free_prep import require_free_export_ready
    from tutoros.free_student_paper import actual_score

    if audience not in ("student", "teacher") or (draft and audience != "teacher"):
        raise ValueError("请选择学生卷或教师版。")
    by_id = {q["id"]: q for q in questions}
    if not draft and "paper" not in material:
        require_free_export_ready(material, by_id=by_id, audience=audience)
    if material.get("print_layout"):
        from tutoros.paper_layout import printed_english
        material = printed_english(material, by_id)

    teacher = audience == "teacher"
    exam_layout = bool(material.get("assessment_standard") or material.get("exam_spec"))
    doc = setup_document([], "", 0, exam_layout=exam_layout, unified=exam_layout)
    section = doc.sections[0]
    if not exam_layout:
        section.top_margin = section.bottom_margin = Cm(1.55)
        section.left_margin = section.right_margin = Cm(1.75)
        body_format = doc.styles["Normal"].paragraph_format
        body_format.line_spacing = 1.1
        body_format.space_after = Pt(1.5)
    section.header.paragraphs[0].text = f"卷号 P{paper_id}" if paper_id else ""
    section.header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    if quick:
        body = doc.styles["Normal"].paragraph_format
        body.space_after = Pt(1)
        body.line_spacing = 1.04
        header = section.header.paragraphs[0]
        marker = header.add_run(("　" if paper_id else "") + "【教师速讲版 · 内部使用】")
        marker.bold = True
        marker.font.size = Pt(9)
        marker.font.color.rgb = RGBColor.from_string("6C3F3F")
    if not exam_layout:
        section.footer.paragraphs[0].clear()
    doc.core_properties.author = ""
    title = re.sub(r"^G[789][-－]R\d+\s+", "", material["title"], flags=re.I)
    title = re.sub(r"\s*[（(](?:学生版|教师版)(?:\s*[+＋和、]\s*(?:学生版|教师版))*[）)]\s*$", "", title).strip() or material["title"]
    if draft:
        title += "（教师工作稿）"
    doc.core_properties.title = title
    title_paragraph = doc.add_paragraph(exam_text(title) if exam_layout else title, "Title")
    title_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    clear_numbering(title_paragraph)
    if not teacher and material.get("exam_spec") and material.get("assessment_standard"):
        identity = doc.add_paragraph("姓名：____________　班级：____________")
        identity.alignment = WD_ALIGN_PARAGRAPH.CENTER
        identity.paragraph_format.keep_with_next = True
    details = [f"满分 {actual_score(material):g} 分"] if "scored_total" in material or "total_score" in material else []
    if draft and (reason := material.get("current_release_error")):
        doc.add_paragraph(reason)
    minutes = material.get("minutes") or minutes
    if minutes:
        details.append(f"用时 {minutes} 分钟")
    if details:
        metadata = doc.add_paragraph("　".join(details))
        metadata.alignment = WD_ALIGN_PARAGRAPH.CENTER
        metadata.paragraph_format.keep_with_next = True
    number = 1
    ordinal = 0
    chapters = material["chapters"]
    for chapter in chapters:
        chapter_title, blocks = display_chapter(chapter, by_id, teacher=teacher)
        if not blocks:
            continue
        ordinal += 1
        mark = "一二三四五六七八九十"[ordinal - 1] if ordinal <= 10 else str(ordinal)
        if len(blocks) == 1 and blocks[0]["title"] == chapter_title and "score_each" in blocks[0]:
            prefix = "" if len(blocks[0].get("items", ())) == 1 else "每题 "
            chapter_title += f"（{prefix}{blocks[0]['score_each']:g} 分）"
        printed_title = re.sub(r"^\s*[一二三四五六七八九十百]+、\s*(?=\S)", "", exam_text(chapter_title))
        heading = doc.add_heading(f"{mark}、{printed_title}", level=1)
        heading.paragraph_format.keep_with_next = True
        clear_numbering(heading)
        for block in blocks:
            label = block["title"]
            if "score_each" in block:
                prefix = "" if len(block.get("items", ())) == 1 else "每题 "
                label += f"（{prefix}{block['score_each']:g} 分）"
            if label != chapter_title and (block.get("shared_instruction") or len(blocks) > 1 or "score_each" in block):
                clear_numbering(doc.add_heading(exam_text(label), level=2))
            if block["type"] == "题库":
                items = block["items"]
                if any(q and "_paper_points" in q for q in items):
                    doc.add_paragraph("　".join(f"第 {n} 题 {q.get('_paper_points',0):g} 分"
                                              for n,q in enumerate(items,number) if q))
                no_cue = block.get("unhinted") and "unfulfilled_no_cue" in material
                evidence = block.get("evidence_first", False)
                if teacher and not quick:
                    if uses_word_bank(block):
                        doc.add_paragraph("按整篇核对，每个词框项限用一次。与句意、语法相符的同词异形或另一套完整分配均可给分。")
                    if block.get("no_cue_topic") == "contrast":
                        doc.add_paragraph("空在两个独立分句之间，且 but 和 yet 代入后都能表达题意时，两种答案均可。固定结构 not … but … 按原句判断。")
                    if evidence and any(q["qtype"] == "reading" and q["passage_id"] for q in items):
                        doc.add_paragraph("先发原文和举证页，收下原文依据和判断后，再发选择题。按学生引用的证据与判断是否相符讲评。")
                    if block.get("evidence_inline") and not quick:
                        doc.add_paragraph("选择与举证分别核对。选对但未引用原文、引用无关或漏掉必要条件，只记选择正确。"
                                          "原文证据须覆盖选项成立所需的全部条件，可引用多处相关短语。")
                    _answer_pages(doc, items, start=number, compact=True)
                else:
                    if block.get("evidence_inline"):
                        items = [{**q, "evidence_inline": True} for q in items]
                    if direction := paper_text(block.get("student_direction", "")):
                        line(doc, direction, exam_layout=exam_layout).paragraph_format.keep_with_next = True
                    if no_cue:
                        line(doc, NO_CUE_DIRECTION, exam_layout=exam_layout).paragraph_format.keep_with_next = True
                        items = [{**q, "stem": no_cue_body(q["stem"]),
                                  "passage_body": no_cue_body(q.get("passage_body") or "")} for q in items]
                    _question_pages(doc, items, start=number, evidence_first=evidence, compact=True,
                                    evidence_task=block.get("evidence_task", ""),
                                    wide_fill=bool(material.get("assessment_standard")),
                                    exam_layout=exam_layout, exam_block=block if material.get("exam_spec") else None,
                                    has_cloze_direction=bool(direction and items and items[0]["qtype"] == "cloze"),
                                    teaching_notes=(lambda rows: _teaching_notes(doc, rows)) if quick else None)
                number += len(items)
            elif block["type"] == "讲解":
                for guide in block["guides"]:
                    _card_pages(doc, guide["body"], include_notes=teacher)
            elif block["type"] == "词测":
                doc.add_paragraph("写出下列单词的中文意思。" if block["direction"] == "看英写中"
                                  else "根据中文写出对应的英语单词或短语。")
                word_quiz(doc, block["entries"], block["direction"], teacher)
            else:
                if instruction := paper_text(block["instruction"]):
                    legacy_writing = re.fullmatch(r"(?:情境|情景)?(?:小写作|写作|书面表达|作文)", block["title"])
                    writing = not teacher and (block.get("response_format") == "writing" or
                                (legacy_writing and re.search(r"写.{0,16}(?:短文|邮件|回信|报道|日记|留言)", instruction)))
                    if writing and exam_layout:
                        print_writing_task(doc, instruction)
                    else:
                        prompt = doc.add_paragraph(instruction)
                    if writing and not exam_layout:
                        prompt.paragraph_format.keep_with_next = True
                        _writing_space(doc, instruction)
                if quick and block.get("teacher"):
                    _teaching_notes(doc, [(None, {"answers": block["teacher"]})])
                elif teacher and block.get("teacher"):
                    add_rich(doc, block["teacher"])
    if teacher and not quick and not (material.get("assessment_standard") and
                        (material.get("independent_written") or material.get("exam_spec")
                         or any(b.get("no_cue_topic") for c in material["chapters"] for b in c["blocks"]))):
        notes = dict.fromkeys(
            "这部分请先核对答案。" if issue == "本段模型审阅未完成，请人工核对或重新生成。" else issue
            for review in material["reviews"] for issue in review["issues"]
        )
        if notes:
            doc.add_heading("核对事项", level=1)
            for note in notes:
                doc.add_paragraph(note)
    buffer = BytesIO()
    doc.save(buffer)
    # Word packages normally record the export time on each ZIP entry. The
    # same saved paper must retain its review hash when downloaded again.
    output = BytesIO()
    with ZipFile(buffer) as source, ZipFile(output, "w") as target:
        for entry in source.infolist():
            data = source.read(entry)
            entry.date_time = (2000, 1, 1, 0, 0, 0)
            target.writestr(entry, data)
    return output.getvalue()


def read_available_items(conn, refs, *, subject_id="english"):
    """Read the same question versions as Word, preserving healthy groups in a working draft."""
    return _read_items(conn, refs, available_only=True, subject_id=subject_id)


def standalone_files(db_path, material, *, name="", date="", minutes=None, audiences=("student", "teacher"), draft=False,
                     quick_teacher=False):
    if "paper" in material:
        from tutoros.paper_draft import printable
        from tutoros.print_document import print_document
        printable_copy, _ = printable(material, db_path)
        return {audience: print_document(db_path, printable_copy,
                "teacher_quick" if quick_teacher and audience == "teacher" else audience, name=name, date=date)
                for audience in audiences}
    if "math_items" in material:
        from tutoros.math_documents import math_document
        return {audience: math_document(db_path, material, audience, name=name, date=date, minutes=minutes)
                for audience in audiences}
    subject_id = material.get("subject_id") or "english"
    with connection(db_path) as conn:
        conn.execute("BEGIN")
        refs = material_refs(material)
        validate_guides(conn, material_guides(material))
        questions = read_available_items(conn, refs, subject_id=subject_id) if draft else _read_items(conn, refs, subject_id=subject_id)
        if draft and len(questions) != len(refs):
            material = deepcopy(material)
            available = {q["id"] for q in questions}
            for chapter in material["chapters"]:
                for block in chapter["blocks"]:
                    if "questions" in block:
                        block["questions"] = [r for r in block["questions"] if r["id"] in available]
            missing = [str(r["id"]) for r in refs if r["id"] not in available]
            material["current_release_error"] = "以下原版本未收录在工作稿中，题库编号为 " + "、".join(missing)
        return {audience: document(material, questions, audience, name=name, date=date, minutes=minutes,
                                   draft=draft, quick_teacher=quick_teacher)
                for audience in audiences}
