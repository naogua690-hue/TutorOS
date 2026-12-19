from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ..assets import AssetStore
from ..ast_schema import ParseWarning
from .pdf_adapter import PDFParserAdapter
from .raw_layout import RawLayoutBlock, RawLayoutDocument


def convert_content_list_to_layout(items: list[dict]) -> RawLayoutDocument:
    layout = RawLayoutDocument(source="pdf_mineru")
    for item in items:
        label = item.get("type", "")
        kind = {
            "equation": "math",
            "title": "heading",
            "header": "header_footer",
            "footer": "header_footer",
            "page_number": "header_footer",
        }.get(label, label)
        if kind == "text" and item.get("text_level", 0):
            kind = "heading"
        text = item.get("text", "")
        if kind == "math":
            text = item.get("latex") or text
        elif kind == "table":
            text = "\n".join(
                filter(
                    None,
                    [
                        *item.get("table_caption", []),
                        item.get("table_body", ""),
                        *item.get("table_footnote", []),
                    ],
                )
            )
        elif kind == "image":
            text = "\n".join(
                [*item.get("img_caption", []), *item.get("img_footnote", [])]
            )
        elif kind not in {"text", "heading", "header_footer"}:
            kind = "text"
            text = text or json.dumps(item, ensure_ascii=False)
            layout.parse_warnings.append(
                ParseWarning(message=f"保留未识别的 MinerU 块 {label}")
            )
        layout.blocks.append(
            RawLayoutBlock(
                type=kind,
                text=text,
                bbox=item.get("bbox"),
                page_no=item.get("page_idx", 0) + 1,
                asset_id=item.get("asset_id"),
            )
        )
    return layout


class MinerUAdapter(PDFParserAdapter):
    def __init__(self, assets=None):
        self.assets = assets if assets is not None else AssetStore()

    def is_available(self):
        return find_spec("mineru") is not None

    def extract_layout(self, pdf_path):
        from mineru.cli.common import do_parse

        with TemporaryDirectory() as folder:
            do_parse(
                folder,
                ["exam"],
                [Path(pdf_path).read_bytes()],
                ["ch"],
                backend="pipeline",
                parse_method="auto",
                f_dump_content_list=True,
                f_draw_layout_bbox=False,
                f_draw_span_bbox=False,
                f_dump_orig_pdf=False,
            )
            (manifest,) = Path(folder).rglob("exam_content_list.json")
            items = json.loads(manifest.read_text(encoding="utf-8"))
            warnings = []
            for item in items:
                if item.get("img_path"):
                    image = (manifest.parent / item["img_path"]).resolve()
                    if (
                        image.is_relative_to(manifest.parent.resolve())
                        and image.is_file()
                    ):
                        item["asset_id"] = self.assets.put(image.read_bytes())
                    else:
                        warnings.append(
                            ParseWarning(
                                message="MinerU 图像未生成",
                                location=f"第 {item.get('page_idx', 0) + 1} 页",
                            )
                        )
            layout = convert_content_list_to_layout(items)
            layout.parse_warnings.extend(warnings)
            return layout
