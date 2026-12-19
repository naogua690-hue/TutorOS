"""Read the configured publisher's static catalog; import through the v2 pack validator."""
from hashlib import sha256
import json
import os
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from tutoros.api.workspace import Local
from tutoros.subject_packs import MAX_PACK_BYTES, import_pack, validate_pack

router = APIRouter(tags=["packs", "system"])


class CatalogEntry(BaseModel):
    id: str
    name: str
    subject: str
    region: str
    version: str
    tier: Literal["free", "code_gated"]
    download_url: str
    sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    size_bytes: int = Field(gt=0, le=MAX_PACK_BYTES)


class Release(BaseModel):
    version: str
    min_runtime_version: str
    requires_full_package: bool
    patch_url: str
    patch_sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    changelog: list[str]


def publisher():
    base = os.environ.get("TUTOROS_CLOUD_BASE", "https://sync.lifereward.uk/tutoros").rstrip("/")
    if not base:
        raise HTTPException(503, "尚未配置发布服务器。")
    parsed = urlsplit(base)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("发布服务器需要 HTTPS 目录地址。")
    return base + "/"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(relative, limit):
    base = publisher()
    target = urljoin(base, relative)
    actual, trusted = urlsplit(target), urlsplit(base)
    if actual.scheme != "https" or actual.netloc != trusted.netloc or actual.fragment:
        raise ValueError("下载地址须属于已配置的发布服务器。")
    try:
        request = Request(target, headers={"User-Agent": "Mozilla/5.0 TutorOS/3.0",
                                          "Accept": "application/json, application/zip;q=0.9, */*;q=0.5"})
        with build_opener(NoRedirect()).open(request, timeout=3) as response:
            data = response.read(limit + 1)
    except HTTPError as exc:
        if exc.code == 403:
            raise HTTPException(503, "发布服务器拒绝访问。可先使用官方内置包，或导入本地 ZIP。") from exc
        if exc.code == 404:
            raise HTTPException(404, "服务器尚未发布该清单或文件。") from exc
        raise HTTPException(503, "发布服务器暂时无法提供这个文件。") from exc
    except (URLError, OSError) as exc:
        raise HTTPException(503, "暂时无法连接发布服务器，请稍后再试。") from exc
    if len(data) > limit:
        raise ValueError("下载文件超过允许的大小。")
    return data


def read_manifest(filename):
    try:
        return json.loads(fetch(filename, 1024 * 1024))
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("云端清单格式无效。") from None


@router.get("/packs/catalog")
def catalog(ws: Local):
    try:
        raw = read_manifest("packs-index.json")
    except HTTPException as exc:
        return {"status": "unavailable", "packs": [],
                "message": "在线目录暂时不可用。可启用官方包、用 AI 生成或导入本地 ZIP。",
                "reason": "unpublished" if exc.status_code == 404 else "unreachable"}
    entries = raw.get("packs") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        raise ValueError("云端学科包目录格式无效。")
    try:
        result = [CatalogEntry.model_validate(entry) for entry in entries]
    except ValidationError:
        raise ValueError("云端学科包条目格式无效。") from None
    if len({(p.id, p.version) for p in result}) != len(result):
        raise ValueError("云端目录含重复的学科包版本。")
    return result


@router.post("/packs/catalog/{pack_id}/{version}/install")
def install(pack_id: str, version: str, ws: Local):
    available = catalog(ws)
    if isinstance(available, dict):
        raise HTTPException(503, available["message"])
    entry = next((p for p in available if (p.id, p.version) == (pack_id, version)), None)
    if entry is None:
        raise HTTPException(404, "云端目录中没有这个版本。")
    if entry.tier == "code_gated":
        raise HTTPException(403, "这个精选包需要兑换码，兑换服务尚未开通。")
    data = fetch(entry.download_url, entry.size_bytes)
    if len(data) != entry.size_bytes or sha256(data).hexdigest() != entry.sha256.lower():
        raise ValueError("下载内容与云端清单不一致，请重新下载。")
    manifest = validate_pack(data).manifest
    if (manifest["id"], manifest["version"]) != (entry.id, entry.version):
        raise ValueError("安装包编号或版本与目录不一致。")
    subject, created = import_pack(ws.database, data)
    return {"subject_id": subject, "created": created}


@router.get("/system/release")
def release(ws: Local):
    try:
        return Release.model_validate(read_manifest("latest.json"))
    except ValidationError:
        raise ValueError("云端更新清单格式无效。") from None
