"""Teacher-owned preferences for the current subject."""
import json

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from tutoros import subject_rules as rules
from tutoros.ai_task import run_json_task
from tutoros.api.workspace import Local
from tutoros.database import connection
from tutoros.library_jobs import _client
from tutoros.llm import PRO_MODEL
from tutoros.subjects import require_subject

router = APIRouter()
CUSTOM_NOTES_WARNING_THRESHOLD = 900


class BlueprintSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=80)
    section_type: str
    count: StrictInt = Field(ge=1, le=100)
    score_each: float | int = Field(ge=0, le=200)
    instruction: str = Field(default="", max_length=500)


class Overrides(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_card_id: str
    custom_notes: str = ""
    block_overrides: dict[str,str] = Field(default_factory=dict)
    check_switches: dict[str,StrictBool]
    exam_blueprint: list[BlueprintSection] | None = None


class Preview(Overrides):
    stage: str = "初中"
    kinds: list[str] = Field(default_factory=lambda:["choice"])


def describe(data,stage="初中",kinds=("choice",)):
    base = data["base_card_id"]
    defaults = rules.defaults(base)
    baseline = {**defaults, "constitution": data.get("constitution", {})}
    baseline_tokens = max((rules.estimate(rules.prompt(baseline,stage,[k])) for k in kinds), default=0)
    notes = data["custom_notes"].strip()
    notes_tokens = rules.estimate(notes)
    if notes_tokens > CUSTOM_NOTES_WARNING_THRESHOLD:
        length_status, length_label = "warning", "专属要求较长"
    elif notes:
        length_status, length_label = "normal", "已添加专属要求"
    else:
        length_status, length_label = "baseline", "标准基线"
    blueprint = data.get("exam_blueprint", defaults["exam_blueprint"])
    return {**data, "base_name":rules._card(base)["meta"]["name"], "blocks":rules.blocks(base,kinds),
            "exam_blueprint": blueprint,
            "defaults":defaults["check_switches"], "tokens":max((rules.estimate(rules.prompt(data,stage,[k])) for k in kinds),default=0),
            "baseline_tokens":baseline_tokens, "custom_notes_tokens":notes_tokens,
            "custom_notes_chars":len(notes),
            "custom_notes_warning_threshold":CUSTOM_NOTES_WARNING_THRESHOLD,
            "length_status":length_status, "length_label":length_label,
            "customized":bool(data["custom_notes"] or data["block_overrides"]
                              or data["check_switches"]!=defaults["check_switches"]
                              or blueprint != defaults["exam_blueprint"])}


@router.get("/rule-templates")
def templates():
    return [{"id":key,"name":rules._card(key)["meta"]["name"],"switches":rules.defaults(key)["check_switches"],
             "exam_blueprint":rules.default_exam_blueprint(key)} for key in sorted(rules.SUBJECTS)]


@router.get("/library/{subject}/rules")
def read(subject:str,ws:Local):
    return describe(rules.read_rules(ws.database,subject))


@router.post("/library/{subject}/rules/preview")
def preview(subject:str,body:Preview,ws:Local):
    with connection(ws.database) as conn:
        require_subject(conn,subject)
    return describe({**rules.read_rules(ws.database,subject), **rules.validate(body.model_dump())},body.stage,body.kinds)


@router.put("/library/{subject}/rules")
def save(subject:str,body:Overrides,ws:Local):
    with connection(ws.database) as conn:
        rules.write_rules(conn,subject,body.model_dump())
    return read(subject,ws)


@router.post("/library/{subject}/rules/reset")
def reset(subject:str,ws:Local):
    with connection(ws.database) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT base_card_id FROM subject_rule_overrides WHERE subject_id=?",(subject,)).fetchone()
        rules.write_rules(conn,subject,rules.defaults(row[0] if row else rules.resolve_subject(subject)))
    return read(subject,ws)


class Samples(BaseModel):
    samples: list[str] = Field(min_length=1,max_length=2)
    base_card_id: str


@router.post("/library/{subject}/rules/suggest")
def suggest(subject:str,body:Samples,ws:Local):
    rules.defaults(body.base_card_id)
    with connection(ws.database) as conn:
        name = require_subject(conn,subject)["name"]
    if any(not s.strip() or len(s)>4000 for s in body.samples):
        raise ValueError("请每题输入 1–4000 字。")
    def parse(data):
        if not isinstance(data,dict) or any(not isinstance(data.get(k),str) or not data[k].strip() for k in ("custom_notes","exemplars")):
            raise ValueError("未收到完整的规范建议。")
        return {k:data[k].strip()[:n] for k,n in [("custom_notes",200),("exemplars",300)]}
    messages=[{"role":"system","content":"依据学科与样题提炼教师偏好。返回 JSON，仅含 custom_notes（200字以内）和 exemplars（1条示范，300字以内）字符串。"},
              {"role":"user","content":json.dumps({"学科":name,"底座":body.base_card_id,"样题":body.samples},ensure_ascii=False)}]
    return run_json_task(_client(ws.database),purpose="subject_rule_suggest",model=PRO_MODEL,messages=messages,
                         validate=parse,max_repairs=0,max_tokens=800).data
