"""Public contracts for the local paper engine."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

Ratio = Annotated[float, Field(ge=0, le=1)]
Amount = Annotated[float, Field(ge=0, le=10000)]
Key = Annotated[str, Field(min_length=1)]


class PaperUnit(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    book: str | None = Field(default=None, max_length=160)
    module: str | None = Field(default=None, max_length=160)
    version: str | None = Field(default=None, max_length=240)


class PaperInput(BaseModel):
    subject_id: str
    brief: str = Field(min_length=1, max_length=6000)
    students: list[PositiveInt] = Field(default_factory=list)
    math_format: Literal["short", "full"] | None = None
    math_sources: list[Literal["bank", "locked", "original"]] | None = None
    template: str | None = Field(default=None, max_length=50)
    unit: PaperUnit | None = None
    session_id: PositiveInt | None = None
    paper_mode: Literal["full", "custom"] | None = None
    enable_blind_review: bool = False
    sections: list[dict] | None = None
    source_mode: Literal["prefer", "only", "new"] = "prefer"
    model: str | None = None
    bank_constraints: dict | None = None
    bank_edits: dict | None = None


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class DedupCandidateInput(Contract):
    stem: str = ""
    question_id: PositiveInt | None = None
    passage: str = ""
    options: list[str] = Field(default_factory=list)
    threshold: Ratio = 0.85
    subject_id: Key = "english"


class SimilarMatch(Contract):
    question_id: PositiveInt
    score: Ratio
    stem: str = ""


class DedupCheckResponse(Contract):
    status: Literal["PASS", "REJECT_EXACT", "WARN_PARAPHRASE"]
    canonical_text: str
    exact_sha256: str
    token_count: int
    matches: list[SimilarMatch]
    reason: str


class PaperBlueprint(Contract):
    quotas: dict[Key, Annotated[int, Field(ge=0, le=10000)]] = Field(min_length=1)
    subject_id: Key = "english"
    include_ai_ready: bool | None = None
    strict_filters: bool = False
    point_ids: list[Key] = Field(default_factory=list, max_length=500)
    grade: Literal["七年级","八年级","九年级","毕业总复习","未知年级"] | None = None
    edition: Literal["浙教版","人教版","外研版"] | None = None
    student_id: PositiveInt | None = None
    exclude_days: Annotated[int, Field(ge=0, le=36500)] = 90
    exclude_question_ids: list[PositiveInt] = Field(default_factory=list)
    keep_question_ids: list[PositiveInt] = Field(default_factory=list,max_length=500)
    kp_targets: dict[Key, Amount] = Field(default_factory=dict)
    target_difficulty: Ratio = 0.5
    difficulty_tolerance: Ratio = 0.1
    target_duration_min: Amount = 45.0
    max_time_in_seconds: Annotated[float, Field(gt=0, le=30)] = 0.45


class RadarMetric(Contract):
    kp_id: str
    target: float
    actual: float


class PrintQuestionEdit(Contract):
    stem: str | None = Field(None,min_length=1,max_length=5000)
    answers: list[str] | None = Field(None,min_length=1,max_length=40)
    score: int | None = Field(None,ge=1,le=100)


class PaperExport(Contract):
    student_id: PositiveInt | None = None
    heading: str = Field("姓名________　班级________　日期________　用时________　得分________", max_length=500)
    spacing: Literal["compact","loose"] = "compact"
    edits: dict[str,PrintQuestionEdit] = Field(default_factory=dict,max_length=500)
    question_ids: list[PositiveInt] = Field(min_length=1, max_length=500)
    subject_id: Key = "english"
    title: str = Field("课堂练习", min_length=1, max_length=120)
    format: Literal["docx", "pdf"]
    edition: Literal["student", "teacher", "both"] = "both"


class GenerateItems(Contract):
    subject_id: Key
    point_id: Key | None = None
    count: Annotated[int, Field(ge=1, le=20)]
    qtype: Literal["choice","fill","solution"] = "choice"
    topic: str = Field("",max_length=600)
    stage: str = Field("初中",max_length=24)


class DifficultyBin(Contract):
    lower: float
    upper: float
    count: int


class FallbackDiagnostic(Contract):
    triggered: bool
    stage: Literal["PASS_0", "PASS_1_RELAXED", "PASS_2_PARTIAL"]
    solver_status: str
    quota_shortfalls: dict[str, int]
    kp_shortfalls: dict[str, float]
    human_summary: str


class PaperHealthReport(Contract):
    kp_radar: list[RadarMetric]
    difficulty_histogram: list[DifficultyBin]
    estimated_duration_min: float
    conflict_pair_count: int
    solve_time_ms: float


class PreviewQuestion(Contract):
    score: int = 1
    id: int
    qtype: str
    stem: str
    options: list[str]
    answers: list[str]
    explanation: str
    passage: str = ""
    points: list[str] = Field(default_factory=list)


class PaperAssembleResponse(Contract):
    questions: list[PreviewQuestion] = Field(default_factory=list)
    status: Literal["COMPLETE", "PARTIAL", "TIMEOUT"]
    question_ids: list[int]
    report: PaperHealthReport
    diagnostic: FallbackDiagnostic
    ai_unverified_ids: list[int] = Field(default_factory=list)
    ai_ready_ids: list[int] = Field(default_factory=list)
    remaining: dict[str,int] = Field(default_factory=dict)
