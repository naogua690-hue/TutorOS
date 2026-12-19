from typing import Literal

from pydantic import Field

from ..ast_schema import Model


class RenderConfig(Model):
    mode: Literal["student", "teacher"] = "student"
    paper_size: Literal["A4", "B4"] = "A4"
    gutter_mm: float = Field(default=0, ge=0, le=40)
    header: str = ""
    footer: str = ""
    option_columns: bool = True
