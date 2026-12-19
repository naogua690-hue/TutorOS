from abc import ABC, abstractmethod
from pathlib import Path
import re

from ..ast_schema import ParseWarning
from .raw_layout import RawLayoutBlock, RawLayoutDocument


class PDFParserAdapter(ABC):
    @abstractmethod
    def is_available(self) -> bool: ...

    @abstractmethod
    def extract_layout(self, pdf_path: Path) -> RawLayoutDocument: ...


class PDFParserUnavailable(RuntimeError):
    pass


class CrossPageStitcher:
    @staticmethod
    def _continues(prev: RawLayoutBlock, current: RawLayoutBlock) -> bool:
        if prev.type != "text" or current.type != "text":
            return False
        new_column = (
            prev.bbox
            and current.bbox
            and current.bbox[0] >= prev.bbox[2]
            and current.bbox[1] <= prev.bbox[1]
        )
        if current.page_no != prev.page_no + 1 and not (
            current.page_no == prev.page_no and new_column
        ):
            return False
        left, right = prev.text.rstrip(), current.text.lstrip()
        if (
            not left
            or not right
            or re.search(r"""[.!?。！？：:；;]["'’”）)]*$""", left)
        ):
            return False
        if re.match(
            r"(?:[一二三四五六七八九十]+[、．.]|第.{1,5}[题章节部分]|[（(]\d+)", right
        ):
            return False
        return bool(re.match(r"[a-z\u3400-\u9fff]", right))

    def stitch(self, layout: RawLayoutDocument) -> RawLayoutDocument:
        result = []
        previous = None
        for block in layout.blocks:
            if block.type == "header_footer":
                continue
            if previous and self._continues(previous, block):
                left, right = result[-1].text.rstrip(), block.text.lstrip()
                space = " " if left[-1].isascii() and right[0].isascii() else ""
                if left.endswith("-") and right[0].isascii() and right[0].islower():
                    space = ""
                result[-1] = result[-1].model_copy(
                    update={"text": left + space + right}
                )
            else:
                result.append(block)
            previous = block
        return layout.model_copy(update={"blocks": result})


class PDFParserRouter:
    def __init__(self, adapters=None, assets=None):
        if adapters is None:
            from .docling_adapter import DoclingAdapter
            from .mineru_adapter import MinerUAdapter

            adapters = [MinerUAdapter(assets), DoclingAdapter(assets)]
        self.adapters = adapters

    def extract_layout(self, pdf_path) -> RawLayoutDocument:
        warnings = []
        for adapter in self.adapters:
            name = type(adapter).__name__
            try:
                if not adapter.is_available():
                    raise PDFParserUnavailable("未安装可选依赖")
                layout = adapter.extract_layout(Path(pdf_path))
            except (ImportError, PDFParserUnavailable) as exc:
                warnings.append(ParseWarning(message=f"{name} 不可用：{exc}"))
                continue
            except RuntimeError as exc:
                if (
                    "out of memory" not in str(exc).lower()
                    or "cuda" not in str(exc).lower()
                ):
                    raise
                warnings.append(ParseWarning(message=f"{name} CUDA 显存不足"))
                continue
            layout = layout.model_copy(
                update={"parse_warnings": warnings + layout.parse_warnings}
            )
            return CrossPageStitcher().stitch(layout)
        reasons = "；".join(item.message for item in warnings)
        raise PDFParserUnavailable(f"无可用 PDF 解析器。{reasons}")
