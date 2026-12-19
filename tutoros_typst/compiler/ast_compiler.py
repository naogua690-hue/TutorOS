"""Compile a validated document without filesystem access or shared mutable state."""
from dataclasses import dataclass, field
from math import isfinite
import re

from ..ast import schema as s
from .escaper import TypstEscaper, compile_math


def string(value):
    return '"' + TypstEscaper.escape_string(value) + '"'


def content(value):
    return "none" if value is None else f"[#text({string(value)})]"


def array(items):
    return "(" + "".join(f"{item}, " for item in items) + ")"


def length(value, unit):
    if not isfinite(value):
        raise ValueError("排版尺寸必须为有限数值")
    return f"{value:g}{unit}"


@dataclass
class CompiledSource:
    typst_code: str
    sys_inputs: dict[str, str]
    referenced_assets: dict[str, str | None]
    warnings: list[str]
    # The renderer can replace only the affected equation on a Typst diagnostic.
    formula_fallbacks: dict[int, str] = field(default_factory=dict)


class ASTToTypstCompiler:
    @staticmethod
    def compile(ast: s.UniversalRenderAST, profile: s.RenderProfile) -> CompiledSource:
        return _Writer(profile).document(ast)


class _Writer:
    def __init__(self, profile):
        self.profile = profile
        self.printed = False
        self.measures = s.PrintMeasures()
        self.teacher = profile.mode == "teacher_solution"
        self.notebook = profile.mode == "error_notebook"
        self.assets = {}
        self.asset_keys = {}
        self.warnings = []
        self.formulas = []

    def asset(self, path):
        if path not in self.asset_keys:
            key = f"image-{len(self.assets)}"
            self.asset_keys[path] = key
            self.assets[key] = path
        return f'assets.at("{self.asset_keys[path]}")'

    def math(self, node, display=False):
        body = compile_math(node.expr, node.dialect, warnings=self.warnings)
        raw = f"raw({string(node.expr)})"
        # Only math is evaluated. Code escapes and markup delimiters stay literal.
        if body.startswith("#raw(") or re.search(r"[#$]|//|/\*", body):
            if not body.startswith("#raw("):
                self.warnings.append("公式含代码或分隔符，已保留原文。")
            return "#" + raw
        if getattr(node, "is_chemistry", False):
            body = f"upright({body})"
        key = f"formula-{len(self.formulas)}"
        formula = f'eval({string(body)}, mode: "math")'
        if display:
            formula = f"math.equation(block: true, {formula}.body)"
        elif self.printed and any(x in node.expr for x in (r"\frac", r"\begin{cases}")):
            formula = f"math.equation(math.display({formula}.body))"
        self.formulas.append((key, formula, raw))
        return "#" + key

    def inlines(self, nodes):
        parts = []
        for n in nodes:
            if isinstance(n, s.TextRun):
                if n.emphasis_dot:
                    value = "".join(
                        f"#text({string(ch)})" if ch.isspace() else
                        f"#box(baseline: 0.295em)[#grid(columns: 1, row-gutter: 0.12em, align: center, "
                        f"text({string(ch)}), circle(radius: 0.085em, fill: black))]"
                        for ch in n.text
                    )
                else:
                    value = f"#text({string(n.text)})"
                for enabled, style in ((n.is_ipa, "ipa"), (n.bold, "strong"), (n.italic, 'text.with(style: "italic")'),
                                       (n.underline and not n.emphasis_dot, "underline"), (n.strike, "strike"), (n.highlight, "highlight")):
                    if enabled:
                        value = f"#{style}[{value}]"
            elif isinstance(n, s.MathInline):
                value = self.math(n) + "#h(0pt)"
            elif isinstance(n, s.LineBreak):
                value = "#linebreak()"
            elif isinstance(n, s.InlineImage):
                path = self.asset(n.asset_path)
                args = f"{string(n.alt_text)}, {length(n.max_width_mm,'mm')}, {length(n.max_height_mm,'mm')}"
                value = f"#if {path} == none {{inline-media-placeholder({args})}} else {{inline-media({path}, {args})}}"
            elif isinstance(n, s.BlankSlot):
                if self.printed:
                    # An inline box stays on the baseline and never wraps inside a cloze number.
                    body = "___" + n.index + "___" if n.index else "_" * min(16, max(4, round(n.width_mm/3.6)))
                    parts.append("#box[" + f"#text({string(body)})" + "]")
                    continue
                label = f"#text({string(n.index)})" if n.index else ""
                kind = {"underline": "line", "box": "rectangle", "paren": "paren"}[n.style]
                answer = content(n.answer_hint) if self.teacher else "none"
                value = (f'{label}#fillin(type: "{kind}", width: {n.width_mm}mm, no-answer-type: "none", '
                         f'show-answer: {str(self.teacher).lower()}, {answer})')
            parts.append(value)
        return "".join(parts)

    def print_paragraph(self, n):
        role = n.print_role
        if role in ("Line", "Space", "Working"):
            body = "#line(length: 100%, stroke: 0.45pt + luma(120))" if role == "Line" else "解：" if role == "Working" else ""
            return (f"#block(width: 100%, height: {self.measures.answer_mm:g}mm, spacing: 0pt, breakable: false, "
                    f"sticky: {str(n.keep_next).lower()})[#align(bottom)[{body}]]")
        body = self.inlines(n.inlines)
        if role == "Header":
            # The native title and identity line share a single paragraph.
            if not n.inlines:
                return ""
            first, *rest = n.inlines
            size = f"{self.measures.title_pt:g}pt" if len(getattr(first, "text", "")) <= 13 or self.teacher else "13pt"
            body = (f'#block(width: 100%, inset: (bottom: 6pt), stroke: (bottom: .65pt))['
                    f'#align(center)[#text(font: sans, size: {size}, weight: "bold")['
                    + self.inlines([first]) + "]#text(size: .88em)[" + self.inlines(rest) + "]]]")
        elif role == "Section":
            body = (f'#text(font: sans, size: {self.measures.section_pt:g}pt, weight: "bold")[' + self.inlines(n.inlines[:1])
                    + ']#text(size: .92em)[' + self.inlines(n.inlines[1:]) + ']')
        elif role in ("Article", "Poem"):
            body = "#align(center)[" + (f'#text(font: sans, size: {self.measures.article_pt:g}pt, weight: "bold")[' + body + "]" if role == "Article" else body) + "]"
        elif role in ("Prose", "Passage"):
            body = "#h(2em)" + body
        if role in ("Analysis", "Criterion", "Direction"):
            body = "#text(size: .94em)[" + body + "]"
        inset = "1.5em" if role in ("Option", "Material", "Analysis", "Criterion", "Part") else "0pt"
        gap = ("5pt" if role == "Option" else "13pt" if role == "Section" else
               "10pt" if role in ("Answer", "Stem", "Article") else "6pt")
        sticky = n.keep_next or role in ("Header", "Article", "Section", "Direction")
        split = (role in ("Passage", "Prose", "Analysis", "Answer", "Material")
                 or role in ("Stem", "Part", "Criterion") and len(body) > 360)
        return (f"#block(width: 100%, inset: (left: {inset}), above: {gap}, below: 1pt, "
                f"breakable: {str(split).lower()}, sticky: {str(sticky).lower()})[{body}]")

    def block(self, n):
        if isinstance(n, s.ParagraphBlock):
            if n.print_role:
                return self.print_paragraph(n)
            indent = length(n.first_line_indent_em, "em")
            align = "left" if n.align == "justify" else n.align
            return (f"#align({align})[#set par(justify: {str(n.align == 'justify').lower()}, "
                    f"first-line-indent: (amount: {indent}, all: true))\n{self.inlines(n.inlines)}]")
        if isinstance(n, s.MathDisplayBlock):
            label = content(n.equation_number)
            return f"#block(width: 100%)[{self.math(n, True)}" + (f"#align(right, {label})" if n.equation_number else "") + "]"
        if isinstance(n, s.MediaBlock):
            return (f"#media-figure({self.asset(n.asset_path)}, {string(n.alt_text)}, {content(n.caption)}, "
                    f"{100*n.width_ratio:g}%, {n.max_height_mm}mm, {n.align})")
        if isinstance(n, s.WordBankBlock):
            words = array("[" + self.inlines(w) + "]" for w in n.words)
            title = f"#section-title({content(n.title)})\n" if n.title else ""
            return title + f"#grid(columns: (1fr,) * {n.columns}, gutter: 4pt, ..{words})"
        if isinstance(n, s.TableBlock):
            return self.table(n)
        if isinstance(n, s.StimulusBox):
            body = self.blocks(n.children)
            return (f"#stimulus-box(label: {content(n.label)}, title: {content(n.title)}, source: {content(n.source)}, "
                    f'style: "{n.style}", show-line-numbers: {str(n.show_line_numbers).lower()})[{body}]')
        if isinstance(n, s.QuestionBlock):
            return self.question(n)
        raise TypeError(type(n))

    def blocks(self, nodes):
        parts = []
        skip = 0
        for index,node in enumerate(nodes):
            if index < skip:
                continue
            if isinstance(node, s.ParagraphBlock) and node.page_break_before:
                parts.append("#pagebreak(weak: true)")
            if isinstance(node, s.ParagraphBlock) and node.print_role == "Stem" and node.keep_next:
                stop = index
                while (stop + 1 < len(nodes) and isinstance(nodes[stop], s.ParagraphBlock)
                       and nodes[stop].keep_next and isinstance(nodes[stop+1], s.ParagraphBlock)
                       and nodes[stop+1].print_role in ("Stem", "Option")):
                    stop += 1
                end = stop
                while (end + 1 < len(nodes) and nodes[end].keep_next
                       and isinstance(nodes[end+1], s.ParagraphBlock)
                       and nodes[end+1].print_role in ("Part", "Working", "Line", "Space")):
                    end += 1
                if end > stop and end-index <= 14 and nodes[end].print_role in ("Line", "Space"):
                    value = "\n".join(self.block(p) for p in nodes[index:end+1])
                    parts.append("#block(width: 100%, breakable: false)[" + value + "]")
                    skip = end + 1
                    continue
                if stop+1 < len(nodes) and isinstance(nodes[stop+1], s.TableBlock) and nodes[stop+1].choice_grid:
                    value = "\n".join(self.block(p) for p in nodes[index:stop+2])
                    parts.append("#block(width: 100%, breakable: false, above: 10pt, below: 2pt)[" + value + "]")
                    skip = stop + 2
                    continue
                if nodes[stop].print_role == "Option":
                    value = "\n".join(self.block(p) for p in nodes[index:stop+1])
                    parts.append("#block(width: 100%, breakable: false, above: 6pt, below: 2pt)[" + value + "]")
                    skip = stop + 1
                    continue
            if isinstance(node, s.ParagraphBlock) and node.print_role in ("Working", "Line", "Space"):
                stop = index
                while (stop + 1 < len(nodes) and nodes[stop].keep_next
                       and isinstance(nodes[stop+1], s.ParagraphBlock)
                       and nodes[stop+1].print_role in ("Line", "Space")):
                    stop += 1
                area = "\n".join(self.block(p) for p in nodes[index:stop+1])
                parts.append("#block(width: 100%, spacing: 0pt, breakable: false)[" + area + "]")
                skip = stop + 1
                continue
            value = self.block(node)
            if isinstance(node,s.StimulusBox) and index+1<len(nodes) and isinstance(nodes[index+1],s.QuestionBlock):
                value = "#block(sticky: true)[" + value + "]"
            parts.append(value)
        return "\n\n".join(parts)

    def table(self, n):
        if n.essay_rows:
            return (f'#answer-area("grid", {n.essay_rows}, columns: {n.essay_columns}, '
                    f'height-mm: {n.essay_rows * n.essay_cell_mm:g}mm)')
        if n.choice_grid:
            cells = ", ".join("[" + self.inlines(c.inlines) + "]" for row in n.rows for c in row)
            return ("#block(width: 100%, breakable: false, above: 6pt, inset: (left: 1em))["
                    f"#grid(columns: (1fr,) * {len(n.rows[0])}, align: left + horizon, row-gutter: 6pt, " + cells + ")]")
        if n.cloze_grid:
            rows = []
            for row in n.rows:
                cells = ", ".join("[" + self.inlines(c.inlines) + "]" for c in row)
                rows.append("#block(width: 100%, breakable: false, spacing: 5pt)["
                            "#grid(columns: (1fr,) * 4, " + cells + ")]")
            cloze_rows = "\n".join(rows)
            if len(rows) <= 16:
                return "#block(width: 100%, breakable: false, above: 9pt)[" + cloze_rows + "]"
            return cloze_rows

        def cells(rows):
            return array(f"table.cell(colspan: {c.colspan}, rowspan: {c.rowspan}, align: {c.align}, "
                         f"fill: {'luma(236)' if c.is_header or rows is n.headers else 'none'})[{self.inlines(c.inlines)}]"
                         for row in rows for c in row)

        if n.column_weights:
            cols = array(length(w, "fr") for w in n.column_weights)
        else:
            # Find occupied columns including cells spanning from preceding rows.
            occupied = {}
            width = 1
            for index, row in enumerate([*n.headers, *n.rows]):
                col = 0
                for cell in row:
                    while any(occupied.get(c, 0) > index for c in range(col, col + cell.colspan)):
                        col += 1
                    for c in range(col, col + cell.colspan):
                        occupied[c] = index + cell.rowspan
                    col += cell.colspan
                width = max(width, col)
            cols = f"(1fr,) * {width}"
        return (f"#universal-table({cols}, {cells(n.headers)}, {cells(n.rows)}, "
                f"repeat-header: {str(n.repeat_header).lower()}, caption: {content(n.caption)})")

    def question(self, n):
        lines = []
        err = n.error_book_meta if self.notebook else None
        if err:
            lines.extend(f"#badge({content(t)}, error: true)" for t in err.error_tags)
            if err.student_wrong_answer:
                lines.append("原答 " + f"#text({string(err.student_wrong_answer)})")
        score = "" if n.score is None else f"（{n.score:g}分）"
        lines.append(f"#block(sticky: true)[#strong({content(n.number + '. ' + score)}){self.inlines(n.stem)}]")
        lines.extend(self.block(block) for block in n.extra_blocks)
        if n.option_grid:
            grid = n.option_grid
            labels = array(content(o.label + ".") for o in grid.options)
            opts = [f"label: n => {labels}.at(n - 1)"]
            if grid.layout != "auto":
                opts.append("columns: " + {"1x4": "4", "2x2": "2", "4x1": "1"}[grid.layout])
            if self.teacher:
                opts.append("answer: " + array(i for i,o in enumerate(grid.options, 1) if o.is_correct))
            opts.extend("[" + self.inlines(o.content) + "]" for o in grid.options)
            lines.append("#choices(" + ", ".join(opts) + ")")
            if not n.extra_blocks:
                lines = ["#block(breakable: false)[" + "\n\n".join(lines) + "]"]
            if self.notebook:
                lines = ["#notebook-choice[" + "\n\n".join(lines) + "]"]
        lines.extend(self.question(q) for q in n.sub_questions)
        area = n.answer_area
        height = "none" if area.height_mm is None else length(area.height_mm, "mm")
        if area.kind != "none":
            lines.append(f'#answer-area("{area.kind}", {area.lines}, height-mm: {height}, prompt-label: {content(area.prompt_label)})')
        meta = n.teacher_meta
        if (self.teacher or self.notebook) and meta:
            info = [f"#badge({content(t)})" for t in meta.knowledge_tags]
            if meta.difficulty:
                info.append(f"#badge({content({'easy':'基础','medium':'中等','hard':'较难'}[meta.difficulty])})")
            info = [" ".join(info)] if info else []
            if meta.answer:
                info.append("答案　" + self.inlines(meta.answer))
            if meta.explanation:
                info.append("解析　" + self.inlines(meta.explanation))
            info.extend(f"#rubric({content(t)})" for t in meta.scoring_rubric)
            if info:
                lines.append("#solution-panel[" + "\n\n".join(info) + "]")
        if err:
            lines.append(f"#text(size: 0.88em, {content(err.review_note_prompt)})")
            if err.variant_question:
                lines.append("#variant[" + self.question(err.variant_question) + "]")
        return "\n\n".join([*lines, "#v(5pt)"])

    def document(self, ast):
        h, p = ast.header, self.profile
        self.printed = h.integrated_header
        self.measures = h.print_measures or s.PrintMeasures()
        imports = ["base/typography", "components/stimulus", "components/table", "components/media",
                   "components/answer_area", "components/badges", "profiles/exam_wrapper", "profiles/error_notebook"]
        source = [f'#import "templates/{name}.typ": *' for name in imports]
        source.append('#let assets = json("/assets.json")')
        w, height = {"a4": (210,297), "a3": (297,420), "b4": (250,353)}[p.paper]
        if p.flipped:
            w, height = height, w
        binding = h.show_binding_line if p.show_binding_line is None else p.show_binding_line
        args = f"{string(h.title)}, ({w}mm, {height}mm), {str(binding).lower()}, {p.font_size_pt}pt"
        if self.printed and not self.notebook and not binding:
            args += f", margins: (x: {self.measures.x_mm:g}mm, y: {self.measures.y_mm:g}mm)"
        layout = f"notebook.with({args}, {p.margin_note_width_mm}mm)" if self.notebook else f"exam-wrapper.with({args})"
        body = [f"#show: {layout}", f"#align(center, text(size: 1.6em, weight: \"bold\", {content(h.title)}))"]
        if self.printed:
            body = [f"#show: {layout}", "#set text(top-edge: \"ascender\", bottom-edge: \"descender\")\n#set par(leading: .65em, spacing: 5pt)"]
        details = [h.subtitle, h.subject, h.grade]
        if h.duration_minutes is not None:
            details.append(f"{h.duration_minutes}分钟")
        if h.total_score is not None:
            details.append(f"满分{h.total_score:g}分")
        if not self.printed and any(details):
            body.append("#align(center, " + content("　".join(filter(None, details))) + ")")
        if h.show_student_info_bar and p.mode == "student_exam" and not binding:
            body.append("姓名　#underline[　　　　]　班级　#underline[　　　　]")
        for sec in ast.sections:
            title = "　".join(filter(None,(sec.number,sec.title))) + (f"（{sec.total_score:g}分）" if sec.total_score is not None else "")
            items = [f"#section-title({content(title)})"] if title else []
            if sec.instructions:
                items.append(f"#block(sticky: true, {content(sec.instructions)})")
            items.append(self.blocks(sec.children))
            section = "\n\n".join(items)
            columns = sec.columns or p.columns
            body.append(f"#columns({columns})[{section}]" if columns > 1 else section)
        if ast.footer_note:
            body.append(f"#align(center, {content(ast.footer_note)})")
        fallbacks = {}
        for key, expr, raw in self.formulas:
            source.append(f"#let {key} = {expr}")
            fallbacks[len(source)] = f"#let {key} = {raw}"
        return CompiledSource("\n".join(source) + "\n" + "\n\n".join(body),
                              {"exam-mode": "teacher" if self.teacher else "student"},
                              self.assets, self.warnings, fallbacks)
