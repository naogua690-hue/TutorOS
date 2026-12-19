from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TextRun(Model):
    type: Literal["text"] = "text"
    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    emphasis_dot: bool = False
    strike: bool = False
    highlight: bool = False
    is_ipa: bool = False


Dialect = Literal["typst", "latex"]


class MathInline(Model):
    is_chemistry: bool = False
    type: Literal["math_inline"] = "math_inline"
    expr: str
    dialect: Dialect = "latex"


class BlankSlot(Model):
    type: Literal["blank"] = "blank"
    index: str | None = None
    width_mm: float = Field(default=18.0, ge=6, le=120)
    style: Literal["underline", "box", "paren"] = "underline"
    answer_hint: str | None = None


class LineBreak(Model):
    type: Literal["line_break"] = "line_break"


class InlineImage(Model):
    type: Literal["inline_image"] = "inline_image"
    asset_path: str | None = None
    alt_text: str = "行内图示"
    max_width_mm: float = Field(default=42.0, gt=5, le=120)
    max_height_mm: float = Field(default=28.0, gt=5, le=100)


InlineNode = Annotated[TextRun | MathInline | BlankSlot | LineBreak | InlineImage, Field(discriminator="type")]


class OptionItem(Model):
    label: str
    content: list[InlineNode]
    is_correct: bool = False


class OptionGrid(Model):
    options: list[OptionItem] = Field(min_length=2)
    layout: Literal["auto", "1x4", "2x2", "4x1"] = "auto"


class AnswerArea(Model):
    kind: Literal["none", "lines", "box", "grid"] = "none"
    lines: int = Field(default=3, ge=1, le=30)
    height_mm: float | None = Field(default=None, ge=10, le=200)
    prompt_label: str | None = None


class TeacherMeta(Model):
    answer: list[InlineNode] = Field(default_factory=list)
    knowledge_tags: list[str] = Field(default_factory=list)
    difficulty: Literal["easy", "medium", "hard"] | None = None
    explanation: list[InlineNode] = Field(default_factory=list)
    scoring_rubric: list[str] = Field(default_factory=list)


class ErrorBookMeta(Model):
    error_tags: list[str] = Field(default_factory=list)
    student_wrong_answer: str | None = None
    review_note_prompt: str = "错因复盘与思路笔记"
    variant_question: QuestionBlock | None = None


class ParagraphBlock(Model):
    type: Literal["paragraph"] = "paragraph"
    inlines: list[InlineNode]
    align: Literal["left", "center", "right", "justify"] = "left"
    first_line_indent_em: float = 0.0
    print_role: str = ""
    keep_next: bool = False
    page_break_before: bool = False


class MathDisplayBlock(Model):
    type: Literal["math_display"] = "math_display"
    expr: str
    dialect: Dialect = "latex"
    equation_number: str | None = None


class TableCell(Model):
    inlines: list[InlineNode]
    colspan: int = Field(default=1, ge=1)
    rowspan: int = Field(default=1, ge=1)
    align: Literal["left", "center", "right"] = "left"
    is_header: bool = False


class TableBlock(Model):
    type: Literal["table"] = "table"
    caption: str | None = None
    column_weights: list[float] | None = None
    headers: list[list[TableCell]] = Field(default_factory=list)
    rows: list[list[TableCell]] = Field(default_factory=list)
    repeat_header: bool = True
    essay_rows: int = Field(default=0, ge=0, le=60)
    essay_columns: int = Field(default=20, ge=1, le=40)
    essay_cell_mm: float = Field(default=7, ge=1, le=15)
    cloze_grid: bool = False
    choice_grid: bool = False


class MediaBlock(Model):
    type: Literal["media"] = "media"
    asset_path: str | None = None
    caption: str | None = None
    alt_text: str = "图表/地图占位区"
    width_ratio: float = Field(default=0.45, gt=0.1, le=1)
    max_height_mm: float = Field(default=32.0, ge=15, le=220)
    align: Literal["left", "center", "right"] = "center"


class WordBankBlock(Model):
    type: Literal["word_bank"] = "word_bank"
    title: str | None = None
    words: list[list[InlineNode]] = Field(min_length=1)
    columns: int = Field(default=5, ge=2, le=8)


StimulusChildBlock = Annotated[
    ParagraphBlock | MathDisplayBlock | TableBlock | MediaBlock | WordBankBlock,
    Field(discriminator="type"),
]
QuestionExtraBlock = Annotated[
    ParagraphBlock | MathDisplayBlock | TableBlock | MediaBlock, Field(discriminator="type")
]


class StimulusBox(Model):
    type: Literal["stimulus"] = "stimulus"
    label: str | None = None
    title: str | None = None
    source: str | None = None
    style: Literal["boxed", "archival", "passage", "quote"] = "boxed"
    show_line_numbers: bool = False
    children: list[StimulusChildBlock] = Field(min_length=1)


class QuestionBlock(Model):
    type: Literal["question"] = "question"
    number: str
    score: float | None = Field(default=None, ge=0)
    stem: list[InlineNode] = Field(default_factory=list)
    extra_blocks: list[QuestionExtraBlock] = Field(default_factory=list)
    option_grid: OptionGrid | None = None
    answer_area: AnswerArea = Field(default_factory=AnswerArea)
    sub_questions: list[QuestionBlock] = Field(default_factory=list)
    teacher_meta: TeacherMeta | None = None
    error_book_meta: ErrorBookMeta | None = None


ErrorBookMeta.model_rebuild()
QuestionBlock.model_rebuild()

SectionChildBlock = Annotated[
    StimulusChildBlock | StimulusBox | QuestionBlock, Field(discriminator="type")
]


class SectionBlock(Model):
    type: Literal["section"] = "section"
    number: str
    title: str
    instructions: str | None = None
    total_score: float | None = None
    columns: Literal[1, 2] | None = None
    children: list[SectionChildBlock] = Field(default_factory=list)


class PrintMeasures(Model):
    # Absolute native measurements only. No program text travels through the AST.
    x_mm: float = Field(default=18, ge=8, le=40)
    y_mm: float = Field(default=20, ge=8, le=40)
    answer_mm: float = Field(default=9, ge=5, le=16)
    title_pt: float = Field(default=16, ge=10, le=26)
    section_pt: float = Field(default=14, ge=10, le=22)
    article_pt: float = Field(default=13, ge=10, le=20)


class DocumentHeader(Model):
    title: str
    subtitle: str | None = None
    subject: str
    grade: str | None = None
    duration_minutes: int | None = None
    total_score: float | None = None
    show_student_info_bar: bool = True
    integrated_header: bool = False
    print_measures: PrintMeasures | None = None
    show_binding_line: bool = False


class UniversalRenderAST(Model):
    schema_version: Literal["1.0"] = "1.0"
    document_id: str
    header: DocumentHeader
    sections: list[SectionBlock] = Field(min_length=1)
    footer_note: str | None = None

    @model_validator(mode="after")
    def require_content(self) -> Self:
        if not any(section.children for section in self.sections):
            raise ValueError("文档至少需要一个含有内容的大题")
        return self


class RenderProfile(Model):
    mode: Literal["student_exam", "teacher_solution", "error_notebook"] = "student_exam"
    paper: Literal["a4", "b4", "a3"] = "a4"
    columns: Literal[1, 2] = 1
    flipped: bool = Field(default_factory=lambda data: data.get('paper') in ('b4', 'a3') and data.get('columns') == 2)
    font_size_pt: float = Field(default=10.5, ge=8, le=16)
    show_binding_line: bool | None = None
    show_answers_in_blanks: bool = False
    margin_note_width_mm: float = Field(default=48.0, ge=30, le=75)
