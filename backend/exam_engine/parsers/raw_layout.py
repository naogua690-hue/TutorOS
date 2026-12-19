"""Reading order and page geometry shared by PDF and Word intake."""

from typing import Literal

from pydantic import Field

from ..ast_schema import Model, ParserSource, ParseWarning


class RawLayoutBlock(Model):
    type: Literal["text", "math", "table", "image", "heading", "header_footer"]
    text: str = ""
    page_no: int = Field(default=1, ge=1)
    bbox: tuple[float, float, float, float] | None = None
    asset_id: str | None = None


class RawLayoutDocument(Model):
    source: ParserSource
    blocks: list[RawLayoutBlock] = Field(default_factory=list)
    parse_warnings: list[ParseWarning] = Field(default_factory=list)
