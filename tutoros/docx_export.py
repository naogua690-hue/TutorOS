"""A4 学生讲义、教师答案及合订版。生成内存字节，不写学生文件。"""
from io import BytesIO
import re

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from tutoros.word_rich import add_rich, displayed_width, rich_text


_EDITOR_NOTE = re.compile(r"^\s*[（(]?(?:命题(?:说明|备注|意图)|审题(?:说明|备注)|审阅备注|教师备注|教学提示|(?:AI|模型)(?:说明|备注|审阅)|生成说明)\s*[:：]", re.I)


def paper_text(text):
    """Remove standalone editorial notes while keeping the author's task and examples."""
    return "\n".join(line for line in text.splitlines() if not _EDITOR_NOTE.match(line)).strip()


def exam_text(text):
    return re.sub(r"(?m)^[ \t]*▪[ \t]*", "", text)


def clear_numbering(paragraph):
    properties = paragraph._p.get_or_add_pPr()
    if properties.numPr is not None:
        properties.remove(properties.numPr)


def shade(element, fill="F1F5F9"):
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), fill)
    element.append(shading)


def setup_document(names, target_date, duration_minutes, *, exam_layout=False, unified=False):
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(2 if exam_layout else 1.8)
    section.left_margin = section.right_margin = Cm(2.2 if exam_layout else 1.9)
    section.header_distance = section.footer_distance = Cm(.8)
    for style_name, size in (("Normal",10.5),("Title",16),("Heading 1",12),("Heading 2",11)):
        style = doc.styles[style_name]
        style.font.name = "黑体" if exam_layout and style_name != "Normal" else "Times New Roman"
        if unified:
            size = {"Normal": 12, "Heading 1": 14, "Heading 2": 12}.get(style_name, size)
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0,0,0)
        fonts = style._element.get_or_add_rPr().get_or_add_rFonts()
        fonts.set(qn("w:eastAsia"), "黑体" if exam_layout and style_name != "Normal" else "宋体")
        for attribute in ("asciiTheme","hAnsiTheme","eastAsiaTheme","cstheme"):
            fonts.attrib.pop(qn("w:"+attribute),None)
        style.paragraph_format.line_spacing = 1.15 if style_name == "Normal" else 1.25
        style.paragraph_format.space_after = Pt(2 if style_name == "Normal" else 5)
        if exam_layout:
            properties = style._element.get_or_add_pPr()
            if properties.numPr is not None:
                properties.remove(properties.numPr)
            if style_name == "Normal":
                style.paragraph_format.line_spacing = 1.27
                style.paragraph_format.space_before = style.paragraph_format.space_after = Pt(3)
        if style_name != "Normal":
            style.font.bold = True
            style.paragraph_format.keep_with_next = True
            style.paragraph_format.space_before = Pt(8)
        if style_name == "Title":
            for border in list(style._element.get_or_add_pPr().findall(qn("w:pBdr"))):
                border.getparent().remove(border)
    header = section.header.paragraphs[0]
    header.text = "　".join(part for part in (f"学生：{'、'.join(names)}" if names else "", str(target_date or ""),
                                               f"{duration_minutes} 分钟" if duration_minutes and not exam_layout else "") if part)
    for run in header.runs:
        run.font.size = Pt(8)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if exam_layout:
        footer.add_run("第 ")
    fields = (("PAGE", " 页，共 " if unified else " 页 / 共 "), ("NUMPAGES", " 页"))
    for code, tail in fields if exam_layout else (("PAGE", ""),):
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), code)
        footer._p.append(field)
        if tail:
            footer.add_run(tail)
    doc.core_properties.author = "TutorOS"
    doc.core_properties.title = "英语定制靶向讲义"
    return doc


def heading(doc, text):
    paragraph = doc.add_paragraph(text, "Heading 1")
    shade(paragraph._p.get_or_add_pPr())


def line(doc, text, *, blank_width=8, exam_layout=False):
    paragraph = doc.add_paragraph()
    if exam_layout:
        text = exam_text(text)
        clear_numbering(paragraph)
        paragraph.paragraph_format.keep_together = True
    # 空白横线标准化；答案字段根本不进入学生分支。
    return rich_text(paragraph, text, blank_width=blank_width)


def framed_rows(doc, rows, *, centered=False, keep_with_next=False):
    section = doc.sections[-1]
    width = (section.page_width - section.left_margin - section.right_margin) // len(rows[0])
    frame = doc.add_table(rows=len(rows), cols=len(rows[0]))
    frame.autofit = False
    frame.alignment = WD_TABLE_ALIGNMENT.CENTER
    for column in frame.columns:
        column.width = width
    borders = OxmlElement("w:tblBorders")
    for name in ("top", "left", "bottom", "right", "insideH", "insideV"):
        edge = OxmlElement("w:" + name)
        edge.set(qn("w:val"), "nil" if name.startswith("inside") else "single")
        edge.set(qn("w:sz"), "6")
        edge.set(qn("w:color"), "000000")
        borders.append(edge)
    frame._tbl.tblPr.insert_element_before(borders, "w:tblLayout", "w:tblLook")
    for row, entries in zip(frame.rows, rows):
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for cell, text in zip(row.cells, entries):
            cell.width = width
            paragraph = cell.paragraphs[0]
            rich_text(paragraph, exam_text(text))
            clear_numbering(paragraph)
            paragraph.paragraph_format.keep_together = True
            paragraph.paragraph_format.keep_with_next = keep_with_next
            if centered:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    return frame


def table(doc, headers, rows, widths=None, *, compact=False, centered=False):
    result = doc.add_table(rows=1, cols=len(headers))
    result.autofit = False
    result.style = "Table Grid"
    if centered:
        result.alignment = WD_TABLE_ALIGNMENT.CENTER
    if widths:
        for column,width in zip(result.columns,widths):
            column.width = Cm(width)
    for index,label in enumerate(headers):
        cell = result.rows[0].cells[index]
        if centered:
            rich_text(cell.paragraphs[0], label, bold=True)
        else:
            cell.text = label
        shade(cell._tc.get_or_add_tcPr())
        for run in cell.paragraphs[0].runs:
            run.bold = True
    repeat = OxmlElement("w:tblHeader")
    result.rows[0]._tr.get_or_add_trPr().append(repeat)
    for row in rows:
        for index,text in enumerate(row):
            # 每行只创建一次，便于同页显示1v2左右两位学生。
            if index == 0:
                cells = result.add_row().cells
            rich_text(cells[index].paragraphs[0], str(text))
    borders = OxmlElement("w:tblBorders")
    for edge in ("top","left","bottom","right","insideH","insideV"):
        border = OxmlElement("w:"+edge)
        for key,value in (("val","single"),("sz","4"),("color","D9D9D9")):
            border.set(qn("w:"+key),value)
        borders.append(border)
    result._tbl.tblPr.append(borders)
    for row in result.rows:
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for index,cell in enumerate(row.cells):
            if widths:
                cell.width = Cm(widths[index])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            margins = OxmlElement("w:tcMar")
            for edge in ("top","bottom","left","right"):
                item = OxmlElement("w:"+edge)
                item.set(qn("w:w"),"45" if compact and edge in ("top", "bottom") else "90")
                item.set(qn("w:type"),"dxa")
                margins.append(item)
            cell._tc.get_or_add_tcPr().append(margins)
            for paragraph in cell.paragraphs:
                if centered:
                    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                paragraph.paragraph_format.space_before = Pt(0)
                paragraph.paragraph_format.space_after = Pt(0 if compact else 3)
                if compact:
                    paragraph.paragraph_format.line_spacing = 1.05
    spacer = doc.add_paragraph()
    spacer.paragraph_format.line_spacing = Pt(3)
    spacer.paragraph_format.space_after = Pt(3)
    return result


def compact_vocabulary(doc, words):
    """每行并排两词：中英讲解与默写，不打印逐词打卡和音节大表。"""
    rows = []
    for index in range(0, len(words), 2):
        row = []
        for offset in (0, 1):
            if index + offset < len(words):
                en, cn = words[index + offset]
                row.extend([en, cn, "________"])
            else:
                row.extend(["", "", ""])
        rows.append(row)
    if rows:
        table(doc, ["英文", "中文释义", "默写"] * 2, rows, [2.5, 3.7, 2.4] * 2, compact=True)


def option_text(value):
    # 去掉模型已有的选项字母，避免生成 A. A. word；不剥掉不定冠词 A。
    return re.sub(r"^\s*(?:[A-D][.．、:：)]|[（(][A-D][）)])\s*", "", value).strip()


def multiple_choice(doc, question, *, cloze=False, exam_layout=False):
    options = [option_text(exam_text(value) if exam_layout else value) for value in question["options"]]
    if not cloze:
        q = re.sub(rf"^\s*{question['no']}[.．、)]\s+", "", question["q"])
        if exam_layout:
            q = exam_text(q)
        paragraph = line(doc, f"{question['no']}. （    ）{q}", exam_layout=exam_layout)
        paragraph.paragraph_format.keep_with_next = True
    choice_grid(doc, options, exam_layout=exam_layout, prefix=str(question["no"]) + "." if cloze else "")


def choice_grid(doc, options, *, exam_layout=True, prefix=""):
    # Estimate printed width before assigning horizontal tab stops.
    font_size = doc.styles["Normal"].font.size
    longest = max(map(displayed_width, options)) * (font_size.pt / 10.5 if font_size else 1)
    section = doc.sections[-1]
    usable = (section.page_width - section.left_margin - section.right_margin) / Pt(1)
    short, medium = usable / 4 - 30, usable / 2 - 37
    columns = 1 if any("\n" in value for value in options) else (4 if longest <= short else 2 if longest <= medium else 1)
    for start in range(0, len(options), columns):
        paragraph = doc.add_paragraph()
        paragraph.paragraph_format.space_after = Pt(3 if exam_layout else 2)
        paragraph.paragraph_format.line_spacing = 1.27 if exam_layout else 1.1
        hanging = exam_layout and columns == 1
        indent = Cm(1.25 if hanging else .75)
        paragraph.paragraph_format.left_indent = indent
        paragraph.paragraph_format.first_line_indent = -indent
        paragraph.paragraph_format.keep_with_next = start + columns < len(options)
        if exam_layout:
            paragraph.paragraph_format.keep_together = True
            clear_numbering(paragraph)
        stops = paragraph.paragraph_format.tab_stops
        section = doc.sections[-1]
        content_width = section.page_width - section.left_margin - section.right_margin
        for position in range(columns):
            stops.add_tab_stop(Cm(.75) + position * content_width // columns, WD_TAB_ALIGNMENT.LEFT)
        if hanging:
            stops.add_tab_stop(indent, WD_TAB_ALIGNMENT.LEFT)
        if prefix and start == 0:
            paragraph.add_run(prefix)
        for index in range(start, min(start + columns, len(options))):
            gap = "\t" if hanging else " "
            rich_text(paragraph, f"\t{'ABCDE'[index]}.{gap}{options[index]}")
    return paragraph


def question_sentence(question):
    return re.sub(rf"^\s*{question['no']}[.．、)]\s*", "", paper_text(question["sentence"]))


def dictation_prompt(text):
    return re.sub(r"\s*[（(]建议[，,]不是真实错词[）)]\s*$", "", text).removeprefix("诊断词提示：")


def student_pages(doc, handout):
    title = doc.add_paragraph(handout["handout_title"], "Title")
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    heading(doc, "一、词汇复习")
    review = handout["part1_review_dictation"]
    compact_vocabulary(doc, [(w["en"], w["pos"] + " " + w["cn"]) for w in review["common_words"]])
    personal = review["personal_error_words"]
    names = list(personal)
    rows = []
    for index in range(max(len(personal[n]) for n in names)):
        rows.append([f"{index+1}. {dictation_prompt(personal[n][index]['cn_prompt'])}  ____________" if index < len(personal[n]) else ""
                     for n in names])
    if len(names) == 1:
        items = [row[0] for row in rows]
        rows = [[items[index], items[index+1] if index+1 < len(items) else ""] for index in range(0,len(items),2)]
        table(doc,[names[0]+"个人词汇默写", "续"],rows,[8.6,8.6],compact=True)
    else:
        table(doc,[n+"个人词汇默写" for n in names],rows,[17.2/len(names)]*len(names),compact=True)
    heading(doc,"二、词汇和句型")
    vocab = handout["part2_new_vocab_and_sentences"]
    compact_vocabulary(doc, [(v["word"],v["meaning"]) for v in vocab["phonics_drill_cards"]])
    doc.add_paragraph("重点句型", "Heading 2")
    for i,sentence in enumerate(vocab["key_sentences_fill"],1):
        line(doc,f"{i}. {sentence['cn']}\n{sentence['en_blank']}")
    if handout.get("knowledge_guide"):
        heading(doc, "题前知识点与解题方法")
        for section in handout["knowledge_guide"]:
            doc.add_paragraph(section["title"], "Heading 2")
            for index, point in enumerate(section["key_points"], 1):
                line(doc, f"{index}. {point}")
            line(doc, "步骤：" + " → ".join(section["steps"]))
            for example in section["worked_examples"]:
                line(doc, "例：" + example["example"] + "\n讲解：" + example["explanation"])
            line(doc, "易错提醒：" + "；".join(section["pitfalls"]))
    heading(doc,"三、练习")
    drills = handout["part3_wenzhou_drills"]
    doc.add_paragraph("词汇运用 A 选词填空", "Heading 2")
    table(doc,["Word Bank    " + "  |  ".join(drills["vocab_usage_a"]["word_bank"])],[],[17.2],compact=True)
    for question in drills["vocab_usage_a"]["questions"]:
        line(doc,f"{question['no']}. {question_sentence(question)}")
    doc.add_paragraph("词汇运用 B 根据提示填词", "Heading 2")
    for question in drills["vocab_usage_b"]:
        line(doc,f"{question['no']}. {question_sentence(question)}（{question['hint']}）")
    doc.add_paragraph("语法填空与短句运用", "Heading 2")
    line(doc,paper_text(drills["grammar_fill"]["passage_with_blanks"]))
    micro = drills["reading_or_cloze_micro"]
    micro_start = len(doc.paragraphs)
    doc.add_paragraph(micro["type"], "Heading 2")
    line(doc,paper_text(micro["content"]))
    for question in micro["questions"]:
        multiple_choice(doc, {**question, "q": paper_text(question["q"])}, cloze=micro["type"] == "完形")
    # 一页能容纳的小语篇尽量与选项同页，避免页末仅剩第一道选择题。
    micro_size = len(micro["content"]) + sum(len(q["q"]) + sum(map(len,q["options"])) for q in micro["questions"])
    if micro_size <= 3500:
        for paragraph in doc.paragraphs[micro_start:-1]:
            paragraph.paragraph_format.keep_with_next = True
    homework = list(filter(None, map(paper_text, handout["part4_homework"])))
    if homework:
        heading(doc,"四、作业")
        for item in homework:
            line(doc, "□ " + item)


def answer_pages(doc, body, *, new_page=False):
    title = doc.add_paragraph("参考答案与解析（教师版）", "Title")
    # 标题段落直接分页，避免正文恰好满页时空的page-break段落多产生一张白纸。
    title.paragraph_format.page_break_before = new_page
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    dashboard = body["teacher_dashboard"]
    heading(doc,"教学安排")
    doc.add_paragraph(dashboard["stage_diagnosis"])
    for phase in dashboard["time_allocation"]:
        doc.add_paragraph(f"{phase['phase']}  {phase['minutes']}分钟", "Heading 2")
        doc.add_paragraph(phase["script_and_tips"])
    doc.add_paragraph(dashboard["grammar_breakthrough"])
    for name,text in dashboard["individual_tips"].items():
        doc.add_paragraph(name+"："+text)
    handout = body["student_handout"]
    heading(doc,"词汇带读与搭配提示（教师用）")
    for word in handout["part2_new_vocab_and_sentences"]["phonics_drill_cards"]:
        doc.add_paragraph(f"{word['word']}：{word['syllables']}；{word['memory_tip']}；搭配：{word['collocation']}")
    heading(doc,"词汇默写与重点句型答案")
    for name,words in handout["part1_review_dictation"]["personal_error_words"].items():
        doc.add_paragraph(name+"："+"；".join(f"{i}. {w['answer']}" for i,w in enumerate(words,1)))
    for i,sentence in enumerate(handout["part2_new_vocab_and_sentences"]["key_sentences_fill"],1):
        doc.add_paragraph(f"句型{i}. {sentence['answer']}")
    drills = handout["part3_wenzhou_drills"]
    for label,items in (("词汇运用 A",drills["vocab_usage_a"]["questions"]),
                        ("词汇运用 B",drills["vocab_usage_b"]),
                        ("语法填空",drills["grammar_fill"]["answers"]),
                        ("阅读或完形",drills["reading_or_cloze_micro"]["questions"])):
        heading(doc,label+"答案与解析")
        for question in items:
            add_rich(doc, f"{question['no']}. {question['answer']}  {question['explanation']}")


def export_docx(plan, audience="student") -> bytes:
    if audience not in ("student","teacher","combined"):
        raise ValueError("请选择学生卷、教师答案或合订版。")
    if not plan.get("plan_body") or plan.get("status") == "draft":
        raise ValueError("请先解析讲义并核对，保存为待授课后下载。")
    from tutoros.prep import display_aliases, replace_text, validate_plan_body, requires_knowledge_guide
    validate_plan_body(plan["plan_body"],list(plan["alias_map"]),plan["duration_minutes"],plan["teaching_mode"],
                       require_knowledge_guide=requires_knowledge_guide(plan.get("syllabus_unit", "")))
    from tutoros.vocabulary import validate_plan_vocabulary, vocabulary_from_metadata
    validate_plan_vocabulary(plan["plan_body"], vocabulary_from_metadata(plan.get("syllabus_unit", "")))
    body = replace_text(plan["plan_body"], display_aliases(plan["alias_map"]))
    doc = setup_document(list(display_aliases(plan["alias_map"]).values()),plan["target_date"],plan["duration_minutes"])
    if audience in ("student","combined"):
        student_pages(doc,body["student_handout"])
    if audience in ("teacher","combined"):
        answer_pages(doc,body,new_page=audience == "combined")
    output = BytesIO()
    doc.save(output)
    return output.getvalue()
