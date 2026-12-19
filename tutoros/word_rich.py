"""Shared Word rendering for question text and author-supplied inline math."""
import re

from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from tutoros.math_omml import equation


_MARKUP = re.compile(r"(?<!\\)\$\$([^\n$]+)\$\$|(?<![\\$])\$([^\n$]+?)(?<!\\)\$|<em-dot>([^<\n]+)</em-dot>")


def rich_text(paragraph, text, *, bold=False, blank_width=None):
    """Keep unsupported notation visible and render supported spans as native Office Math."""
    def plain(value, *, dotted=False):
        if not value:
            return
        value = value.replace(r"\$", "$")
        if blank_width is not None:
            value = re.sub(r"_{2,}", "_" * blank_width, value)
        run = paragraph.add_run(value)
        if bold:
            run.bold = True
        if dotted:
            marker = OxmlElement("w:em")
            marker.set(qn("w:val"), "underDot")
            run._r.get_or_add_rPr().append(marker)

    end = 0
    for match in _MARKUP.finditer(text):
        plain(text[end:match.start()])
        if match[3] is not None:
            plain(match[3], dotted=True)
        else:
            try:
                paragraph._p.append(equation(match[1] or match[2]))
            except ValueError:
                plain(match[0])
        end = match.end()
    plain(text[end:])
    return paragraph


def add_rich(doc, text, style=None, **options):
    return rich_text(doc.add_paragraph(style=style), text, **options)


def displayed_width(text):
    text = _MARKUP.sub(lambda m: m[3] or re.sub(r"\\[A-Za-z]+|[{}]", "", m[1] or m[2]), text)
    return sum(10.5 if ord(char) > 255 else (9.5 if char in "WM@#%" else
               7.6 if char.isupper() else 5.8 if char not in " il.,'" else 3) for char in text)
