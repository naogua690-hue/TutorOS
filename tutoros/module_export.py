"""单模块训练卷：先放知识点讲解（讲解卡），再放练习（题库抽题）。学生卷不含答案，教师版另给答案和解析。

只抽单句题（选择、填空）；默认只用“印刷答案 / 老师确认 / AI盲解一致”的题。
"""
from io import BytesIO
from tutoros.word_rich import add_rich, rich_text
import re
from itertools import groupby
from unicodedata import normalize as unicode_normalize

from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_TAB_LEADER

from tutoros.classroom import snapshot_question
from tutoros.database import connection
from tutoros.docx_export import (clear_numbering, exam_text, framed_rows, heading, line, multiple_choice,
                                 paper_text, setup_document, table)
from tutoros.exam_standard import no_cue_group
from tutoros.free_student_paper import has_given_word
from tutoros.knowledge import SOURCE_LABELS, get_card, get_module
from tutoros.questions import DRAW_TRUSTS, TRUST_LABELS, TRUST_RANK, blank_count, iter_questions
from tutoros.exam_standard import bank_item_problems

from tutoros.students import timestamp
from tutoros.word_bank import bank_words

EXPORT_TYPES = ("choice", "fill")
DEFAULT_MODULE_QUESTIONS = 10


def fit_question_groups(candidates, count, *, by_passage=False):
    """尽量填满小题数或篇数，同量时优先覆盖更多考点。"""
    best = {0: ([], set())}
    for group, hits in candidates:
        for n in sorted(best, reverse=True):
            total = n + (1 if by_passage else len(group))
            if total > count:
                continue
            prior, covered = best[n]
            if total not in best or len(covered | hits) > len(best[total][1]):
                best[total] = ([*prior, (group, hits)], covered | hits)
    return best[max(best)]


def join_items(items: list[str]) -> str:
    """把多条短句用分号连起来，去掉每条自带的句末标点，避免“。；”。"""
    return "；".join(i.strip().rstrip("。；;.") for i in items) + "。"


def clean_stem(stem: str) -> str:
    return re.sub(r"^\s*\d+\s*[.．、)）]\s*", "", stem).strip()


COMPLETION_DIRECTION = "根据中文补全句子，每空一词。"
_COMPLETION_PREFIX = re.compile(r"^根据(?:所给)?(?:中文|汉语)(?:提示)?(?:补全|完成)(?:英文)?句子[，,]\s*每空(?:限填)?(?:一|1)词[。．.：:]\s*")
_OTHER_BLANK_RULE = re.compile(r"每空|空(?:内|中|格)(?:限)?填|填(?:写|入)?(?:两个|两|三|2|3|多于|不超过)(?:个)?(?:单)?词|可填短语")


_PARAGRAPH_LABEL = re.compile(r"(?m)^([ \t　]*)(?:\[([A-Z])\]|\(([A-Z])\))[ \t　]*")
_PARAGRAPH_REF = re.compile(r"\[[A-Z]\]|\([A-Z]\)|\bpara(?:graph)?s?\b|段落|段首|段尾|第.{1,4}段|哪一?段|[A-Z]段", re.I)


def printed_passages(items, direction=""):
    """只在展示副本中移除未被题目引用的连续段首标记。"""
    groups = {}
    for q in items:
        if q and q.get("passage_id"):
            groups.setdefault(q["passage_id"], []).append(q)
    cleaned = {}
    for pid, group in groups.items():
        body = group[0].get("passage_body") or ""
        labels = [a or b for _, a, b in _PARAGRAPH_LABEL.findall(body)]
        if len(labels) < 2 or "".join(labels) != "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[:len(labels)]:
            continue
        plain = _PARAGRAPH_LABEL.sub(r"\1", body)
        references = [direction, plain]
        for q in group:
            references.extend([q["stem"], *q.get("options", [])])
            if q.get("qtype") == "task":
                references.extend(q.get("answers", []))
        if not any(_PARAGRAPH_REF.search(t) or t.strip() in labels for t in references if isinstance(t, str)):
            cleaned[pid] = plain
    return [{**q, "passage_body":cleaned[q["passage_id"]]} if q and q.get("passage_id") in cleaned else q
            for q in items]


def completion_stem(question):
    """Only lift an instruction if all the blanks really take a single word."""
    if question["qtype"] != "fill" or question.get("passage_id") or question.get("passage_body"):
        return None
    original = clean_stem(question["stem"])
    prefix = _COMPLETION_PREFIX.match(original)
    if prefix is None:
        return None
    stem = original[prefix.end():].strip()
    blanks = blank_count(stem)
    answers = question["answers"]
    if (not re.search(r"[\u4e00-\u9fff]", stem) or not blanks or not answers or (blanks > 1 and len(answers) != blanks)
            or any(not re.fullmatch(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", answer.strip()) for answer in answers)
            or _OTHER_BLANK_RULE.search(stem)):
        return None
    return stem


def select_questions(db_path, module_id: str, *, per_point: int = 6, trusts=DRAW_TRUSTS, exclude=(),
                     only_points=None) -> tuple[list[dict], dict]:
    """每个细分点按可信等级优先、难度由易到难选 per_point 道；一道题只用一次。返回（题目, 不足的细分点）。"""
    module = get_module(module_id)
    used, chosen, shortage = set(exclude), [], {}
    for point in module["points"]:
        if only_points is not None and point["id"] not in only_points:
            continue
        pool = [q for q in iter_questions(db_path, point_id=point["id"], trusts=tuple(trusts))
                if q["passage_id"] is None and q["qtype"] in EXPORT_TYPES and q["id"] not in used
                and not bank_item_problems(q) and (point["id"] != "Q02.2" or no_cue_group([q]))]
        pool.sort(key=lambda q: (TRUST_RANK[q["trust"]], q["id"]))
        picked = pool[:per_point]
        picked.sort(key=lambda q: (q["difficulty"], q["id"]))
        used |= {q["id"] for q in picked}
        chosen += [{**q, "_point": point["id"]} for q in picked]
        if len(picked) < per_point:
            shortage[point["id"]] = len(picked)
    return chosen, shortage


def _bullet(doc, text, bold_prefix=""):
    paragraph = doc.add_paragraph(style="List Bullet")
    if bold_prefix:
        paragraph.add_run(bold_prefix).bold = True
    rich_text(paragraph, text)
    paragraph.paragraph_format.space_after = Pt(1)
    return paragraph


def _student_overview(text):
    # Remove only standalone editorial notices, retaining teaching qualifications.
    notices = (
        "本讲解为待老师确认的草稿；例句用于讲解，不是正式题。",
        "本讲解为待老师确认的草稿。",
        "本讲解为待老师确认的草稿；",
        "讲解草稿须由老师结合实际进度确认。",
    )
    for notice in notices:
        text = text.replace(notice, "")
    return text.strip()


def _card_pages(doc, body: dict, *, include_notes=False) -> None:
    overview = _student_overview(body.get("overview", ""))
    if overview:
        doc.add_paragraph(overview)
    for section in body["sections"]:
        title = doc.add_paragraph()
        title.paragraph_format.keep_with_next = True
        title.paragraph_format.space_before = Pt(6)
        run = title.add_run(f"{section['title']}")
        run.bold = True
        for rule in section["rules"]:
            _bullet(doc, rule)
        if section.get("mnemonic"):
            memo = doc.add_paragraph()
            memo.add_run("记忆：").bold = True
            memo.add_run(section["mnemonic"])
        if section.get("table"):
            tb = section["table"]
            width = 17.2 / len(tb["headers"])
            table(doc, tb["headers"], tb["rows"], [width] * len(tb["headers"]), compact=True)
        for ex in section["examples"]:
            _bullet(doc, f"{ex['en']}　{ex['cn']}" + (f"（{ex['note']}）" if include_notes and ex.get("note") else ""), "例：")
        for c in section.get("contrasts", []):
            _bullet(doc, f"{c['wrong']}  →  {c['right']}　（{c['why']}）", "辨析：")
        if include_notes and section.get("pitfalls"):
            _bullet(doc, join_items(section["pitfalls"]), "易错：")


def _writing_space(doc, stem, *, together=False, exam_layout=False):
    # Support the upper end of a word range, such as “80–100 words”.
    lengths = [int(n) for n in re.findall(r"(?<!\d)(\d{2,3})\s*(?:words?\b|词)", stem, re.I)]
    target = max(lengths, default=80)
    rows = min(10, max(8, (target + 9) // 10)) if exam_layout else min(24, max(10, (target + 7) // 8 + 2))
    _answer_lines(doc, rows, together=together)


def _answer_lines(doc, rows, *, together=False):
    for index in range(rows):
        paragraph = doc.add_paragraph("\u00a0", "Normal")
        clear_numbering(paragraph)
        paragraph.paragraph_format.line_spacing = Pt(17)
        paragraph.paragraph_format.space_after = Pt(0)
        paragraph.paragraph_format.space_before = Pt(0)
        paragraph.paragraph_format.keep_with_next = index < (rows - 1 if together else 2)
        borders = OxmlElement("w:pBdr")
        for side in ("bottom", "between"):
            border = OxmlElement("w:" + side)
            for attribute, value in (("val", "single"), ("sz", "4"), ("space", "1"), ("color", "999999")):
                border.set(qn("w:" + attribute), value)
            borders.append(border)
        paragraph._p.get_or_add_pPr().insert_element_before(borders, "w:spacing")


def print_writing_task(doc, stem, *, number=None, together=True, answer_space=True):
    main, context, closing = [], [], []
    for text in exam_text(stem).splitlines():
        if closing or text.startswith("落款："):
            if text.strip():
                closing.append(text)
        elif text.startswith("情境资料："):
            context.append([text.removeprefix("情境资料：").strip()])
        elif text.strip():
            main.append(text)
    if number is not None and main:
        main[0] = f"{number}. {main[0]}"
    for i, text in enumerate(main):
        line(doc, text, exam_layout=True).paragraph_format.keep_with_next = True
        if i == 0 and context:
            framed_rows(doc, context, keep_with_next=True)
    if answer_space:
        _writing_space(doc, stem, together=together, exam_layout=True)
    for text in closing:
        line(doc, text, exam_layout=True)


def split_passage_notes(body):
    passage, notes = [], []
    for text in body.splitlines():
        text = re.sub(r"^\s*阅读(?:下面|下列)?(?:的)?(?:短文|文章|材料)[，,]\s*完成\s*(?:第\s*)?\d+\s*"
                      r"(?:[-–—~～至到]\s*(?:第\s*)?\d+)?\s*(?:小题|题)\s*[。．.]\s*", "", text)
        if not paper_text(text):
            continue
        if re.match(r"^(?:词语帮助|词汇提示|词汇注释|生词注释|备注|注)\s*[（(:：]", text.strip()):
            notes.append(text)
        elif text.strip():
            passage.append(text)
    return passage, notes


def _student_stem(text):
    lines, notes = split_passage_notes(text)
    stem = clean_stem("\n".join(lines))
    while match := re.search(r"\s*[（(]([^()（）\n]+)[）)]\s*[。.]?$", stem):
        if not re.search(r"[：:]", match[1]) or not re.search(r"[\u4e00-\u9fff]", match[1]):
            break
        notes.insert(0, match[1])
        stem = stem[:match.start()].rstrip()
    return stem, notes


PASSAGE_BLANK = re.compile(r"[（(]\s*(\d+)\s*[）)]\s*_{2,}|_{2,}\s*(\d+)\s*_{2,}")
_DUPLICATE_CUE = re.compile(r"(_{2,}[ \t]*[（(]([^()（）\n]+)[）)])[ \t]*[（(]([^()（）\n]+)[）)]")


def collapse_duplicate_slot_cues(body):
    def remove_duplicate(match):
        first, second = (unicode_normalize("NFKC", match[i]).strip().casefold() for i in (2, 3))
        return match[1] if first == second else match[0]
    return _DUPLICATE_CUE.sub(remove_duplicate, body)
CLOZE_DIRECTION = "阅读下面短文，从每题的四个选项中选出最佳答案。"
CLOZE_PRINT_DIRECTION = CLOZE_DIRECTION + "请直接在选项处圈出所选字母。"
_CLOZE_SOURCE_DIRECTION = re.compile(
    r"^\s*阅读(?:下面|以下|下列)?(?:的)?(?:短文|文章|材料)[，,]\s*(?:请)?(?:从|在)[^。\n]{0,40}选项(?:中|里)?\s*"
    r"(?:选出|选择)\s*(?:最合适的(?:一项|选项|答案)|最佳(?:答案|选项)|正确的?(?:一项|选项|答案))"
    r"[。．.]\s*(?:每个编号对应一个空[。．.]\s*)?"
)


def paper_question_start(chapters, index):
    return 1 + sum(len(b.get("questions", [])) for c in chapters[:index] for b in c["blocks"])


def printable_bank_passage(questions):
    """Expand numbered source slots while retaining the verbatim bank passage."""
    first = questions[0]
    body = first.get("passage_body") or ""
    if first["qtype"] not in {"fill", "cloze"} or not re.search(r"\[\d+\]", body):
        return body
    cues = {}
    for q in questions:
        match = re.search(r"____\s*[（(]([^（）()]+)[）)]", q.get("stem", ""))
        cues[q.get("no")] = f"（{match[1]}）" if match else ""
    def slot(match):
        n = int(match[1])
        return f"({n}) ____" + cues.get(n, "")
    body = re.sub(r"\[(\d+)\]", slot, body)
    source = (first.get("verify_info") or {}).get("tt_source", {})
    words = source.get("word_bank")
    if words and "词框：" not in body and "Word bank:" not in body:
        body = "词框：" + " | ".join(words) + "\n" + body
    instruction = source.get("instruction")
    if instruction and first["qtype"] == "fill":
        body = instruction + "\n" + body
    return body


def cloze_passage_view(questions, start):
    """Create the numbered, printable text for a complete cloze passage."""
    first = questions[0]
    if not first.get("passage_id") or any(q["qtype"] != "cloze" or q["passage_id"] != first["passage_id"] for q in questions):
        return "", {}
    passage, notes = split_passage_notes(printable_bank_passage(questions))
    passage = "\n".join(_CLOZE_SOURCE_DIRECTION.sub("", p).strip() for p in passage).strip()
    mapping = {q["no"]: n for n, q in enumerate(questions, start)}
    if [int(m[1] or m[2]) for m in PASSAGE_BLANK.finditer(passage)] != list(mapping) or len(mapping) != len(questions):
        return "", {}
    body = PASSAGE_BLANK.sub(lambda m: f"({mapping[int(m[1] or m[2])]}) ____", passage)
    # Keep visible vocabulary help, omitting any entry that gives a scored answer.
    answer_terms = {q["options"]["ABCD".index(q["answers"][0])].casefold() for q in questions
                    if len(q["options"]) == 4 and len(q["answers"]) == 1 and q["answers"][0] in tuple("ABCD")}
    glosses = []
    for note in notes:
        if match := re.match(r"^(?:词语帮助|词汇提示|词汇注释|生词注释)(?:[（(][^）)]*[）)])?\s*[：:]\s*(.*)$", note.strip()):
            for gloss in re.split(r"[；;]", match[1].rstrip("。")):
                if entry := re.fullmatch(r"\s*([A-Za-z][A-Za-z '\-’]+)[：:]\s*([^：:]+)", gloss):
                    if not any(re.search(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", entry[1].casefold())
                               for term in answer_terms):
                        glosses.append(gloss.strip())
    if glosses:
        body += "\n词汇参考：" + "；".join(dict.fromkeys(glosses)) + "。"
    return body, mapping


def reading_student_stem(stem):
    return re.sub(r"^根据阅读\s*[A-F]\s*篇[，,]\s*选择最佳答案[。.]\s*(?=\S)", "", stem)


def _passage_line(doc, text, *, width=8, exam_layout=False):
    paragraph = line(doc, text, blank_width=width, exam_layout=exam_layout)
    if exam_layout and text.strip():
        paragraph.paragraph_format.line_spacing = 1.35
        paragraph.paragraph_format.first_line_indent = Pt(21)
        paragraph._p.get_or_add_pPr().get_or_add_ind().set(qn("w:firstLineChars"), "200")
    return paragraph


def _selection_task(doc, body, numbered, *, answer_space=True):
    parts = body.splitlines()
    if len(numbered) != 5 or len(parts) < 6 or not all(
        re.match(rf"^\s*{letter}[.．、]\s*\S", option) for letter, option in zip("ABCDE", parts[-5:])
    ):
        return False
    selection = numbered[:4]
    mapping = {q["no"]: number for number, q in selection}
    passage = "\n".join(parts[:-5])
    if [int(m[1] or m[2]) for m in PASSAGE_BLANK.finditer(passage)] != list(mapping):
        return False
    passage = PASSAGE_BLANK.sub(lambda m: f"({mapping[int(m[1] or m[2])]}) ____", passage)
    for text in passage.splitlines():
        _passage_line(doc, text, exam_layout=True)
    framed_rows(doc, [[text.strip()] for text in parts[-5:]], keep_with_next=True)
    if answer_space:
        answers = line(doc, "\t".join(f"{number}. ________" for number, _ in selection), exam_layout=True)
        stops = answers.paragraph_format.tab_stops
        section = doc.sections[-1]
        width = section.page_width - section.left_margin - section.right_margin
        for column in range(1, 4):
            stops.add_tab_stop(width * column // 4)
        answers.paragraph_format.keep_with_next = True
    number, question = numbered[-1]
    _print_question(doc, number, question, _student_stem(question["stem"])[0], exam_layout=True,
                    answer_space=answer_space)
    return True


def _compact_questions(doc, questions, start, evidence_first, evidence_task, has_cloze_direction=False, *,
                       wide_fill=False, exam_layout=False, exam_block=None, teaching_notes=None):
    cloze_directions_printed = has_cloze_direction
    reading_slots = {}
    if exam_block and exam_block.get("id") == "reading":
        from tutoros.free_exam import resolve_reading_slots

        reading_slots = {slot["passage_id"]: slot["passage_slot"]
                         for slot in resolve_reading_slots({**exam_block}, questions) if slot["passage_id"] is not None}
    for passage_id, rows in groupby(enumerate(questions, start), key=lambda pair: pair[1].get("passage_id")):
        numbered = list(rows)
        first = numbered[0][1]
        if first["qtype"] != "cloze":
            cloze_directions_printed = has_cloze_direction
        if not passage_id:
            stems = [_student_stem(q["stem"])[0] for _, q in numbered]
            instruction = "每空限填一个适当的词。"
            if len(stems) > 1 and all(q["qtype"] == "fill" and all(" " not in a.strip() for a in q["answers"])
                                      for _, q in numbered) and any(s.startswith(instruction) for s in stems):
                line(doc, instruction, exam_layout=exam_layout).paragraph_format.keep_with_next = True
                stems = [s.removeprefix(instruction).strip() for s in stems]
            for (n, q), stem in zip(numbered, stems):
                _print_question(doc, n, q, stem, wide_fill=wide_fill, exam_layout=exam_layout,
                                answer_space=teaching_notes is None)
                if teaching_notes is not None:
                    teaching_notes([(n, q)])
            continue
        passage, _ = split_passage_notes(printable_bank_passage([q for _, q in numbered]))
        body = "\n".join(passage)
        if first["qtype"] == "fill":
            body = collapse_duplicate_slot_cues(body)
        if exam_block and exam_block.get("zhejiang_task") and _selection_task(
                doc, body, numbered, answer_space=teaching_notes is None):
            if teaching_notes is not None:
                teaching_notes(numbered)
            continue
        if passage_id in reading_slots:
            label = line(doc, chr(ord("A") + reading_slots[passage_id]), exam_layout=exam_layout)
            label.runs[0].bold = True
            label.paragraph_format.keep_with_next = True
            label.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if exam_layout and (words := bank_words(body, preserve_case=True)):
            columns = len(words) if len(words) <= 5 else (len(words) + 1) // 2
            table_rows = [words[i:i + columns] for i in range(0, len(words), columns)]
            table_rows[-1] += [""] * (columns - len(table_rows[-1]))
            framed_rows(doc, table_rows, centered=True, keep_with_next=True)
            body = re.sub(r"(?im)^[ \t]*(?:词框|Word bank)[ \t]*[:：].*(?:\n|$)", "", body, count=1)
        mapping = {q["no"]: n for n, q in numbered}
        source_numbers = [int(m[1] or m[2]) for m in PASSAGE_BLANK.finditer(body)]
        inline = (all(q["qtype"] in ("fill", "cloze") for _, q in numbered) and
                  len(source_numbers) == len(numbered) and set(source_numbers) == mapping.keys())
        if inline:
            def slot(match):
                number = mapping[int(match[1] or match[2])]
                return f"{number}.\u00a0____" if exam_block and first["qtype"] == "fill" else f"({number}) ____"
            body = PASSAGE_BLANK.sub(slot, body)
            if exam_block and first["qtype"] == "fill":
                body = re.sub(r"(_{2,})[ \t]+(?=[（(])", r"\1" + "\u00a0", body)
        inline_cloze = inline and first["qtype"] == "cloze"
        if inline_cloze:
            cloze_body, _ = cloze_passage_view([q for _, q in numbered], numbered[0][0])
            body = cloze_body or body
        keep_passage = inline_cloze and len(numbered) <= 10 and len(body) <= 1000
        paragraph_start = len(doc.paragraphs) if keep_passage else None
        if inline_cloze:
            if not cloze_directions_printed and not re.match(r"^阅读", body):
                line(doc, CLOZE_PRINT_DIRECTION, exam_layout=exam_layout).paragraph_format.keep_with_next = True
            cloze_directions_printed = True
        width = 18 if inline and first["qtype"] == "fill" and (wide_fill or has_given_word(body)) else 8
        for paragraph_index, text in enumerate(body.splitlines()):
            paragraph = _passage_line(doc, text, width=width, exam_layout=exam_layout)
            if inline_cloze and paragraph_index == 0 and numbered[0][0] != start:
                paragraph.paragraph_format.space_before = Pt(4)
        if teaching_notes is None and evidence_first and first["qtype"] == "reading":
            task = evidence_task or "写出你从通知或文章中确认的一条关键信息。"
            prompt = line(doc, task + " 抄写一句能支持你判断的原文。", exam_layout=exam_layout)
            prompt.paragraph_format.keep_with_next = True
            _answer_lines(doc, 3)
            doc.add_page_break()
        for n, q in numbered:
            if inline and q["qtype"] == "fill":
                continue
            stem = "" if inline else _student_stem(q["stem"])[0]
            if q["qtype"] in ("reading", "choice"):
                stem = reading_student_stem(stem)
            _print_question(doc, n, q, stem, wide_fill=wide_fill, exam_layout=exam_layout,
                            answer_space=teaching_notes is None)
            if teaching_notes is None and q.get("evidence_inline"):
                doc.paragraphs[-1].paragraph_format.keep_with_next = True
                evidence = doc.add_paragraph("原文依据：")
                clear_numbering(evidence)
                evidence.paragraph_format.keep_together = True
                section = doc.sections[-1]
                width = section.page_width - section.left_margin - section.right_margin
                evidence.paragraph_format.tab_stops.add_tab_stop(width - Cm(.2), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.LINES)
                evidence.add_run("\t")
                evidence.paragraph_format.space_before = Pt(6)
                evidence.paragraph_format.space_after = Pt(6)
        if teaching_notes is not None:
            teaching_notes(numbered)
        elif paragraph_start is not None:
            for paragraph in doc.paragraphs[paragraph_start:-1]:
                paragraph.paragraph_format.keep_with_next = True


def _print_question(doc, n, q, stem, *, wide_fill=False, exam_layout=False, answer_space=True):
    if exam_layout:
        stem = exam_text(stem)
    if len(q["options"]) == 4:
        multiple_choice(doc, {"no": n, "q": stem, "options": q["options"]}, cloze=not stem, exam_layout=exam_layout)
    elif q["options"]:
        line(doc, f"{n}. （    ）{stem}", exam_layout=exam_layout).paragraph_format.keep_with_next = True
        line(doc, "　　".join(f"{'ABCDE'[i]}. {o}" for i, o in enumerate(q["options"])), exam_layout=exam_layout)
    elif exam_layout and q["qtype"] == "writing":
        print_writing_task(doc, stem, number=n, answer_space=answer_space)
    else:
        width = 18 if q["qtype"] == "fill" and (wide_fill or has_given_word(stem)) else 8
        prompt = line(doc, f"{n}. {stem}", blank_width=width, exam_layout=exam_layout)
        if answer_space and q["qtype"] == "writing":
            prompt.paragraph_format.keep_with_next = True
            _writing_space(doc, stem, together=True)
        elif answer_space and q["qtype"] == "task" and not blank_count(stem):
            ans = "".join(str(a).strip() for a in (q.get("answers") or []))
            if not (len(ans) == 1 and ans.upper() in "ABCDE"):
                prompt.paragraph_format.keep_with_next = True
                _answer_lines(doc, 2, together=True)


def _question_pages(doc, questions: list[dict], *, start=1, evidence_first=False, evidence_task="",
                    compact=False, has_cloze_direction=False, wide_fill=False, exam_layout=False, exam_block=None,
                    teaching_notes=None) -> None:
    if not exam_block:
        questions = printed_passages(questions)
    if compact:
        _compact_questions(doc, questions, start, evidence_first, evidence_task, has_cloze_direction,
                           wide_fill=wide_fill, exam_layout=exam_layout, exam_block=exam_block,
                           teaching_notes=teaching_notes)
        return
    passage_id = None
    for n, q in enumerate(questions, start):
        if q.get("passage_id") and q["passage_id"] != passage_id:
            heading(doc, "阅读材料")
            body = q["passage_body"]
            if re.search(r"\[\d+\]", body) and q["qtype"] in {"fill", "cloze"}:
                group = [item for item in questions if item.get("passage_id") == q["passage_id"]]
                body = printable_bank_passage(group)
            passage, _ = split_passage_notes(body)
            for paragraph in passage:
                line(doc, paragraph)
            if evidence_first and q["qtype"] == "reading":
                task = evidence_task or "写出你从通知或文章中确认的一条关键信息。"
                prompt = line(doc, task + " 抄写一句能支持你判断的原文。")
                prompt.paragraph_format.keep_with_next = True
                _answer_lines(doc, 3)
                doc.add_page_break()
        passage_id = q.get("passage_id")
        stem = clean_stem(paper_text(q["stem"]))
        if len(q["options"]) == 4:
            multiple_choice(doc, {"no": n, "q": stem, "options": q["options"]})
        elif q["options"]:
            line(doc, f"{n}. （    ）{stem}")
            line(doc, "　　".join(f"{'ABCDE'[i]}. {o}" for i, o in enumerate(q["options"])))
        else:
            width = 18 if q["qtype"] == "fill" and (wide_fill or has_given_word(stem)) else 8
            prompt = line(doc, f"{n}. {stem}", blank_width=width)
            if q["qtype"] == "writing":
                prompt.paragraph_format.keep_with_next = True
                _writing_space(doc, stem, together=True)
            elif q["qtype"] == "task" and not blank_count(stem):
                ans = "".join(str(a).strip() for a in (q.get("answers") or []))
                if not (len(ans) == 1 and ans.upper() in "ABCDE"):
                    prompt.paragraph_format.keep_with_next = True
                    _answer_lines(doc, 2, together=True)


def _answer_pages(doc, questions: list[dict], *, start=1, compact=False) -> None:
    passage_id = None
    cloze_numbers = {}
    for n, q in enumerate(questions, start):
        if q.get("passage_id") and q["passage_id"] != passage_id:
            _, notes = split_passage_notes(q["passage_body"])
            for note in notes:
                doc.add_paragraph(note)
            if compact and q["qtype"] == "cloze":
                group = [item for item in questions if item.get("passage_id") == q["passage_id"]]
                _, cloze_numbers = cloze_passage_view(group, n)
        passage_id = q.get("passage_id")
        if compact:
            _, glosses = _student_stem(q["stem"])
            if glosses:
                doc.add_paragraph(f"{n}. 词语注释　" + "　".join(glosses))
        answer = "、".join(q["answers"]) if q["qtype"] == "choice" or blank_count(q["stem"]) > 1 else " / ".join(q["answers"])  # 多空按顺序用顿号，单空的多种写法用斜杠
        text = f"{n}. {answer}"
        if q["options"] and len(q["answers"]) == 1 and q["answers"][0] in tuple("ABCDE"):
            index = "ABCDE".index(q["answers"][0])
            text += f"（{q['options'][index]}）" if index < len(q["options"]) else ""
        explanation = paper_text(q["explanation"])
        if compact and q["qtype"] == "cloze":
            explanation = re.sub(r"(第\s*[（(]?\s*)(\d+)(?=\s*[）)]?\s*(?:空|小题|题))",
                                 lambda m: m[1] + str(cloze_numbers.get(int(m[2]), int(m[2]))), explanation)
        if q["qtype"] == "writing":
            label = doc.add_paragraph(f"{n}. 写作评分")
            label.runs[0].bold = True
            label.paragraph_format.keep_with_next = True
            for criterion in re.split(r"\n+|；(?=(?:信息|内容|组织|表达|语言|写作|格式))", answer):
                if criterion.strip():
                    paragraph = add_rich(doc, criterion.strip())
                    paragraph.paragraph_format.keep_together = True
                    paragraph.paragraph_format.keep_with_next = True
            note = doc.add_paragraph("组织按实际写出的顺序与衔接给分。信息遗漏只计入信息项，同一处问题只扣一次。")
            note.paragraph_format.keep_together = True
            if explanation:
                paragraph = add_rich(doc, explanation)
                paragraph.paragraph_format.widow_control = True
        else:
            paragraph = doc.add_paragraph()
            rich_text(paragraph, text, bold=True)
            if explanation:
                rich_text(paragraph, "　" + explanation)
            if compact and q["qtype"] == "cloze" and q.get("id"):
                paragraph.add_run(f"　题库 #{q['id']}").font.size = Pt(8.5)
        tags = "；".join(f"{k}：{v}" for k, v in q["error_tags"].items())
        if tags:
            note = add_rich(doc, "　　错因：" + tags)
            run = note.runs[0]
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
        if not compact and passage_id and q["no"] is not None and q["no"] != n:
            run = doc.add_paragraph().add_run(f"　　原题 {q['no']}")
            run.font.size = Pt(8.5)
            run.font.color.rgb = RGBColor(0x77, 0x77, 0x77)


def _render_docx(module, card, questions, audience, paper_id):
    doc = setup_document([], "", 0)
    header = doc.sections[0].header.paragraphs[0]
    header.text = f"卷号 P{paper_id} | 学生：____________ | 日期：____________"
    for run in header.runs:
        run.font.size = Pt(8)
    doc.core_properties.title = f"{module['name']}专项训练"
    if audience in ("student", "combined"):
        doc.add_paragraph(f"{module['name']} 专项训练", "Title")
        if card["status"] != "confirmed":
            warn = doc.add_paragraph()
            run = warn.add_run("⚠ 本讲解卡尚未经老师确认，仅供老师检查。")
            run.font.color.rgb = RGBColor(0xC0, 0, 0)
        heading(doc, "一、知识点讲解")
        _card_pages(doc, card["body"], include_notes=audience == "combined")
        heading(doc, "二、练习")
        _question_pages(doc, questions)
    if audience in ("teacher", "combined"):
        if audience == "combined":
            doc.add_page_break()
        else:
            doc.add_paragraph(f"{module['name']} 专项训练 · 教师版", "Title")
        heading(doc, "参考答案与解析（教师用）")
        _answer_pages(doc, questions)
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def export_module_docs(db_path, module_id: str, *, per_point=6, audiences=("student", "teacher", "combined"),
                       include_unconfirmed_card=False, trusts=DRAW_TRUSTS, session_id=None):
    """同一份练习卷的不同 Word 版本使用同一卷号、题序。"""
    audiences = tuple(audiences)
    if not audiences or any(audience not in ("student", "teacher", "combined") for audience in audiences):
        raise ValueError("导出类型应为学生卷、教师版或合订版。")
    if not 1 <= per_point <= 15:
        raise ValueError("每个细分点最多抽15道。")
    module = get_module(module_id)
    card = get_card(db_path, module_id)
    if card is None or (card["status"] != "confirmed" and not include_unconfirmed_card):
        raise ValueError(f"「{module['name']}」的讲解卡还没有确认。训练卷必须带讲解，请先到知识库确认讲解卡。")
    questions, shortage = select_questions(db_path, module_id, per_point=per_point, trusts=trusts)
    if not questions and any(audience != "teacher" for audience in audiences):
        raise ValueError("题库里这个模块还没有可用的题。请先导入资料或用 AI 出题。")
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if session_id is not None and not conn.execute("SELECT 1 FROM sessions WHERE id=? AND archived=0", (session_id,)).fetchone():
            raise ValueError("所选课次不存在或已作废，请重新选择。")
        paper_id = conn.execute("INSERT INTO papers(session_id,module_id,title,created_at) VALUES (?,?,?,?)",
                                (session_id, module_id, f"{module['name']}专项训练", timestamp())).lastrowid
        conn.executemany("INSERT INTO paper_questions(paper_id,no,question_id,snapshot) VALUES (?,?,?,?)",
                         [(paper_id, index, q["id"], snapshot_question(q)) for index, q in enumerate(questions, 1)])
        files = {audience: _render_docx(module, card, questions, audience, paper_id) for audience in audiences}
    report = {"questions": len(questions), "shortage": shortage, "card_status": card["status"],
              "card_source": SOURCE_LABELS[card["source"]], "paper_id": paper_id,
              "by_trust": {t: sum(1 for q in questions if q["trust"] == t) for t in TRUST_LABELS if any(q["trust"] == t for q in questions)}}
    return files, report


def export_module_docx(db_path, module_id: str, *, per_point: int = 6, audience: str = "student",
                       include_unconfirmed_card: bool = False, trusts=DRAW_TRUSTS, session_id=None) -> tuple[bytes, dict]:
    files, report = export_module_docs(db_path, module_id, per_point=per_point, audiences=(audience,),
                                       include_unconfirmed_card=include_unconfirmed_card, trusts=trusts, session_id=session_id)
    return files[audience], report
