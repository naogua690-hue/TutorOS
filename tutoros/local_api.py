"""API credentials scoped to one local TutorOS database and Windows account."""
import ctypes as c
from contextlib import closing
from ctypes import wintypes as w
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import json
from dataclasses import replace
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import urlsplit

from tutoros import database
from tutoros.llm import LLMError, LLMSettings, PRO_MODEL
from tutoros.portable_update import backup_scope
from tutoros.runtime_database import isolated_database


def _preset(name, base_url, catalog, key_url, models):
    return {
        "name": name, "base_url": base_url, "catalog": catalog, "key_url": key_url,
        "models": [
            {"id": ident, "name": label, "use": purpose, "vision": vision}
            for ident, label, purpose, vision in models
        ],
    }


PROVIDERS = {
    "Qwen": _preset(
        "通义千问（阿里云百炼）", "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://help.aliyun.com/zh/model-studio/models",
        "https://help.aliyun.com/zh/model-studio/get-api-key",
        [
            ("qwen3.6-plus", "千问 3.6 Plus", "试卷识图、长文与备课", True),
            ("qwen3-vl-plus", "千问 VL Plus", "试卷、截图与图表识别", True),
            ("qwen-plus", "千问 Plus", "日常备课与文本分析", False),
        ],
    ),
    "Ark": _preset(
        "火山方舟（豆包）", "https://ark.cn-beijing.volces.com/api/v3",
        "https://console.volcengine.com/ark/region:cn-beijing/docs/model-list",
        "https://console.volcengine.com/ark/region:cn-beijing/apiKey",
        [
            ("doubao-seed-2-0-lite-260428", "豆包 Seed 2.0 Lite", "试卷识图与日常备课", True),
            ("doubao-seed-2-1-pro-260915", "豆包 Seed 2.1 Pro", "复杂图表与题目分析", True),
        ],
    ),
    "DeepSeek": _preset(
        "DeepSeek", "https://api.deepseek.com",
        "https://api-docs.deepseek.com/zh-cn/quick_start/pricing",
        "https://platform.deepseek.com/api_keys",
        [
            (PRO_MODEL, "DeepSeek V4 Pro", "理科推理强，适合复杂题目", False),
            ("deepseek-v4-flash", "DeepSeek V4 Flash", "日常练习和普通组卷", False),
        ],
    ),
    "Kimi": _preset(
        "Kimi（月之暗面）", "https://api.moonshot.cn/v1",
        "https://platform.kimi.com/docs", "https://platform.kimi.com/console/api-keys",
        [
            ("kimi-k2.5", "Kimi K2.5", "长文、试卷识图与分析", True),
            ("moonshot-v1-128k", "Moonshot V1 128K", "长篇阅读和材料整理", False),
        ],
    ),
    "OpenAI": _preset(
        "OpenAI", "https://api.openai.com/v1",
        "https://developers.openai.com/api/docs/models", "https://platform.openai.com/api-keys",
        [
            ("gpt-6-luna", "GPT-6 Luna", "日常备课与试卷识图", True),
            ("gpt-6.2-sol", "GPT-6.2 Sol", "复杂题目与图文分析", True),
        ],
    ),
    "Gemini": _preset(
        "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai",
        "https://aistudio.google.com/docs/models", "https://aistudio.google.com/apikey",
        [
            ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite", "日常备课与试卷识图", True),
            ("gemini-4-hydrogen", "Gemini 4 Hydrogen", "复杂图文与题目分析", True),
        ],
    ),
    "Custom": _preset("自定义兼容接口", "", "", "", []),
}
DEFAULT_PROVIDER = "Qwen"


def normalize_base_url(value):
    url = value.strip().rstrip("/").removesuffix("/chat/completions")
    try:
        parts = urlsplit(url)
        parts.port  # Validate an explicitly supplied port.
        if (parts.scheme in {"http", "https"} and parts.hostname and not
                (parts.username is not None or parts.query or parts.fragment
                 or any(ch.isspace() for ch in url))):
            return url.rstrip("/")
    except ValueError:
        pass
    raise ValueError("请填写有效的接口地址（以 https:// 或 http:// 开头）。")


def provider_settings(provider, key, model=None, *, base_url=""):
    if provider not in PROVIDERS or not isinstance(key, str) or not key.strip():
        raise LLMError("请选择服务商并填写 API Key。")
    key = key.strip()
    if any(not 33 <= ord(ch) <= 126 for ch in key):
        raise ValueError("API Key 格式有误，请复制完整的密钥。")
    preset = PROVIDERS[provider]
    url = normalize_base_url(base_url) if provider == "Custom" else preset["base_url"]
    if model is None:  # Preserve the model used by the historical one-key entry.
        model = {"DeepSeek": PRO_MODEL, "OpenAI": "gpt-4.1-mini"}.get(provider)
    model = (model or (preset["models"][0]["id"] if preset["models"] else "")).strip()
    if not model:
        raise ValueError("请填写模型名称。")
    return LLMSettings(key, base_url=url, model=model,
                       review_model=PRO_MODEL if provider == "DeepSeek" else model,
                       provider=provider)


def supports_vision(settings):
    if settings.provider == "DeepSeek" and urlsplit(settings.base_url).hostname != "api.deepseek.com":
        return None
    for model in PROVIDERS[settings.provider]["models"]:
        if model["id"] == settings.model:
            return model["vision"]
    return False if settings.provider == "DeepSeek" else None


def require_vision(settings):
    if supports_vision(settings) is False:
        raise ValueError("当前模型不支持识图。请在 API 设置中为「试卷识图与解析」选择支持图片的模型。")


@dataclass(frozen=True)
class APIConfiguration:
    text: LLMSettings
    vision: LLMSettings | None = None

    def for_slot(self, slot):
        return (self.vision or self.text) if slot == "vision" else self.text


def credential_path(db_path):
    path = Path(db_path).resolve()
    return path.with_name(path.name + ".api.dpapi")


def _protect(data, *, decrypt=False):
    if os.name != "nt":
        raise LLMError("当前系统请使用本机环境变量配置服务商密钥。")

    class Blob(c.Structure):
        _fields_ = [("size", w.DWORD), ("data", c.POINTER(c.c_ubyte))]

    buffer = (c.c_ubyte * len(data)).from_buffer_copy(data)
    source = Blob(len(data), buffer)
    destination = Blob()
    crypt = c.WinDLL("crypt32", use_last_error=True)
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = (c.POINTER(Blob), c.c_void_p, c.c_void_p, c.c_void_p, c.c_void_p,
                         w.DWORD, c.POINTER(Blob))
    function.restype = w.BOOL
    if not function(c.byref(source), None, None, None, None, 1, c.byref(destination)):
        raise LLMError("Windows 无法读取或保存本机密钥，请重新测试连接。")
    try:
        return c.string_at(destination.data, destination.size)
    finally:
        free = c.WinDLL("kernel32").LocalFree
        free.argtypes = (c.c_void_p,)
        free.restype = c.c_void_p
        free(destination.data)


def read_configuration(db_path):
    try:
        content = credential_path(db_path).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise LLMError("无法读取此工作区的本机密钥。") from None
    try:
        record = json.loads(_protect(content, decrypt=True))
        if not isinstance(record, dict):
            raise ValueError
        if record.get("version") == 2:
            return APIConfiguration(
                LLMSettings(**record["text"]),
                LLMSettings(**record["vision"]) if record["vision"] else None,
            )
        return APIConfiguration(provider_settings(record["provider"], record["key"], model=record.get("model"), base_url=record.get("base_url","")))
    except (ValueError, TypeError, KeyError):
        raise LLMError("本机密钥格式无效，请重新测试连接。") from None


def read_credentials(db_path, slot="text"):
    config = read_configuration(db_path)
    return config.for_slot(slot) if config else None


def save_configuration(db_path, config):
    _write_credentials(db_path, {
        "version": 2,
        "text": asdict(config.text),
        "vision": asdict(config.vision) if config.vision else None,
    })


def save_credentials(db_path, settings):
    current = read_configuration(db_path)
    if current and (current.vision or current.text.use_vision_model):
        save_configuration(db_path, APIConfiguration(
            replace(settings, use_vision_model=True), current.vision,
        ))
    else:
        _write_credentials(db_path, {"provider": settings.provider, "key": settings.api_key})


def _write_credentials(db_path, record):
    path = credential_path(db_path)
    content = _protect(json.dumps(record).encode())
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=path.name, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(content)
        temp.replace(path)
    except OSError:
        raise LLMError("无法保存此工作区的本机密钥。") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def snapshot_path(db_path, filename):
    folder = database.backup_directory(db_path)
    path = folder / filename
    if (any(char in filename for char in "/\\:") or path.parent != folder
            or path.suffix != ".sqlite3" or path.is_symlink()
            or not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("请选择当前工作区中的数据库备份。")
    scope = backup_scope(db_path)
    if ((filename.startswith("daily-") and not filename.startswith(f"daily-{scope}-"))
            or (filename.startswith("web-migration-") and not filename.startswith(f"web-migration-{scope}-"))):
        raise ValueError("这份备份属于另一个工作区。")
    return path


def list_snapshots(db_path):
    snapshots = []
    for path in database.backup_directory(db_path).glob("*.sqlite3"):
        try:
            info = snapshot_path(db_path, path.name).stat()
        except (ValueError, FileNotFoundError):
            continue
        kind = next((kind for prefix, kind in (
            ("daily-", "daily"), ("before-restore-", "before_restore"),
            ("before-update-", "before_update"), ("manual-", "manual"),
            ("web-migration-", "before_migration"), ("before-v", "before_migration"),
        ) if path.name.startswith(prefix)), "other")
        snapshots.append({"filename": path.name, "bytes": info.st_size, "kind": kind,
                          "modified_at": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()})
    return sorted(snapshots, key=lambda row: (row["modified_at"], row["filename"]), reverse=True)


def require_idle_database(db_path):
    with database.connection(db_path) as conn:
        if conn.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
            raise ValueError("请等后台任务结束后再操作。")


def replace_database(db_path, replacement):
    # SQLite commits all pages in one transaction and coordinates open connections and WAL.
    with closing(sqlite3.connect(replacement.as_uri() + "?mode=ro", uri=True)) as source, closing(
            sqlite3.connect(db_path, timeout=10)) as destination:
        source.backup(destination)


def restore_snapshot(db_path, filename):
    db_path = isolated_database(db_path)
    source = snapshot_path(db_path, filename)
    with TemporaryDirectory(prefix="restore-", dir=source.parent) as folder:
        staged = Path(folder) / "incoming.sqlite3"
        try:
            shutil.copyfile(source, staged)
            database.verify_backup(staged, folder)
        except sqlite3.DatabaseError:
            raise ValueError("这份数据库备份已损坏，无法恢复。") from None
        database._initialize_database(staged)
        with database.connection(staged) as conn:
            conn.execute("""UPDATE jobs SET status='failed', error='备份中的任务未结束，请重新发起。'
                            WHERE status IN ('queued','running')""")
            conn.execute("DELETE FROM worker_state")
        require_idle_database(db_path)
        protection = database.backup_database(db_path, prefix="before-restore")
        journal = db_path.with_name(db_path.name + ".progress")
        history = protection.with_suffix(".progress")
        if journal.exists():
            journal.rename(history)
        try:
            replace_database(db_path, staged)
        except BaseException:
            if history.exists():
                history.rename(journal)
            raise
        return protection.name


def reset_sandbox(db_path):
    db_path = isolated_database(db_path)
    require_idle_database(db_path)
    with TemporaryDirectory(prefix="blank-", dir=db_path.parent) as folder:
        staged = Path(folder) / "blank.sqlite3"
        database._initialize_database(staged)
        credential = credential_path(db_path)
        journal = db_path.with_name(db_path.name + ".progress")
        moved = []
        try:
            for current in (credential, journal):
                if current.exists() or current.is_symlink():
                    held = Path(folder) / current.name
                    current.rename(held)
                    moved.append((held, current))
            replace_database(db_path, staged)
        except BaseException:
            for held, current in reversed(moved):
                held.rename(current)
            raise
