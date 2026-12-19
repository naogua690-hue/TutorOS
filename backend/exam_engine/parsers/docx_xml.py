"""Read visible Word content in body order, retaining native math and images."""

import re
from itertools import count
from lxml import etree
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from ..ast_schema import (
    AnnotationNode,
    AnswerBoxBlock,
    BlankNode,
    InlineImageNode,
    MathNode,
    OptionItem,
    StimulusBlock,
    TableBlock,
    TableCell,
    TextMarks,
    TextRun,
)


def iter_body_nodes(doc):
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield Table(child, doc)


def val(node, name):
    item = node.find(qn(name))
    return item.get(qn("w:val")) if item is not None else None


def visible(node):
    return "".join(n.text or "" for n in node.iter(qn("w:t")))


class FormulaAndMediaExtractor:
    def __init__(self, assets):
        self.assets = assets

    def read(self, node, part):
        if node.tag in (qn("m:oMath"), qn("m:oMathPara")):
            return MathNode(
                raw_omml=etree.tostring(node, encoding="unicode"),
                display_mode=node.tag == qn("m:oMathPara"),
            )
        for img in node.iter():
            rid = img.get(qn("r:embed")) or img.get(qn("r:id"))
            rel = part.rels.get(rid)
            if (
                rel
                and not rel.is_external
                and rel.target_part.content_type.startswith("image/")
            ):
                asset_id = self.assets.put(rel.target_part.blob)
                if node.tag == qn("w:object"):
                    return MathNode(fallback_asset_id=asset_id, needs_formula_ocr=True)
                size = next(node.iter(qn("wp:extent")), None)
                desc = next(node.iter(qn("wp:docPr")), None)
                return InlineImageNode(
                    asset_id=asset_id,
                    alt=desc.get("descr", "") if desc is not None else "",
                    width_mm=int(size.get("cx")) / 36000 if size is not None else None,
                    height_mm=int(size.get("cy")) / 36000 if size is not None else None,
                )

        if node.tag == qn("w:object"):
            # An OLE object can exist without a preview. Keep its position.
            return MathNode(needs_formula_ocr=True)
        return None


class LegacyAnnotationConverter:
    # Preserve raw glyphs for font variants and unresolved positions.
    _kingsoft = str.maketrans(
        dict(zip("579ABCEFIJNQRTUVWZ\\^:L", "ˈˌˌæɑɒəʃɪuŋʌɔðʊʒθɛɜɡːɚ"))
    )
    _gwipa = str.maketrans({"E": "ə", "S": "ʃ", "Z": "ʒ", "N": "ŋ", "T": "θ", "D": "ð"})

    @classmethod
    def convert(cls, font, text):
        font_id = font.strip().casefold()
        mapping = {"kingsoft phonetic plain": cls._kingsoft, "gwipa": cls._gwipa}.get(
            font_id
        )
        if mapping is None:
            return None
        # Symbol-font code units in w:sym commonly use Microsoft's F000 offset.
        latin = "".join(
            chr(ord(c) - 0xF000) if 0xF020 <= ord(c) <= 0xF0FF else c for c in text
        )
        return AnnotationNode(
            kind="ipa",
            annotation=latin.translate(mapping),
            raw_text=text,
            source_font=font,
        )


class RunCoalescer:
    def __init__(self, assets):
        self.media = FormulaAndMediaExtractor(assets)
        self.blank_sequence = count(1)

    def read(self, p):
        items = []

        def add(node):
            if (
                isinstance(node, TextRun)
                and items
                and isinstance(items[-1], TextRun)
                and items[-1].marks == node.marks
            ):
                items[-1].text += node.text
            elif node is not None:
                items.append(node)

        def visit(node, marks, font):
            tag = node.tag
            if (
                tag
                == "{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent"
            ):
                # Only one representation is visible in Word.
                for branch in node:
                    start = len(items)
                    for el in branch:
                        visit(el, marks, font)
                    if len(items) > start:
                        break
                return
            if tag == qn("w:footnoteReference"):
                ref = node.get(qn("w:id"), "")
                add(AnnotationNode(kind="footnote_ref", annotation=ref))
                return
            if tag == qn("w:r"):
                props = node.find(qn("w:rPr"))
                if props is not None:
                    marks = TextMarks()
                    for field, prop in (
                        ("bold", "b"),
                        ("italic", "i"),
                        ("strike", "strike"),
                        ("underline", "u"),
                    ):
                        el = props.find(qn("w:" + prop))
                        setattr(
                            marks,
                            field,
                            el is not None
                            and el.get(qn("w:val"))
                            not in {"none", "false", "0", "off"},
                        )
                    marks.emphasis_dot = val(props, "w:em") in ("underDot", "dot")
                    marks.superscript = val(props, "w:vertAlign") == "superscript"
                    marks.subscript = val(props, "w:vertAlign") == "subscript"
                    marks.color_hex = val(props, "w:color")
                    fonts = props.find(qn("w:rFonts"))
                    if fonts is not None:
                        font = fonts.get(qn("w:ascii"), "")
            if tag == qn("w:ruby"):
                base, rt = node.find(qn("w:rubyBase")), node.find(qn("w:rt"))
                if base is not None and rt is not None:
                    text, annotation = visible(base), visible(rt)
                    lid = node.find("./" + qn("w:rubyPr") + "/" + qn("w:lid"))
                    lang = lid.get(qn("w:val"), "") if lid is not None else ""
                    pinyin = lang.startswith("zh") or (
                        re.search(r"[\u3400-\u9fff]", text)
                        and re.fullmatch(
                            r"[A-Za-züāáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜńňḿ\s1-5'’-]+", annotation
                        )
                    )
                    add(
                        AnnotationNode(
                            kind="pinyin" if pinyin else "ruby",
                            base_text=text,
                            annotation=annotation,
                        )
                    )
                return
            if tag in (
                qn("m:oMath"),
                qn("m:oMathPara"),
                qn("w:drawing"),
                qn("w:object"),
                qn("w:pict"),
            ):
                add(self.media.read(node, p.part))
                return
            if tag == qn("w:sym"):
                code = node.get(qn("w:char"), "")
                if re.fullmatch(r"[0-9A-Fa-f]{1,4}", code):
                    original = chr(int(code, 16))
                    add(
                        LegacyAnnotationConverter.convert(
                            node.get(qn("w:font"), font), original
                        )
                        or TextRun(text=original, marks=marks)
                    )
                return
            if tag in (qn("w:t"), qn("w:tab"), qn("w:br")):
                txt = node.text or {qn("w:tab"): "\t", qn("w:br"): "\n"}.get(tag, "")
                add(
                    LegacyAnnotationConverter.convert(font, txt)
                    or TextRun(text=txt, marks=marks)
                )
                return
            if tag not in (qn("w:rPr"), qn("w:pPr"), qn("w:del")):
                for child in node:
                    visit(child, marks, font)

        visit(p._p, TextMarks(), "")
        output = []
        for item in items:
            if not isinstance(item, TextRun):
                output.append(item)
                continue
            teacher = item.marks.underline and (item.marks.color_hex or "").upper() in {
                "C00000",
                "FF0000",
                "0000FF",
                "0070C0",
            }
            if teacher or (item.marks.underline and item.text.isspace()):
                clean = item.text.strip().strip("_").strip()
                match = re.match(r"^_+(\d+)_+(.*)$", item.text.strip())
                output.append(
                    BlankNode(
                        blank_id=f"blank-{next(self.blank_sequence)}",
                        width_chars=max(1, len(item.text)),
                        question_no=match[1] if match else None,
                        answer=(match[2].strip("_ ") if match else clean)
                        if teacher
                        else "",
                    )
                )
                continue
            pattern = r"(_{3,}(?:\d+_{3,})?)"
            if any(
                el.get(qn("w:leader")) in {"underscore", "heavy"}
                for el in p._p.iter(qn("w:tab"))
            ):
                pattern = r"(_{3,}(?:\d+_{3,})?|\t)"
            for idx, text in enumerate(re.split(pattern, item.text)):
                if idx % 2:
                    output.append(
                        BlankNode(
                            blank_id=f"blank-{next(self.blank_sequence)}",
                            width_chars=len(text),
                            question_no=text.strip("_") or None
                            if text != "\t"
                            else None,
                        )
                    )
                elif text:
                    output.append(item.model_copy(update={"text": text}))
        return output


def _label_number(value, fmt):
    if fmt in ("upperLetter", "lowerLetter") and value > 0:
        letters = ""
        while value:
            value, remainder = divmod(value - 1, 26)
            letters = chr(65 + remainder) + letters
        return letters if fmt == "upperLetter" else letters.lower()
    if fmt in ("upperRoman", "lowerRoman") and 0 < value < 4000:
        roman = ""
        for step, token in (
            (1000, "M"),
            (900, "CM"),
            (500, "D"),
            (400, "CD"),
            (100, "C"),
            (90, "XC"),
            (50, "L"),
            (40, "XL"),
            (10, "X"),
            (9, "IX"),
            (5, "V"),
            (4, "IV"),
            (1, "I"),
        ):
            n, value = divmod(value, step)
            roman += token * n
        return roman if fmt == "upperRoman" else roman.lower()
    if fmt == "decimalZero":
        return f"{value:02d}"
    if fmt in ("chineseCounting", "chineseCountingThousand") and 1 <= value < 100:
        digits = "零一二三四五六七八九"
        tens, units = divmod(value, 10)
        return (("" if tens == 1 else digits[tens]) + "十" if tens else "") + (
            digits[units] if units else ""
        )
    return str(value)


class NumberingResolver:
    def __init__(self, doc):
        self.counts = {}
        self.root = doc.part.numbering_part.element

    @staticmethod
    def _props(p):
        props = [p._p.find(qn("w:pPr"))]
        style = p.style
        visited = set()
        while style is not None and style.style_id not in visited:
            visited.add(style.style_id)
            props.append(style.element.find(qn("w:pPr")))
            style = style.base_style
        ident = level = None
        for pr in props:
            num = pr.find(qn("w:numPr")) if pr is not None else None
            if num is not None:
                ident = ident if ident is not None else val(num, "w:numId")
                level = level if level is not None else val(num, "w:ilvl")
        return ident, level or "0"

    def label(self, p):
        ident, level = self._props(p)
        if not ident or not ident.isdecimal() or ident == "0" or not level.isdecimal():
            return ""
        nums = self.root.xpath(f'./w:num[@w:numId="{ident}"]')
        if not nums:
            return ""
        num = nums[0]
        abstract = val(num, "w:abstractNumId")
        if not abstract or not abstract.isdecimal():
            return ""
        definitions = self.root.xpath(
            f'./w:abstractNum[@w:abstractNumId="{abstract}"]/w:lvl'
        )
        levels = {int(el.get(qn("w:ilvl"))): el for el in definitions}
        starts = {}
        for override in num.findall(qn("w:lvlOverride")):
            ix = int(override.get(qn("w:ilvl")))
            local = override.find(qn("w:lvl"))
            if local is not None:
                levels[ix] = local
            start = val(override, "w:startOverride")
            if start is not None:
                starts[ix] = int(start)
        ix = int(level)
        if ix not in levels:
            return ""
        for deeper in sorted(levels):
            restart = val(levels[deeper], "w:lvlRestart")
            if (
                deeper > ix
                and restart != "0"
                and (restart is None or ix < int(restart))
            ):
                self.counts.pop((ident, deeper), None)
        initial = lambda k: starts.get(k, int(val(levels[k], "w:start") or 1))
        key = (ident, ix)
        self.counts[key] = self.counts.get(key, initial(ix) - 1) + 1

        def replace(match):
            k = int(match[1]) - 1
            if k not in levels:
                return match[0]
            return _label_number(
                self.counts.get((ident, k), initial(k)), val(levels[k], "w:numFmt")
            )

        return re.sub(r"%(\d+)", replace, val(levels[ix], "w:lvlText") or "%1.")


class TableClassifier:
    def __init__(self, reader):
        self.reader = reader

    @staticmethod
    def _has_borders(table):
        paths = [table._tbl.xpath("./w:tblPr/w:tblBorders/*")]
        if table.style is not None:
            paths.append(table.style.element.xpath("./w:tblPr/w:tblBorders/*"))
        for elements in paths:
            if elements:
                return any(
                    el.get(qn("w:val")) not in {"nil", "none"} for el in elements
                )
        return any(
            el.get(qn("w:val")) not in {"nil", "none"}
            for el in table._tbl.xpath(".//w:tcBorders/*")
        )

    def read(self, table):
        rows = []
        origins = {}
        for row in table.rows:
            cells = []
            header = row._tr.find("./" + qn("w:trPr") + "/" + qn("w:tblHeader"))
            is_header = header is not None and header.get(qn("w:val")) not in {
                "0",
                "off",
                "false",
            }
            visited = set()
            for cell in row.cells:
                tc = cell._tc
                if tc in visited:
                    continue
                visited.add(tc)
                if tc in origins:
                    origins[tc].rowspan += 1
                    continue
                nodes = []
                for i, p in enumerate(cell.paragraphs):
                    if i:
                        nodes.append(TextRun(text="\n"))
                    nodes.extend(self.reader.read(p))
                value = TableCell(
                    inlines=nodes, colspan=tc.grid_span, is_header=is_header
                )
                origins[tc] = value
                cells.append(value)
            rows.append(cells)
        data = TableBlock(rows=rows)
        cells = [c for row in rows for c in row]
        bordered = self._has_borders(table)
        labels = [
            re.match(r"^\s*([A-G])[.．、)）]\s*", c.inlines[0].text)
            if c.inlines and isinstance(c.inlines[0], TextRun)
            else None
            for c in cells
        ]
        if (
            not bordered
            and len(cells) > 1
            and all(labels)
            and len({m[1] for m in labels}) == len(cells)
        ):
            options = []
            for cell, match in zip(cells, labels):
                first = cell.inlines[0].model_copy(
                    update={"text": cell.inlines[0].text[match.end() :]}
                )
                options.append(
                    OptionItem(
                        label=match[1],
                        inlines=([first] if first.text else []) + cell.inlines[1:],
                    )
                )
            return options
        if (
            bordered
            and rows
            and all(len(row) == 20 for row in rows)
            and all(not c.inlines for c in cells)
        ):
            return AnswerBoxBlock(kind="essay_grid", rows=len(rows))
        if (
            bordered
            and len(rows) == 1
            and len(cells) > 1
            and not any(labels)
            and not any(c.is_header for c in cells)
        ):
            return StimulusBlock(kind="word_bank", blocks=[data])
        return data
