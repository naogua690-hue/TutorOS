"""Teacher actions shared by the React pages and the existing local business layer."""

import base64
from dataclasses import replace
from io import BytesIO
import json
from secrets import choice
import sqlite3
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, PositiveInt, SecretStr, StrictBool
from starlette.concurrency import run_in_threadpool

from tutoros import lessons, local_api, reports, sessions, subject_library
from tutoros.api.catalog import limited_body
from tutoros.api.prep import current, download
from tutoros.api.workspace import Local
from tutoros.database import connection
from tutoros.free_documents import material_refs, read_available_items, standalone_files
from tutoros.free_prep import (
    completed_free_preps,
    require_free_export_ready,
    set_free_prep_archived,
)
from tutoros.free_slot_swap import slots, version_digest
from tutoros.llm import DeepSeekClient, LLMError, load_settings
from tutoros.math_sources import can_lock
from tutoros.math_verify import verify
from tutoros.prep_trash import clear_selected_preps
from tutoros.runtime_database import WORKTREE, sandbox_mode
from tutoros.saved_material import checked_material
from tutoros.students import timestamp

router = APIRouter()


class Credentials(BaseModel):
    provider: Literal["DeepSeek", "OpenAI"]
    key: SecretStr = SecretStr("")
    model: str | None = Field(None, max_length=150)


@router.post("/system/provider/models")
def model_list(body: Credentials, ws: Local):
    key = body.key.get_secret_value()
    settings = local_api.provider_settings(body.provider, key) if key else load_settings(WORKTREE, ws.database)
    if not settings or settings.provider != body.provider:
        raise ValueError("请填写所选服务商的 API Key。")
    return _list_models(settings)


def _list_models(settings):
    import httpx
    url = settings.base_url.rstrip("/")
    url += "/models" if url.endswith("/v1") else "/v1/models"
    try:
        response = httpx.get(url, headers={"Authorization": "Bearer " + settings.api_key}, timeout=10)
        response.raise_for_status()
        rows = response.json()["data"]
        models = sorted({row["id"] for row in rows if isinstance(row.get("id"), str)})
        catalog = json.loads((WORKTREE/"tutoros/resources/model_catalog.json").read_bytes())
        return {"models":models,"additional":len(set(models)-set(catalog.get(settings.provider,[])))}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("模型列表暂时不可用，可手动填写模型名。") from None


@router.get("/system/provider")
def provider(ws: Local, include_model: bool=False):
    settings = load_settings(WORKTREE, ws.database)
    return {
        "configured": bool(settings),
        **({"model": settings.model if settings else ""} if include_model else {}),
        "provider": settings.provider if settings else "DeepSeek",
    }


@router.post("/system/provider")
def test_and_save(body: Credentials, ws: Local):
    key = body.key.get_secret_value()
    settings = (
        local_api.provider_settings(body.provider, key, body.model)
        if key
        else load_settings(WORKTREE, ws.database)
    )
    if not settings or settings.provider != body.provider:
        raise ValueError("请填写所选服务商的 API Key。")
    if body.model and not key:
        settings = replace(settings, model=body.model.strip())
    _test_connection(ws, settings)
    if key or body.model:
        local_api.save_credentials(ws.database, settings)
    return {"provider": settings.provider, "connected": True}


class SlotCredentials(BaseModel):
    provider: Literal["Qwen", "Ark", "DeepSeek", "Kimi", "OpenAI", "Gemini", "Custom"]
    model: str = Field(max_length=200)
    base_url: str = Field(default="", max_length=2048)
    key: SecretStr = SecretStr("")


class APISettingsDraft(BaseModel):
    shared: bool
    text: SlotCredentials
    vision: SlotCredentials | None = None


class APITestDraft(SlotCredentials):
    slot: Literal["text", "vision"]


def _active_credentials(ws):
    try:
        config = local_api.read_configuration(ws.database)
        if config is None and not sandbox_mode() and (fallback := load_settings(WORKTREE)):
            config = local_api.APIConfiguration(fallback)
        return config, ""
    except LLMError as exc:
        return None, str(exc)


def _public_slot(settings):
    return {
        "provider": settings.provider,
        "model": settings.model,
        "base_url": settings.base_url if settings.provider == "Custom" else "",
        "configured": True,
    }


def _api_settings_response(config):
    return {
        "shared": not config or config.vision is None,
        "text": _public_slot(config.text) if config else None,
        "vision": _public_slot(config.for_slot("vision")) if config else None,
    }


def _resolve_slot(body, config, slot):
    saved = config.for_slot(slot) if config else None
    key = body.key.get_secret_value().strip()
    reuse = not key
    if not body.model.strip():
        raise ValueError("请填写模型名称。")
    if reuse:
        label = {"text": "备课与题目分析", "vision": "试卷识图与解析"}[slot]
        if (not saved or saved.provider != body.provider or
                (body.provider == "Custom" and local_api.normalize_base_url(body.base_url) != saved.base_url)):
            raise ValueError(f"请为「{label}」填写当前服务商的 API Key。")
        key = saved.api_key
    settings = local_api.provider_settings(body.provider, key, model=body.model, base_url=body.base_url)
    if reuse:
        settings = replace(saved, model=settings.model,
                           review_model=saved.review_model if saved.model == settings.model else settings.review_model)
    return replace(settings, use_vision_model=True)


@router.get("/system/api-settings")
def api_settings(ws: Local):
    config, error = _active_credentials(ws)
    return {
        **_api_settings_response(config),
        "default_provider": local_api.DEFAULT_PROVIDER,
        "providers": local_api.PROVIDERS,
        "configuration_error": error,
    }


@router.put("/system/api-settings")
def save_api_settings(body: APISettingsDraft, ws: Local):
    config, _ = _active_credentials(ws)
    text = _resolve_slot(body.text, config, "text")
    if not body.shared and body.vision is None:
        raise ValueError("请填写试卷识图与解析配置。")
    vision = None if body.shared else _resolve_slot(body.vision, config, "vision")
    updated = local_api.APIConfiguration(text, vision)
    local_api.save_configuration(ws.database, updated)
    return _api_settings_response(updated)


def _settings_client(ws, settings):
    return DeepSeekClient(settings, usage_log=ws.database.parent / "llm_usage.jsonl")


def _test_connection(ws, settings):
    reply = _settings_client(ws, settings).chat(
        [{"role": "user", "content": "只回复 OK。"}],
        purpose="connection_test", json_mode=False,
        max_tokens=512 if settings.provider in {"Gemini", "OpenAI"} else 32, timeout=15,
    )
    if not reply.content.strip():
        raise LLMError("服务商返回为空，请核对账户与模型。")


@router.post("/system/api-settings/models")
def slot_models(body: APITestDraft, ws: Local):
    config, _ = _active_credentials(ws)
    return _list_models(_resolve_slot(body, config, body.slot))


@router.post("/system/api-settings/test-connection")
def test_api_connection(body: APITestDraft, ws: Local):
    config, _ = _active_credentials(ws)
    _test_connection(ws, _resolve_slot(body, config, body.slot))
    return {"message": "连接成功，所选模型已响应。"}


_TEST_COLORS = (
    ((0, 64, 255), {"blue", "蓝", "蓝色", "純藍色", "纯蓝色"}),
    ((255, 0, 0), {"red", "红", "红色", "紅", "紅色", "纯红色"}),
    ((0, 210, 0), {"green", "绿", "绿色", "綠", "綠色", "纯绿色"}),
    ((255, 233, 0), {"yellow", "黄", "黄色", "黃", "黃色", "纯黄色"}),
)


@router.post("/system/api-settings/test-vision")
def test_api_vision(body: APITestDraft, ws: Local):
    from PIL import Image

    config, _ = _active_credentials(ws)
    settings = _resolve_slot(body, config, body.slot)
    local_api.require_vision(settings)
    color, answers = choice(_TEST_COLORS)
    image = BytesIO()
    Image.new("RGB", (96, 96), color).save(image, format="PNG")
    photo = base64.b64encode(image.getvalue()).decode("ascii")
    reply = _settings_client(ws, settings).chat(
        [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + photo}},
            {"type": "text", "text": "这张纯色图片是什么颜色？只回复一个英文单词。"},
        ]}],
        purpose="vision_test", json_mode=False,
        max_tokens=512 if settings.provider in {"Gemini", "OpenAI"} else 32, timeout=25,
    )
    if reply.content.strip().casefold().strip("'\"。.!！* ").strip() not in answers:
        raise LLMError("模型未能读出测试图片，请选择支持识图的模型后重试。")
    return {"message": "识图检验成功，模型已读出测试图片。"}


@router.get("/system/backups")
def snapshots(ws: Local):
    return local_api.list_snapshots(ws.database)


@router.get("/system/data-mode")
def data_mode():
    return {"sandbox": sandbox_mode()}


class SnapshotSelection(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    confirmed: Literal[True]


def require_no_pending_change(ws):
    if any((ws.database.parent / name).exists() for name in ("pending_update.json", "pending_restore.json")):
        raise HTTPException(409, "请等已安排的更新或恢复结束后再操作。")


@router.post("/system/backups/restore")
def restore_snapshot(body: SnapshotSelection, ws: Local, request: Request):
    if sandbox_mode():
        raise HTTPException(403, "空白体验版请使用一键还原。")
    require_no_pending_change(ws)
    try:
        protection = local_api.restore_snapshot(ws.database, body.filename)
    except (OSError, sqlite3.Error):
        raise HTTPException(409, "无法恢复数据库，请确认文件可用且磁盘空间充足。") from None
    request.app.state.mobile.stop()
    return {"protection_backup": protection}


class ResetSelection(BaseModel):
    confirmed: StrictBool = False


@router.post("/system/sandbox/reset")
def reset_sandbox(ws: Local, request: Request, response: Response, body: ResetSelection = ResetSelection()):
    if not sandbox_mode():
        raise HTTPException(403, "只有空白体验版可以清空数据。")
    if not body.confirmed:
        raise ValueError("请先确认清空当前体验数据。")
    require_no_pending_change(ws)
    try:
        local_api.reset_sandbox(ws.database)
    except (OSError, sqlite3.Error):
        raise HTTPException(409, "无法清空体验数据，请确认文件可用且磁盘空间充足。") from None
    request.app.state.mobile.stop()
    response.delete_cookie("tutoros_subject")
    return {"reset": True}


@router.get("/classroom/lessons")
def feed(ws: Local, subject_id: str):
    return lessons.list_lessons(
        ws.database, subject_id=subject_id, include_archived=True
    )


@router.delete("/feedback/samples/{sample_id}")
def delete_sample(sample_id: int, subject_id: str, ws: Local):
    reports.delete_voice_sample(ws.database, sample_id, subject_id=subject_id)
    return {"deleted": sample_id}


@router.get("/sessions")
def schedule(ws: Local, subject_id: str, student_id: int | None = None):
    return sessions.list_sessions(ws.database, student_id, subject_id=subject_id)


class Attendance(BaseModel):
    subject_id: str
    expected_revision: PositiveInt


@router.post("/sessions/{ident}/taught")
def mark_taught(ident: int, body: Attendance, ws: Local):
    with connection(ws.database) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = sessions.read_session(conn, ident)
        if (row["archived"] or row["subject_id"] != body.subject_id or row["revision"] != body.expected_revision
                or row["status"] not in ("planned", "prepared")):
            raise HTTPException(409, "课次已变化，请刷新后核对。")
        conn.execute("UPDATE sessions SET status='taught',revision=revision+1,updated_at=? WHERE id=?",
                     (timestamp(), ident))
    return {"status": "taught"}


class Schedule(BaseModel):
    student_ids: list[PositiveInt]
    subject_id: str
    session_date: str
    duration_minutes: PositiveInt
    note: str = ""


@router.post("/sessions", status_code=201)
def add_session(body: Schedule, ws: Local):
    return {"id": sessions.create_session(ws.database, **body.model_dump())}


@router.post("/library/{subject_id}/page-preview")
async def page_preview(subject_id: str, request: Request, ws: Local, page: int = 1):
    raw = await limited_body(request, 24 * 1024 * 1024)

    def render():
        return subject_library.png(subject_library.page_image(raw, page=page))

    return Response(await run_in_threadpool(render), media_type="image/png")


@router.post("/library/{subject_id}/verify")
def check(subject_id: str, body: dict, ws: Local):
    return verify(body)


class Selection(BaseModel):
    ids: list[PositiveInt] = Field(min_length=1, max_length=200)
    minutes: PositiveInt = 40


@router.post("/library/{subject_id}/practice/{audience}")
def selected_word(
    subject_id: str,
    audience: Literal["student", "teacher", "teacher_quick"],
    body: Selection,
    ws: Local,
):
    material = subject_library.mixed_paper(
        ws.database, subject_id, body.ids, minutes=body.minutes
    )
    data = standalone_files(ws.database, material, audiences=(audience,))[audience]
    return download(data, f"practice-{audience}.docx")


@router.get("/prep/recent")
def recent(ws: Local, subject_id: str, archived: bool = False):
    return completed_free_preps(
        ws.database,
        subject_id=subject_id,
        include_failed=True,
        archived=archived,
        limit=-1,
    )


def require_paper_scope(db, ident, subject):
    with connection(db) as conn:
        if not conn.execute(
            """SELECT 1 FROM jobs WHERE kind='free_prep' AND id=?
                AND coalesce(subject_id,'english')=?""",
            (ident, subject),
        ).fetchone():
            raise HTTPException(404, "没有找到本学科的备课。")


@router.put("/prep/papers/{ident}/archived")
def archive(ident: int, subject_id: str, archived: bool, ws: Local):
    require_paper_scope(ws.database, ident, subject_id)
    set_free_prep_archived(ws.database, ident, archived)
    return {"archived": archived}


@router.post("/prep/trash/clear")
def clear(subject_id: str, body: Selection, ws: Local):
    for ident in body.ids:
        require_paper_scope(ws.database, ident, subject_id)
    removed, retained = clear_selected_preps(
        ws.database, [("job", ident) for ident in body.ids]
    )
    return {"removed": removed, "retained": retained}


@router.get("/prep/papers/{ident}/slots")
def paper_slots(ident: int, subject_id: str, ws: Local):
    from tutoros.free_prep import free_prep_version

    with connection(ws.database) as conn:
        row = free_prep_version(
            conn, ident, subject_id=subject_id, include_archived=True
        )
        if not row or row["status"] != "done":
            raise HTTPException(404, "没有找到已完成的稿件。")
        data, params = json.loads(row["result"]), json.loads(row["params"])
        material = {"chapters": [], **(data.get("material") or {})}
        if "math_items" in material:
            items = [
                {
                    "slot_id": str(q.get("no") or i),
                    "stem": q["stem"],
                    "locked": can_lock(q),
                    "questions": [q],
                }
                for i, q in enumerate(material.get("math_items", []), 1)
            ]
        else:
            from tutoros.free_revision import _revision_items

            try:
                by_id = _revision_items(conn, material, subject_id)
            except ValueError:
                by_id = {
                    q["id"]: q
                    for q in read_available_items(conn, material_refs(material))
                }
            items = [
                {
                    "slot_id": s.id,
                    "stem": s.items[0]["stem"] if s.items else "写作任务",
                    "passage": s.passage,
                    "questions": list(s.items),
                    "locked": False,
                }
                for s in slots(material, by_id)
            ]
            for slot in items:
                ci, bi, pos = map(int, slot["slot_id"].split(":"))
                block = material["chapters"][ci]["blocks"][bi]
                if pos >= 0:
                    for offset, question in enumerate(slot["questions"]):
                        ref = block["questions"][pos+offset]
                        slot["questions"][offset] = {**question,"points_value":ref.get("points_value",block.get("score_each"))}
        if layout := material.get("print_layout"):
            rank = {key:i for i,key in enumerate(layout["order"])}
            items.sort(key=lambda s:rank.get(s["slot_id"],len(rank)))
            for slot in items:
                for j,q in enumerate(slot["questions"]):
                    value = layout["scores"].get(f"{slot['slot_id']}/{j}")
                    if value is not None:
                        slot["questions"][j] = {**q, "points_value":value}
        from tutoros.jobs import original_paper

        try:
            root, original = original_paper(conn, ident)
        except ValueError:
            root, original = ident, {}
        session = params.get("session_id")
        revision = conn.execute(
            "SELECT revision FROM session_preps WHERE session_id=?", (session,)
        ).fetchone()
        return {
            "slots": items,
            "root_job_id": root,
            "requests": original.get("_exam_requests"),
            "swap_job_id": params.get("swap_job_id"),
            "people": params.get("students", []),
            "session_id": session,
            "prep_revision": revision[0] if revision else None,
            "session_revision": params.get("session_revision"),
            "current": not row["replacement_id"] and not params.get("archived_at"),
        }


@router.get("/prep/papers/{ident}/figure")
def paper_figure(ident: int, subject_id: str, slot_id: str, asset_id: str, ws: Local):
    from tutoros.math_documents import _figure

    for s in paper_slots(ident, subject_id, ws)["slots"]:
        if s["slot_id"] == slot_id:
            for question in s["questions"]:
                payload = question.get("payload") or {}
                block = next(
                    (
                        b
                        for b in payload.get("content", ())
                        if b.get("asset_id") == asset_id
                    ),
                    None,
                )
                if block:
                    return Response(
                        _figure(
                            ws.database, {**payload, "subject_id": subject_id}, block
                        ),
                        media_type="image/png",
                    )
    raise HTTPException(404, "本稿没有这幅题图。")


class Version(BaseModel):
    version: str


@router.post("/prep/papers/{ident}/confirm")
def confirm_paper(ident: int, subject_id: str, body: Version, ws: Local):
    row = current(ws.database, ident, subject_id)
    if version_digest(row["result"]) != body.version:
        raise HTTPException(409, "稿件已更新，请重新打开。")
    data, params = json.loads(row["result"]), json.loads(row["params"])
    if "math_items" in data["material"]:
        from tutoros.math_documents import require_math_export_ready

        require_math_export_ready(ws.database, data["material"])
    else:
        material = checked_material(ws.database, data, params)
        for audience in ("student", "teacher"):
            require_free_export_ready(material, audience=audience)
    if sid := params.get("session_id"):
        from tutoros.session_prep import adopt_free_prep

        adopt_free_prep(
            ws.database,
            sid,
            ident,
            session_revision=params["session_revision"],
            prep_revision=params.get("prep_revision", 0),
        )
    else:
        with connection(ws.database) as conn:
            changed = conn.execute(
                """UPDATE jobs SET result=json_set(result,'$.confirmed_at',?)
                WHERE id=? AND result=? AND json_extract(params,'$.archived_at') IS NULL""",
                (timestamp(), ident, row["result"]),
            ).rowcount
            if not changed:
                raise HTTPException(409, "稿件已变化，请重新打开。")
    return {"confirmed": True}


@router.get("/library/{subject_id}/count")
def question_count(
    subject_id: str,
    ws: Local,
    keyword: str = "",
    source_kind: str = "",
    point: str = "",
    include_archived: bool = False,
    points: str = "",
    images_only: bool = False,
):
    from tutoros.questions import list_questions
    return {"total": list_questions(ws.database, subject_id=subject_id, keyword=keyword, source_kind=source_kind,
                                    point_id=point, point_ids=points.split(",") if points else (),
                                    images_only=images_only, include_archived=include_archived, count_only=True)}


class ManualQuestion(BaseModel):
    subject_id: str = "english"
    slot_id: str | None = None
    version: str
    chapter: int
    block: int
    position: int
    fields: dict
    session_revision: int | None = None
    prep_revision: int | None = None


@router.post("/prep/papers/{ident}/manual-edit")
def manual_edit(ident: int, body: ManualQuestion, ws: Local):
    from tutoros.free_revision import save_manual_revision

    row = current(ws.database, ident, body.subject_id)
    if version_digest(row["result"]) != body.version:
        raise HTTPException(409, "原稿已变化，请重新打开。")
    return {
        "job_id": save_manual_revision(
            ws.database,
            ident,
            expected_result=row["result"], subject_id=body.subject_id, slot_id=body.slot_id,
            chapter_index=body.chapter,
            block_index=body.block,
            slot=body.position,
            values=body.fields,
            session_revision=body.session_revision,
            prep_revision=body.prep_revision,
        )
    }
