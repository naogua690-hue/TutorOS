from copy import deepcopy
from io import BytesIO
from struct import unpack_from

from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.part import Part
from docx.oxml.shape import CT_Inline

from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, RGBColor
from lxml import etree


NS = "urn:tutoros:exam-engine:2"
RED = RGBColor.from_string("C00000")


def mark(element, role, **attributes):
    element.set(f"{{{NS}}}role", role)
    for name, value in attributes.items():
        if value is not None:
            element.set(f"{{{NS}}}{name}", str(value))
    return element


def attr(element, name, default=None):
    return element.get(f"{{{NS}}}{name}", default)


def child(parent, tag, **attributes):
    element = OxmlElement(tag)
    for name, value in attributes.items():
        element.set(qn(name) if ":" in name else name, value)
    parent.append(element)
    return element


def style_row(row, header=False):
    props = row._tr.get_or_add_trPr()
    child(props, "w:cantSplit")
    if header:
        child(props, "w:tblHeader")


def apply_marks(run, marks):
    for name in ("bold", "italic", "underline", "strike"):
        if getattr(marks, name):
            setattr(run.font, name, True)
    if marks.superscript:
        run.font.superscript = True
    if marks.subscript:
        run.font.subscript = True
    if marks.color_hex:
        run.font.color.rgb = RGBColor.from_string(marks.color_hex.lstrip("#"))
    if marks.emphasis_dot:
        child(run._r.get_or_add_rPr(), "w:em", **{"w:val": "dot"})


def native_math(xml):
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    element = etree.fromstring(xml.encode(), parser=parser)
    if element.tag not in {qn("m:oMath"), qn("m:oMathPara")}:
        raise ValueError("公式须为 Word 原生 OMML 节点")
    return element


def insert_picture(run, image, assets, floating=False):
    data = assets.read(image.asset_id)
    vector = None
    w, h = 25.0, 12.0
    if len(data) >= 88 and data[:4] == b"\x01\0\0\0" and data[40:44] == b" EMF":
        vector = "emf"
        left, top, right, bottom = unpack_from("<4i", data, 24)
        if right > left and bottom > top:
            w, h = (right - left) / 100, (bottom - top) / 100
    elif data.startswith(
        (b"\xd7\xcd\xc6\x9a", b"\x01\x00\x09\x00", b"\x02\x00\x09\x00")
    ):
        vector = "wmf"
    if vector:
        # python-docx cannot measure a Windows metafile. Embed its unchanged bytes
        # in the same DrawingML picture used for a PNG, preserving OLE previews.
        package = run.part.package
        partname = package.next_partname(f"/word/media/image%d.{vector}")
        part = Part(partname, "image/x-" + vector, data, package)
        rid = run.part.relate_to(part, RT.IMAGE)
        width = image.width_mm or (image.height_mm * w / h if image.height_mm else w)
        height = image.height_mm or width * h / w
        inline = CT_Inline.new_pic_inline(
            run.part.next_id, rid, partname.filename, Mm(width), Mm(height)
        )
        run._r.add_drawing(inline)
    else:
        shape = run.add_picture(
            BytesIO(data),
            width=Mm(image.width_mm) if image.width_mm else None,
            height=Mm(image.height_mm) if image.height_mm else None,
        )
        inline = shape._inline
    inline.docPr.set("descr", image.alt)
    if not floating:
        return
    anchor = OxmlElement("wp:anchor")
    for key, value in {
        "distT": "0",
        "distB": "0",
        "distL": "90000",
        "distR": "0",
        "simplePos": "0",
        "relativeHeight": "0",
        "behindDoc": "0",
        "locked": "0",
        "layoutInCell": "1",
        "allowOverlap": "0",
    }.items():
        anchor.set(key, value)
    child(anchor, "wp:simplePos", x="0", y="0")
    child(
        child(anchor, "wp:positionH", relativeFrom="column"), "wp:align"
    ).text = "right"
    child(
        child(anchor, "wp:positionV", relativeFrom="paragraph"), "wp:posOffset"
    ).text = "0"
    for el in inline:
        if el.tag == qn("wp:docPr"):
            child(anchor, "wp:wrapSquare", wrapText="left")
        anchor.append(deepcopy(el))
    inline.getparent().replace(inline, anchor)
