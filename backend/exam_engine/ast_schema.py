from __future__ import annotations
from enum import StrEnum
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def vocabulary(name, values):
    return StrEnum(name, {value: value for value in values.split()})


SubjectType = vocabulary(
    "SubjectType",
    "english chinese math physics chemistry biology science social_studies history geography morality general",
)
QuestionType = vocabulary(
    "QuestionType",
    "single_choice multiple_choice true_false fill_blank matching short_answer essay",
)
ParserSource = vocabulary("ParserSource", "docx_native pdf_mineru pdf_docling pdf_text")
AnnotationKind = vocabulary("AnnotationKind", "ipa pinyin ruby footnote_ref")
StimulusKind = vocabulary("StimulusKind", "passage material poem word_bank chart_group")
AnswerBoxType = vocabulary("AnswerBoxType", "blank lined grid essay_grid")


class TextMarks(Model):
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    superscript: bool = False
    subscript: bool = False
    emphasis_dot: bool = False
    color_hex: str | None = None


class TextRun(Model):
    type: Literal["text"] = "text"
    text: str
    marks: TextMarks = Field(default_factory=TextMarks)


class BlankNode(Model):
    type: Literal["blank"] = "blank"
    blank_id: str
    question_no: str | None = None
    width_chars: int = Field(default=5, ge=1)
    clue: str = ""
    answer: str = ""


class MathNode(Model):
    type: Literal["math"] = "math"
    latex: str = ""
    display_mode: bool = False
    is_chemistry: bool = False
    raw_omml: str | None = None
    fallback_asset_id: str | None = None
    needs_formula_ocr: bool = False


class AnnotationNode(Model):
    type: Literal["annotation"] = "annotation"
    kind: AnnotationKind
    base_text: str = ""
    annotation: str
    raw_text: str = ""
    source_font: str = ""


class InlineImageNode(Model):
    type: Literal["inline_image"] = "inline_image"
    asset_id: str
    width_mm: float | None = Field(default=None, gt=0)
    height_mm: float | None = Field(default=None, gt=0)
    alt: str = ""


InlineNode = Annotated[
    TextRun | BlankNode | MathNode | AnnotationNode | InlineImageNode,
    Field(discriminator="type"),
]


class ParagraphBlock(Model):
    type: Literal["paragraph"] = "paragraph"
    inlines: list[InlineNode] = []


class ImageBlock(Model):
    type: Literal["image"] = "image"
    image: InlineImageNode
    float_position: Literal["inline", "right", "center"] = "inline"


class TableCell(Model):
    inlines: list[InlineNode] = []
    rowspan: int = Field(default=1, ge=1)
    colspan: int = Field(default=1, ge=1)
    is_header: bool = False


class TableBlock(Model):
    type: Literal["table"] = "table"
    rows: list[list[TableCell]]


class AnswerBoxBlock(Model):
    type: Literal["answer_box"] = "answer_box"
    kind: AnswerBoxType
    rows: int = Field(default=3, ge=1)
    columns: int = Field(default=20, ge=1)


class StimulusBlock(Model):
    type: Literal["stimulus"] = "stimulus"
    kind: StimulusKind
    before_question_index: int | None = Field(default=None, ge=0)
    title: str = ""
    blocks: list[ParagraphBlock | ImageBlock | TableBlock] = []


BlockNode = Annotated[
    ParagraphBlock | ImageBlock | TableBlock | StimulusBlock | AnswerBoxBlock,
    Field(discriminator="type"),
]


class OptionItem(Model):
    label: str
    inlines: list[InlineNode]


class AnswerAnalysis(Model):
    answer: str = ""
    explanation: str = ""
    scoring_rubric: list[str] = []
    knowledge_tags: list[str] = []
    difficulty: str = ""


class QuestionNode(Model):
    number: str
    type: QuestionType
    anchor_blank_id: str | None = None
    subtype: str = ""
    blocks: list[BlockNode] = []
    options: list[OptionItem] = []
    side_media: list[ImageBlock] = []
    answer_box: AnswerBoxBlock | None = None
    analysis: AnswerAnalysis = Field(default_factory=AnswerAnalysis)
    sub_questions: list[QuestionNode] = []
    extra: dict = {}


class SectionNode(Model):
    title: str
    stimuli: list[StimulusBlock] = []
    questions: list[QuestionNode] = []


class PaperMetadata(Model):
    title: str = ""
    instructions: list[str] = []
    subject: SubjectType = SubjectType.general
    source: ParserSource = ParserSource.docx_native


class ParseWarning(Model):
    message: str
    location: str = ""


class ExamDocumentAST(Model):
    schema_version: Literal["2.0.0"] = "2.0.0"
    metadata: PaperMetadata = Field(default_factory=PaperMetadata)
    sections: list[SectionNode] = []
    unparsed_blocks: list[BlockNode] = []
    parse_warnings: list[ParseWarning] = []
