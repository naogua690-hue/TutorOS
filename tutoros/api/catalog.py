from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from tutoros import pack_draft, questions, subject_catalog, subject_library, subject_packs, subjects
from tutoros.api.workspace import Local
from tutoros.database import connection
from tutoros.library_jobs import _client
from tutoros.subject_vision import recognize

router = APIRouter(tags=["packs", "library"])


class PackChoice(BaseModel):
    subject_id: str
    id: str
    version: str


class Draft(BaseModel):
    region: str
    stage: str
    subject: str
    edition: str


class ProfessorDraft(Draft):
    selected_units: list[tuple[str,int]] | None = None
    tier: Literal["light","standard","deep"] | None = None
    volumes: str = ""
    approved_profile: dict | None = None
    material: str = ""


@router.post("/packs/book-directory")
def book_directory(body: ProfessorDraft, ws:Local):
    from tutoros.book_references import reference_profile
    info = pack_draft.generation_info(**body.model_dump(exclude={"selected_units","approved_profile"}))
    return _directory_summary(reference_profile(info["input"]), info["input"], ws.database)


def _directory_summary(profile, details, database):
    """Local references and model-generated directories share unit identity and estimates."""
    from tutoros.pack_slices import inventory, targets, estimate_work
    if not profile:
        return {"books": {}, "estimates": {}, "sources": {}}
    scope = subjects.subject_key(details["学科"])
    existing = {}
    if subject_packs.active_pack(database, scope, allow_unregistered=True):
        existing = {(row["book"],row["title"]):row for row in inventory(database, scope)}
    books, estimates, disciplines = {}, {}, {}
    _, catalog = pack_draft._profile(profile, details)
    for book, rows in catalog["books"].items():
        books[book] = [r["title"] for r in rows]
        estimates[book], disciplines[book] = [], []
        for row in rows:
            modules = [m for m in catalog["modules"] if any(p["id"] in row["points"] for p in m["points"])]
            branches = list(dict.fromkeys(m["discipline"] for m in modules))
            disciplines[book].append(branches[0] if len(branches) == 1 else "跨学科")
            saved = existing.get((book, row["title"]), {})
            if saved.get("points") != row["points"]:
                saved = {}
            remaining = {}
            for tier in ("light", "standard", "deep"):
                cards, questions = targets(tier, len(modules))
                remaining[tier] = estimate_work(max(0, cards-len(saved.get("card_ids", []))),
                                                max(0, questions-saved.get("questions", 0)))
            estimates[book].append(remaining)
    return {"books": books, "estimates": estimates, "sources": profile.get("sources", {}), "disciplines": disciplines}


@router.get("/packs")
def packs(ws: Local):
    from tutoros.subject_adapters import teaching_context
    rows = subjects.list_subjects(ws.database)
    return {"official": ["english", "math"], "subjects": [dict(row, subject_category=teaching_context(ws.database,row["id"])["subject_category"]) for row in rows],
            "installed": subject_packs.installed_packs(ws.database)}


@router.get("/packs/current")
def current_subject(ws: Local, request: Request):
    available = subjects.list_subjects(ws.database)
    selected = request.cookies.get("tutoros_subject")
    return next((row for row in available if row["id"] == selected), available[0] if available else None)


class BlankSubject(BaseModel):
    name: str
    base_card_id: str | None = None


class RemovePack(PackChoice):
    confirmed: Literal[True]


@router.post("/packs/remove")
def remove_pack(body: RemovePack, ws: Local):
    subject_packs.retire_pack(ws.database, body.subject_id, body.id, body.version)
    return {"removed": True}


@router.post("/packs/blank")
def blank_subject(body: BlankSubject, ws: Local):
    return {"subject_id": subjects.add_subject(ws.database, body.name, base_card_id=body.base_card_id)}


@router.put("/packs/current/{subject_id}")
def select_subject(subject_id: str, ws: Local, response: Response):
    with connection(ws.database) as conn:
        selected = dict(subjects.require_subject(conn, subject_id))
    response.set_cookie("tutoros_subject", subject_id, httponly=True, samesite="strict")
    return selected


@router.post("/packs/official/{subject_id}")
def enable(subject_id: Literal["english", "math"], ws: Local):
    return {"subject_id": subject_packs.enable_official(ws.database, subject_id)}


@router.post("/packs/activate")
def activate(body: PackChoice, ws: Local):
    subject_packs.activate_pack(ws.database, body.subject_id, body.id, body.version)
    return body


async def limited_body(request, maximum):
    data = bytearray()
    async for block in request.stream():
        if len(data) + len(block) > maximum:
            raise HTTPException(413, "上传文件过大。")
        data.extend(block)
    return bytes(data)


@router.post("/packs/import")
async def import_zip(request: Request, ws: Local):
    raw = await limited_body(request, subject_packs.MAX_PACK_BYTES)
    subject, created = await run_in_threadpool(subject_packs.import_pack, ws.database, raw)
    return {"subject_id": subject, "created": created}


@router.post("/packs/draft")
def draft(body: Draft, ws: Local):
    subject, elapsed = pack_draft.draft_pack(ws.database, _client(ws.database), **body.model_dump())
    return {"subject_id": subject, "elapsed_seconds": elapsed}


@router.post("/packs/professor", status_code=202)
def professor(body: ProfessorDraft, ws: Local):
    from hashlib import sha256
    from tutoros.api.prep import require_worker
    from tutoros.jobs import enqueue

    info = pack_draft.generation_info(**body.model_dump(exclude={"approved_profile","selected_units"}))
    if body.selected_units is not None:
        if not body.selected_units or len(set(body.selected_units))!=len(body.selected_units):
            raise ValueError("请至少选择一个单元，每个单元只选一次。")
        info["selected_units"]=body.selected_units
    if body.approved_profile:
        pack_draft._profile(body.approved_profile,info["input"])
        info["approved_profile"] = body.approved_profile
    require_worker(ws.database)
    return {"job_id": enqueue(ws.database, "subject_pack", info,
                              dedupe_key="pack:" + sha256(pack_draft._body(info)).hexdigest())}


@router.post("/packs/jobs/{job_id}/cancel")
def cancel_pack_job(job_id:int,ws:Local):
    from tutoros.jobs import cancel
    with connection(ws.database) as conn:
        row = conn.execute("SELECT kind FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row or row[0] not in ("subject_pack","subject_pack_slice"):
            raise HTTPException(404,"未找到学科包任务。")
    return {"cancelled":cancel(ws.database,job_id)}


@router.get("/packs/professor/{job_id}")
def professor_result(job_id: int, ws: Local):
    import json
    with connection(ws.database) as conn:
        row = conn.execute("SELECT result FROM jobs WHERE id=? AND kind='subject_pack' AND status='done'",
                           (job_id,)).fetchone()
    if not row:
        raise HTTPException(404, "还没有已完成的学科包。")
    result = json.loads(row["result"])
    if result.get("needs_confirmation"):
        result["directory"] = _directory_summary(result["profile"], result["input"], ws.database)
    return result


class SliceRequest(BaseModel):
    units: list[tuple[str,int]]
    tier: Literal["standard","deep"] = "standard"
    mode: Literal["all","cards","questions"] = "all"


class Calibration(BaseModel):
    reference: list[str]
    books: dict[str,list[dict]]


@router.get("/library/{subject}/calibration")
def calibration(subject:str,ws:Local):
    pack=subject_packs.active_pack(ws.database,subject)
    if not pack or not pack.manifest.get("constitution"):
        return None
    catalog=pack.section("catalog",{})
    return {"reference":[pack.manifest["id"],pack.manifest["version"]],
            "books":{k:[{"title":r["title"],"points":list(r["points"])} for r in rows] for k,rows in catalog["books"].items()},
            "points":{p["id"]:p["name"] for m in catalog["modules"] for p in m["points"]}}


@router.put("/library/{subject}/calibration")
def save_calibration(subject:str,body:Calibration,ws:Local):
    return {"version":pack_draft.recalibrate(ws.database,subject,body.reference,body.books)}


@router.get("/library/{subject}/slices")
def slice_inventory(subject:str, ws:Local):
    from tutoros.pack_slices import inventory, targets, estimate_work
    pack = subject_packs.active_pack(ws.database,subject)
    tier = "deep" if pack and pack.manifest.get("build_tier")=="deep" else "standard"
    result = []
    for r in inventory(ws.database,subject):
        cards,questions = targets(tier,len(r["modules"]))
        count = sum(m["id"] in r["card_ids"] for m in r["modules"][:cards])
        result.append({"book":r["book"],"index":r["index"],"title":r["title"],"cards":count,
                       "tier":tier,"target_cards":cards,"target_questions":questions,"questions":r["questions"],
                       "remaining":estimate_work(max(0,cards-count),max(0,questions-r["questions"]))})
    return result


@router.post("/library/{subject}/slices",status_code=202)
def enqueue_slice(subject:str, body:SliceRequest, ws:Local):
    from tutoros.api.prep import require_worker
    from tutoros.jobs import enqueue
    if not body.units:
        raise ValueError("请选择要补全的单元。")
    require_worker(ws.database)
    pack = subject_packs.active_pack(ws.database, subject)
    pack_ref = [pack.manifest["id"], pack.manifest["version"], pack.digest] if pack else None
    params = {**body.model_dump(), "subject_id": subject, **({"pack_ref": pack_ref} if pack_ref else {})}
    return {"job_id":enqueue(ws.database,"subject_pack_slice",params,dedupe_key="slice:"+pack_draft.sha256(pack_draft._body(params)).hexdigest())}


class PackSettings(BaseModel):
    reference: list[str]
    constitution: dict
    assessments: dict
    layout: dict


@router.get("/library/{subject_id}/pack-settings")
def pack_settings(subject_id: str, ws: Local):
    pack = subject_packs.active_pack(ws.database, subject_id)
    if not pack or not pack.manifest.get("constitution"):
        return None
    manifest = pack.manifest
    return {**{key: manifest[key] for key in ("constitution", "assessments", "layout", "subject_category")},
            "labels": pack_draft.CONSTITUTION, "reference": [manifest["id"], manifest["version"]]}


@router.put("/library/{subject_id}/pack-settings")
def save_pack_settings(subject_id: str, body: PackSettings, ws: Local):
    values = body.model_dump(exclude={"reference"})
    return {"version": pack_draft.save_settings(ws.database, subject_id, body.reference, values)}


@router.get("/library/{subject_id}/tree")
def tree(subject_id: str, ws: Local):
    with connection(ws.database) as conn:
        subject = dict(subjects.require_subject(conn, subject_id))
    return subject_catalog.tree(ws.database, subject)


@router.get("/library/{subject_id}/questions")
def bank(subject_id: str, ws: Local, point: str | None = None, points: str = "", images_only: bool = False, include_archived: bool = False, keyword: str = "", source_kind: str | None = None,
         limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0):
    return questions.list_questions(ws.database, subject_id=subject_id, point_id=point,
                                    point_ids=points.split(",") if points else (), images_only=images_only, include_archived=include_archived, limit=limit, offset=offset, keyword=keyword, source_kind=source_kind)


class MemoryCard(BaseModel):
    point: str
    front: str
    meaning: str
    example: str = ""
    pitfall: str = ""


class WritingDraft(BaseModel):
    instruction: str
    essay: str
    query: str = ""
    examples: list[int] = []


@router.get("/library/{subject}/writing-corpus")
def writing_corpus(subject:str,ws:Local,term:str=""):
    from tutoros.language_review import corpus
    return corpus(ws.database,subject,term)


@router.post("/library/{subject}/writing-review",status_code=202)
def queue_writing(subject:str,body:WritingDraft,ws:Local):
    from tutoros.api.prep import require_worker
    from tutoros.jobs import enqueue
    from tutoros.subject_adapters import teaching_context
    if teaching_context(ws.database,subject)["subject_category"]!="language":
        raise ValueError("请切换到语言学科。")
    if not 1<=len(body.essay.strip())<=16000 or not 1<=len(body.instruction.strip())<=3000:
        raise ValueError("请填写作文要求和正文，正文最多 16000 字。")
    require_worker(ws.database)
    return {"job_id":enqueue(ws.database,"language_review",{**body.model_dump(),"subject_id":subject})}


@router.get("/library/{subject}/writing-review/{ident}")
def writing_result(subject:str,ident:int,ws:Local):
    import json
    with connection(ws.database) as conn:
        row=conn.execute("SELECT result FROM jobs WHERE id=? AND subject_id=? AND kind='language_review' AND status='done'",(ident,subject)).fetchone()
    if not row:
        raise HTTPException(404,"本次作文反馈尚未生成。")
    return json.loads(row[0])


class BankItem(BaseModel):
    stem: str
    options: list[str] = []
    answers: list[str]
    explanation: str
    qtype: Literal["choice", "fill", "solution"]
    score: int
    point: str
    origin: str
    asset_id: str | None = None
    image_png: str | None = Field(default=None,max_length=12*1024*1024)
    alt: str = "题图"
    verification: dict | None = None
    source_kind: Literal["real", "teacher"] = "teacher"
    facts: list[str] | str | None = None


class AssetFacts(BaseModel):
    facts: list[str] | str = []


@router.post("/library/{subject_id}/questions", status_code=201)
def add_question(subject_id: str, body: BankItem, ws: Local):
    import base64
    image=None
    if body.image_png is not None:
        image=base64.b64decode(body.image_png,validate=True)
        if body.asset_id or not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("请选择有效的题图。")
        decoded=subject_library.page_image(image)
        if decoded.width*decoded.height>16_000_000:
            raise ValueError("题图过大，请缩小选区。")
    ident, asset_id = subject_library.save_bank_item(ws.database, subject_id, image=image, **body.model_dump(exclude={"image_png"}))
    return {"id": ident, "asset_id": asset_id}


@router.post("/library/{subject_id}/cards", status_code=201)
def add_card(subject_id: str, body: MemoryCard, ws: Local):
    return {"id": subject_library.save_card(ws.database, subject_id, **body.model_dump())}


@router.post("/library/{subject_id}/crop")
async def crop(subject_id: str, request: Request, ws: Local, left: int, top: int, right: int, bottom: int,
               title: str, origin: str, point: str = "", page: int = 1, facts: str = ""):
    raw = await limited_body(request, 24 * 1024 * 1024)

    def save():
        image = subject_library.page_image(raw, page=page)
        cropped = subject_library.crop_image(image, (left, top, right, bottom))
        return subject_library.save_asset(ws.database, subject_id, title=title, origin=origin, point=point,
                                          image=cropped, facts=facts or None)

    return {"asset_id": await run_in_threadpool(save)}


@router.post("/library/{subject_id}/transcribe-crop")
async def transcribe_crop(subject_id:str,request:Request,ws:Local,left:int,top:int,right:int,bottom:int,page:int=1):
    raw=await limited_body(request,24*1024*1024)
    def preview():
        image=subject_library.page_image(raw,page=page)
        cropped=subject_library.crop_image(image,(left,top,right,bottom))
        return recognize(ws.database,subject_library.page_image(cropped),subject_id=subject_id)
    return await run_in_threadpool(preview)


@router.post("/library/{subject_id}/assets/{asset_id}/transcribe")
def transcribe(subject_id: str, asset_id: str, ws: Local):
    image = subject_library.get_asset(ws.database, subject_id, asset_id)["image"]
    return recognize(ws.database, subject_library.page_image(image), subject_id=subject_id)


@router.get("/library/{subject_id}/cards")
def cards(subject_id: str, ws: Local, point: str | None = None, points: str = "", keyword: str = '', limit: Annotated[int,Query(ge=1,le=200)] = 100, offset: Annotated[int,Query(ge=0)] = 0):
    return subject_library.list_cards(ws.database, subject_id, point, points=points.split(",") if points else (), keyword=keyword, limit=limit, offset=offset)


@router.get("/library/{subject_id}/assets")
def assets(subject_id: str, ws: Local, point: str | None = None, points: str = "", keyword: str = '', limit: Annotated[int,Query(ge=1,le=200)] = 100, offset: Annotated[int,Query(ge=0)] = 0):
    return subject_library.list_assets(ws.database, subject_id, point, points=points.split(",") if points else (), keyword=keyword, limit=limit, offset=offset)


@router.get("/library/{subject_id}/assets/{asset_id}")
def asset(subject_id: str, asset_id: str, ws: Local):
    image = subject_library.get_asset(ws.database, subject_id, asset_id)["image"]
    return Response(image, media_type="image/png" if image.startswith(b"\x89PNG") else "application/octet-stream")


@router.put("/library/{subject_id}/assets/{asset_id}/facts")
def set_asset_facts(subject_id: str, asset_id: str, body: AssetFacts, ws: Local):
    return {"asset_id": asset_id, "facts": subject_library.update_asset_facts(ws.database, subject_id, asset_id, body.facts)}

@router.get("/library/{subject_id}/modules")
def modules(subject_id: str, ws: Local):
    from collections import defaultdict
    from tutoros.knowledge import card_statuses
    from tutoros.subject_adapters import catalog, teaching_context
    statuses = card_statuses(ws.database)
    category = None if subject_id in ("english", "math") else teaching_context(ws.database, subject_id)["subject_category"]
    result = []
    grouped = defaultdict(set)
    with connection(ws.database) as conn:
        for tag,ident in conn.execute("""SELECT p.point_id,p.question_id FROM question_points p JOIN questions q
                ON q.id=p.question_id WHERE coalesce(q.subject_id,'english')=? AND q.archived=0""",(subject_id,)):
            grouped[tag].add(ident)
    for module in catalog(ws.database, subject_id).get("modules", []):
        keys = [module["id"], *(point["id"] for point in module.get("points", []))]
        total = len(set().union(*(grouped[k] for k in keys)))
        key = module["id"] if subject_id == "english" else f"{subject_id}:{module['id']}"
        result.append(dict(module, total=total, card_status=statuses.get(key), subject_category=category))
    return result

class TeacherPoint(BaseModel):
    topic: str
    name: str


@router.post("/library/{subject_id}/points", status_code=201)
def add_teacher_point(subject_id: str, body: TeacherPoint, ws: Local):
    from tutoros.teaching import clean_text
    topic = clean_text(body.topic, "章节或主题", 160, required=True)
    name = clean_text(body.name, "考点", 160, required=True)
    with connection(ws.database) as conn:
        subjects.require_subject(conn, subject_id)
        conn.execute("INSERT OR IGNORE INTO teacher_catalog_points(subject_id,topic,name) VALUES (?,?,?)",
                     (subject_id, topic, name))
        ident = conn.execute("SELECT id FROM teacher_catalog_points WHERE subject_id=? AND topic=? AND name=?",
                             (subject_id, topic, name)).fetchone()[0]
    return {"point": f"local-point-{ident}"}


class MethodRevision(BaseModel):
    key: str = ""
    body: dict
    revision: int = 0
    enabled: bool = True


@router.get("/library/{subject_id}/methods")
def library_methods(subject_id: str, ws: Local):
    from tutoros.library_methods import entries
    return entries(ws.database, subject_id)


@router.put("/library/{subject_id}/methods")
def save_library_method(subject_id: str, body: MethodRevision, ws: Local):
    from tutoros.library_methods import save
    return save(ws.database, subject_id, **body.model_dump())

def subject_module(ws, subject, ident):
    from tutoros.subject_adapters import catalog
    for module in catalog(ws.database, subject).get("modules", []):
        if module["id"] == ident:
            return (ident if subject == "english" else subject + ":" + ident), module
    raise HTTPException(404, "当前学科没有此模块。")


class ModuleAnchor(BaseModel):
    point_id: str
    keywords: list[str]
    textbook_unit: str = ""


@router.post("/library/{subject_id}/modules/{module}/anchors")
def module_anchors(subject_id: str, module: str, ws: Local):
    from tutoros.teaching_drafts import draft
    _, spec = subject_module(ws,subject_id,module)
    with connection(ws.database) as conn:
        tree_data = subject_catalog.tree(ws.database,dict(subjects.require_subject(conn,subject_id)))
    ids = {point["id"] for point in spec["points"]}
    units = [unit["title"] for version in tree_data for chapters in version["books"].values() for unit in chapters
             if ids.intersection(unit.get("points",{}))]
    def decode(data):
        rows = [ModuleAnchor.model_validate(row) for row in data["anchors"]]
        if not rows or any(r.point_id not in ids or not r.keywords for r in rows):
            raise ValueError("锚点须使用模块已有子考点。")
        return [{"point_id":r.point_id,"keywords":list(dict.fromkeys(k.strip()[:60] for k in r.keywords if k.strip()))[:6],
                 "textbook_unit":r.textbook_unit if r.textbook_unit in units else ""} for r in rows]
    return draft(ws.database,subject_id,"module_anchors",
                 "返回 anchors 数组。各项含原 point_id、能区分该考点的 keywords 和关联的现有 textbook_unit。",
                 {"module":spec,"units":units},decode)


@router.post("/library/{subject_id}/modules/{module}/collect")
def collect_questions(subject_id: str, module: str, anchors: list[ModuleAnchor], request: Request, ws: Local):
    from backend.app.schemas.paper_engine import DedupCandidateInput
    _, spec = subject_module(ws,subject_id,module)
    allowed = {p["id"] for p in spec["points"]}
    if len(anchors)>60 or any(a.point_id not in allowed or len(a.keywords)>6 for a in anchors):
        raise ValueError("请选择本模块已有考点。")
    matches = set()
    with connection(ws.database) as conn:
        for anchor in anchors:
            terms = [w.strip() for w in anchor.keywords if 1 < len(w.strip()) <= 60]
            for word in terms:
                for row in conn.execute("""select id from questions where coalesce(subject_id,'english')=? and archived=0
                    and instr(lower(stem),lower(?))>0""",(subject_id,word)):
                    matches.add((row[0],anchor.point_id))
                result = request.app.state.paper_indexes.check(DedupCandidateInput(subject_id=subject_id,stem=word))
                matches.update((m.question_id,anchor.point_id) for m in result.matches if m.score >= .9)
        conn.execute("BEGIN IMMEDIATE")
        before = conn.total_changes
        conn.executemany("""insert or ignore into question_points(question_id,point_id)
            select id,? from questions where id=? and archived=0 and coalesce(subject_id,'english')=?""",
            [(point,qid,subject_id) for qid,point in sorted(matches)])
        return {"added":conn.total_changes-before}


@router.get("/library/{subject_id}/modules/{module}/card")
def scoped_card(subject_id: str, module: str, ws: Local):
    from tutoros import knowledge
    key, _ = subject_module(ws, subject_id, module)
    return {"card": knowledge.get_card(ws.database, key), "history": knowledge.card_history(ws.database, key)}


@router.get("/library/{subject_id}/modules/{module}/handout/{edition}")
def module_handout(subject_id: str, module: str, edition: Literal["student", "teacher"],
                   revision: int, ws: Local):
    from io import BytesIO
    from docx import Document
    from tutoros import knowledge
    from tutoros.module_export import _card_pages
    from .prep import download

    key, spec = subject_module(ws, subject_id, module)
    entry = knowledge.get_card(ws.database, key)
    if not entry or entry["status"] != "confirmed" or entry["revision"] != revision:
        raise HTTPException(409, "讲解卡已变化，请刷新后导出已确认版本。")
    document = Document()
    document.core_properties.title = spec["name"] + "讲义"
    _card_pages(document, entry["body"], include_notes=edition == "teacher")
    stream = BytesIO()
    document.save(stream)
    return download(stream.getvalue(), f"handout-{edition}.docx")


class CardRevision(BaseModel):
    body: dict
    expected_revision: int | None = None
    confirm: bool = False


@router.put("/library/{subject_id}/modules/{module}/card")
def store_card(subject_id: str, module: str, body: CardRevision, ws: Local):
    from tutoros import knowledge
    key, spec = subject_module(ws, subject_id, module)
    old = knowledge.get_card(ws.database, key)
    content = body.body
    if "subject_category" in content:
        from tutoros.subject_adapters import teaching_context
        category = teaching_context(ws.database, subject_id)["subject_category"]
        mode = "manual" if body.confirm or not old else old["body"].get("generated_mode", "manual")
        content = knowledge.validate_general_card(content, category, mode)
    return {"revision": knowledge.save_card(ws.database, key, content, module_spec=spec,
            source="ai_edited" if old and old["source"] != "teacher" else "teacher",
            status="confirmed" if body.confirm else "draft", expected_revision=body.expected_revision)}


@router.post("/library/{subject_id}/modules/{module}/draft")
def draft_subject_card(subject_id: str, module: str, ws: Local):
    from tutoros.knowledge import draft_scoped_card
    key, spec = subject_module(ws, subject_id, module)
    return draft_scoped_card(ws.database,key,spec)

@router.get("/library/{subject_id}/questions/{qid}/assets/{asset_id}")
def question_figure(subject_id: str, qid: int, asset_id: str, ws: Local):
    from tutoros.math_documents import _figure
    question = questions.get_question(ws.database, qid, subject_id=subject_id)
    payload = (question or {}).get("payload") or {}
    for block in payload.get("content", []):
        if block.get("type") == "image" and block.get("asset_id") == asset_id:
            return Response(_figure(ws.database, {**payload, "subject_id": subject_id}, block), media_type="image/png")
    raise HTTPException(404, "这道题没有该原图。")

@router.get("/library/english/vocabulary")
def vocabulary_units():
    from tutoros.syllabus import BOOKS, list_units
    from tutoros.vocabulary import load_unit_vocabulary
    return [{"book": book, "unit": unit["title"], "code": unit["unit_code"],
             "words": entry["words"], "source": entry["source"]}
            for book in BOOKS for unit in list_units(book)
            if (entry := load_unit_vocabulary(book, unit["unit_code"]))]

@router.post("/library/{subject_id}/modules/{module}/memory-draft")
def memory_draft(subject_id: str, module: str, ws: Local):
    from tutoros.knowledge import get_card
    from tutoros.teaching_drafts import draft
    key, spec = subject_module(ws, subject_id, module)
    card = get_card(ws.database,key)
    if not card or card["status"] != "confirmed":
        raise ValueError("请先确认讲解卡。")
    def decode(reply):
        rows = [MemoryCard.model_validate(r) for r in reply["cards"]]
        points = {p["id"] for p in spec["points"]}
        if not rows or any(r.point not in points or not r.front.strip() or not r.meaning.strip() for r in rows):
            raise ValueError("双面卡缺少考点、正面或释义。")
        return [r.model_dump() for r in rows]
    return draft(ws.database,subject_id,"module_memory","提炼双面卡。返回 cards 数组，每项含 point（沿用 point_id）、front、meaning、pitfall 字符串。",
                 card["body"],decode)

class VolumeInput(BaseModel):
    book: str
    text: str
    stage: str = ""
    edition: str = ""


class VolumeChapter(BaseModel):
    title: str
    points: list[str]


class VolumeSave(BaseModel):
    book: str
    chapters: list[VolumeChapter]
    replace: bool = False


@router.post("/library/{subject_id}/volume-photo")
async def volume_photo(subject_id: str, request: Request, ws: Local):
    raw = await limited_body(request, 24 * 1024 * 1024)
    def transcribe_directory():
        return recognize(ws.database, subject_library.page_image(raw), subject_id=subject_id, directory=True)
    return await run_in_threadpool(transcribe_directory)


@router.post("/library/{subject_id}/volume-draft")
def draft_volume(subject_id: str, body: VolumeInput, ws: Local):
    from tutoros.teaching_drafts import draft
    def decode(reply):
        rows = [VolumeChapter.model_validate(c) for c in reply["chapters"]]
        if not rows or any(not c.title.strip() or not c.points for c in rows):
            raise ValueError("请核对单元与考点。")
        return [c.model_dump() for c in rows]
    return draft(ws.database,subject_id,"book_catalog","按粘贴的教材目录起草单册考点，返回 chapters 数组，每项含 title 和 points 字符串数组。",
                 body.model_dump(),decode)


@router.post("/library/{subject_id}/volume-version")
def save_volume(subject_id: str, body: VolumeSave, ws: Local):
    return pack_draft.volume_version(ws.database, subject_id, body.book.strip(),
                                   [c.model_dump() for c in body.chapters], replace=body.replace)
