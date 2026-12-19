from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import Path

from ..assets import AssetStore
from ..ast_schema import ParseWarning
from .pdf_adapter import PDFParserAdapter
from .raw_layout import RawLayoutBlock, RawLayoutDocument


def convert_docling_dict_to_layout(document: dict) -> RawLayoutDocument:
    layout = RawLayoutDocument(source="pdf_docling")
    seen = set()

    def visit(item):
        label = item.get("label")
        kind = {
            "section_header": "heading",
            "title": "heading",
            "formula": "math",
            "table": "table",
            "picture": "image",
            "page_header": "header_footer",
            "page_footer": "header_footer",
        }.get(label, "text")
        text = item.get("text", item.get("orig", ""))
        if kind == "table":
            text = json.dumps(item.get("data", {}), ensure_ascii=False)
        if kind in {"table", "image"} or text:
            prov = next(iter(item.get("prov", [])), {})
            page = prov.get("page_no", 1)
            bbox = prov.get("bbox") or {}
            rect = None
            if bbox:
                top, bottom = bbox["t"], bbox["b"]
                if bbox.get("coord_origin") == "BOTTOMLEFT":
                    pages = document.get("pages", {})
                    height = (
                        pages.get(str(page), pages.get(page, {}))
                        .get("size", {})
                        .get("height", 0)
                    )
                    top, bottom = height - top, height - bottom
                rect = (bbox["l"], top, bbox["r"], bottom)
            layout.blocks.append(
                RawLayoutBlock(
                    type=kind,
                    text=text,
                    page_no=page,
                    bbox=rect,
                    asset_id=item.get("asset_id"),
                )
            )
        for child in item.get("children", []):
            ref = child.get("$ref", "")
            if ref in seen:
                continue
            seen.add(ref)
            try:
                _, collection, index = ref.split("/")
                target = document[collection][int(index)]
            except (KeyError, IndexError, ValueError):
                layout.parse_warnings.append(
                    ParseWarning(message="Docling 子块引用无效", location=ref)
                )
            else:
                visit(target)

    if "body" in document:
        visit(document["body"])
    else:
        for collection in ("texts", "tables", "pictures"):
            for item in document.get(collection, []):
                visit(item)
    return layout


class DoclingAdapter(PDFParserAdapter):
    def __init__(self, assets=None):
        self.assets = assets if assets is not None else AssetStore()

    def is_available(self):
        return find_spec("docling") is not None

    def extract_layout(self, pdf_path):
        from docling.datamodel.accelerator_options import (
            AcceleratorDevice,
            AcceleratorOptions,
        )
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            RapidOcrOptions,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption

        options = PdfPipelineOptions(
            generate_picture_images=True, ocr_options=RapidOcrOptions()
        )
        options.accelerator_options = AcceleratorOptions(device=AcceleratorDevice.CPU)
        converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
        )
        doc = converter.convert(Path(pdf_path)).document
        data = doc.export_to_dict()
        warnings = []
        for item, picture in zip(data.get("pictures", []), doc.pictures, strict=True):
            image = picture.get_image(doc)
            if image is None:
                warnings.append(
                    ParseWarning(
                        message="Docling 图片缺少像素数据", location=picture.self_ref
                    )
                )
            else:
                with BytesIO() as stream:
                    image.save(stream, format="PNG")
                    item["asset_id"] = self.assets.put(stream.getvalue())
        layout = convert_docling_dict_to_layout(data)
        layout.parse_warnings.extend(warnings)
        return layout
