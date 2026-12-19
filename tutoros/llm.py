"""OpenAI 兼容模型调用：读取本机密钥、发送请求、记录用量。

密钥来自本机加密设置、环境变量或 .streamlit/secrets.toml，不写入数据库、日志或响应。
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
from http.client import HTTPException, IncompleteRead
import os
from pathlib import Path
import re
import socket
from time import monotonic
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-v4-flash"
PRO_MODEL = "deepseek-v4-pro"
VISION_PURPOSES = frozenset({"vision_test", "exam_scan", "import_ocr", "subject_library_vision"})
DEFAULT_MAX_TOKENS = 8192
DEFAULT_TIMEOUT = 300


class LLMError(Exception):
    """面向老师的中文错误；不包含密钥或学生正文。"""


@dataclass(frozen=True)
class LLMSettings:
    api_key: str
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    review_model: str = DEFAULT_MODEL
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout: int = DEFAULT_TIMEOUT
    provider: str = "DeepSeek"
    use_vision_model: bool = False

    @property
    def masked_key(self) -> str:
        return ("…" + self.api_key[-4:]) if len(self.api_key) >= 8 else "已设置"


@dataclass(frozen=True)
class LLMReply:
    content: str
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    usage_known: bool = True
    request_number: int | None = None
    served_model: str | None = None
    total_tokens: int | None = None


def is_flash(model):
    return bool(model and "flash" in model.casefold() and model.casefold().startswith("deepseek"))


def _cap_max_tokens(provider: str, model: str, requested: int) -> int:
    name = (model or "").casefold()
    if name == "deepseek-chat" or (name.startswith("deepseek-v3") and "reasoner" not in name):
        cap = 8192
    elif is_flash(model) or "reasoner" in name:
        cap = 16384
    elif model == PRO_MODEL or provider in {"Gemini", "OpenAI", "Qwen", "Kimi", "Ark"} or name.startswith(
            ("gemini-", "gpt-", "qwen3", "kimi-")):
        cap = 32768
    else:
        cap = 16384
    return max(256, min(int(requested or DEFAULT_MAX_TOKENS), cap))


def models_for_request(settings, purpose, model=None):
    """Resolve before reserving a call so the root ledger names the actual request."""
    if settings.use_vision_model and purpose in VISION_PURPOSES:
        return settings.model
    selected = (model or settings.model).strip()
    if settings.provider != "DeepSeek":
        return settings.model if selected.startswith("deepseek-") else selected
    return selected


def load_settings(root: Path, db_path=None, *, slot="text") -> LLMSettings | None:
    """优先读取加密的本机配置，否则使用原有 DeepSeek 环境变量或 secrets.toml。"""
    if db_path is not None:
        from tutoros.local_api import read_credentials
        if local := read_credentials(db_path, slot):
            return local
        from tutoros.runtime_database import sandbox_mode
        if sandbox_mode():
            return None
    section = {}
    path = Path(root) / ".streamlit" / "secrets.toml"
    if path.exists():
        try:
            with path.open("rb") as handle:
                section = tomllib.load(handle).get("deepseek", {}) or {}
        except (tomllib.TOMLDecodeError, OSError):
            raise LLMError("配置文件 .streamlit/secrets.toml 格式有误，请对照 secrets.toml.example 检查引号和等号。") from None
    key = (os.environ.get("DEEPSEEK_API_KEY") or section.get("api_key") or "").strip()
    if not key or key.startswith("在这里"):
        return None
    try:
        max_tokens = int(section.get("max_tokens", DEFAULT_MAX_TOKENS))
        timeout = int(section.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        raise LLMError("max_tokens 和 timeout 应填写整数。") from None
    model = str(section.get("model") or DEFAULT_MODEL)
    return LLMSettings(api_key=key, base_url=str(section.get("base_url") or DEFAULT_BASE_URL).rstrip("/"),
                       model=model, review_model=str(section.get("review_model") or model),
                       max_tokens=max(256, min(max_tokens, 65536)), timeout=max(30, min(timeout, 1800)))


def misnamed_secret_files(root: Path) -> list[str]:
    """找出改名出错的配置文件（如 secrets.toml.txt），帮助零基础用户排查“已填写却未识别”。"""
    folder = Path(root) / ".streamlit"
    if not folder.is_dir():
        return []
    return sorted(f.name for f in folder.iterdir()
                  if f.is_file() and "ecret" in f.name.lower() and f.name not in ("secrets.toml", "secrets.toml.example"))


class DeepSeekClient:
    def __init__(self, settings: LLMSettings, usage_log: Path | None = None, *, failure_log_dir: Path | None = None):
        self.settings = settings
        self.open_request = None
        self.usage_log = usage_log
        self.minimum_request_timeout = 0
        self.before_request = None
        self.exam_budget = None
        self.slot_swap_usage = {}
        self.failure_log_dir = failure_log_dir

    def chat(self, messages: list[dict], *, purpose: str, json_mode: bool = True,
             model: str | None = None, max_tokens: int | None = None, temperature: float = 0.4,
             timeout: int | None = None, reasoning: bool | None = None) -> LLMReply:
        from tutoros.job_progress import check_cancelled
        check_cancelled()
        requested_max = max_tokens or self.settings.max_tokens
        provider = self.settings.provider
        model_name = models_for_request(self.settings, purpose, model)
        effective_max = _cap_max_tokens(provider, model_name, requested_max)
        payload = {"model": model_name, "messages": messages, "stream": False,
                   "max_tokens": effective_max, "temperature": temperature}
        if urllib.parse.urlsplit(self.settings.base_url).hostname == "api.deepseek.com":
            if is_flash(payload["model"]):
                use_reasoning = bool(reasoning)
                payload["thinking"] = {"type": "enabled" if use_reasoning else "disabled"}
                if use_reasoning:
                    payload["reasoning_effort"] = "low"
            if payload["model"] == PRO_MODEL:
                use_reasoning = reasoning if reasoning is not None else (
                    "blind" in purpose or purpose in {"qgen_verify", "qgen_recheck_reported", "bank_audit",
                                                     "exam_study", "exam_action_review", "free_writing_draft"}
                )
                payload["thinking"] = {"type": "enabled" if use_reasoning else "disabled"}
                if use_reasoning:
                    payload["reasoning_effort"] = "low"
        if provider == "Qwen" and payload["model"].startswith(("qwen3.", "qwen3-vl-")):
            payload["enable_thinking"] = False
        if provider == "Ark" or (provider == "Kimi" and payload["model"] == "kimi-k2.5"):
            payload["thinking"] = {"type": "disabled"}
        if provider == "Kimi" and payload["model"] == "kimi-k2.5":
            payload["temperature"] = 0.6
        if provider == "OpenAI" and payload["model"].startswith("gpt-6"):
            payload["max_completion_tokens"] = payload.pop("max_tokens")
            payload.pop("temperature")
            payload["reasoning_effort"] = "none" if payload["model"] == "gpt-6-luna" and not reasoning else "low"
        if provider == "Gemini" and purpose in {"connection_test", "vision_test"}:
            payload["reasoning_effort"] = "low"
        if json_mode:
            if purpose.startswith("free_") and not any("json" in str(m["content"]).casefold() for m in messages):
                payload["messages"] = [{"role": "system", "content": "只返回 JSON 对象。"}, *messages]
            payload["response_format"] = {"type": "json_object"}
        request = urllib.request.Request(
            self.settings.base_url + "/chat/completions", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.settings.api_key}, method="POST")
        if self.before_request is not None:
            self.before_request()
        receipt = self.exam_budget.reserve(purpose, payload["model"]) if self.exam_budget else {}
        tracked_swap = self.slot_swap_usage if purpose == "free_slot_swap" else {}
        started = monotonic()
        reply = None
        try:
            reply = self._send(request, max(self.minimum_request_timeout, timeout or self.settings.timeout))
        except LLMError as exc:
            if effective_max > 8192 and ("max_tokens" in str(exc) or "未接受请求" in str(exc)):
                fallback_payload = {**payload}
                if "max_completion_tokens" in fallback_payload:
                    fallback_payload["max_completion_tokens"] = 8192
                else:
                    fallback_payload["max_tokens"] = 8192
                fallback_req = urllib.request.Request(
                    self.settings.base_url + "/chat/completions",
                    data=json.dumps(fallback_payload, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.settings.api_key},
                    method="POST")
                try:
                    reply = self._send(fallback_req, max(self.minimum_request_timeout, timeout or self.settings.timeout))
                    effective_max = 8192
                except LLMError as retry_exc:
                    exc = retry_exc
                    reply = None
            if reply is None:
                elapsed = round((monotonic() - started) * 1000)
                if receipt:
                    self.exam_budget.finish(receipt, outcome="failed", duration_ms=elapsed)
                if receipt or tracked_swap or purpose.startswith("parent_feedback_"):
                    self._record(purpose, payload["model"], None,
                                 receipt={**receipt, **tracked_swap, "error": str(exc), "duration_ms": elapsed})
                raise
        if receipt:
            receipt["served_model"] = reply.served_model
            receipt["total_tokens"] = reply.total_tokens
            receipt["duration_ms"] = round((monotonic() - started) * 1000)
            self.exam_budget.finish(receipt, outcome=reply.finish_reason or "received",
                                    duration_ms=receipt["duration_ms"], prompt_tokens=reply.prompt_tokens if reply.usage_known else None,
                                    completion_tokens=reply.completion_tokens if reply.usage_known else None)
        from tutoros.exam_standard import ASSESSMENT_STANDARD_ID

        standard = ASSESSMENT_STANDARD_ID if any(ASSESSMENT_STANDARD_ID in m["content"] for m in messages) else None
        usage = receipt or ({"duration_ms": round((monotonic() - started) * 1000),
                             "max_tokens": max_tokens or self.settings.max_tokens, "finish_reason": reply.finish_reason, **tracked_swap}
                            if tracked_swap or purpose.startswith("parent_feedback_") else {})
        self._record(purpose, payload["model"], reply, assessment_standard=standard, receipt=usage)
        check_cancelled()
        return replace(reply, request_number=receipt["request_number"]) if receipt else reply

    def record_json_failure(self, purpose, reply, error, redactions):
        if self.failure_log_dir is None:
            return
        mapping = {**redactions, self.settings.api_key: "[凭据已移除]"}

        def redact(text):
            for value in sorted(mapping, key=len, reverse=True):
                if value:
                    text = text.replace(value, mapping[value])
                    text = text.replace(json.dumps(value)[1:-1], mapping[value])
            text = re.sub(r"(?i)\b(?:Bearer\s+|sk-)[A-Za-z0-9._-]{12,}", "[凭据已移除]", text)
            text = re.sub(r"(?<!\d)(?:1[3-9]\d{9}|\d{17}[0-9Xx])(?!\d)", "[号码已移除]", text)
            return re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[邮箱已移除]", text)

        now = datetime.now(timezone.utc)
        budget = self.exam_budget
        entry = {"time": now.isoformat(), "purpose": purpose,
                 "root_job_id": budget.root if budget else None, "job_id": budget.job_id if budget else None,
                 "request_number": reply.request_number, "error": redact(error), "response": redact(reply.content)}
        try:
            self.failure_log_dir.mkdir(parents=True, exist_ok=True)
            path = self.failure_log_dir / f"{now:%Y%m%dT%H%M%S}-{entry['job_id']}-{uuid4().hex[:10]}.json"
            path.write_text(json.dumps(entry, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _send(self, request, timeout):
        from tutoros.pack_audit import capture_http
        try:
            opener = self.open_request or urllib.request.urlopen
            with opener(request, timeout=timeout) as response:
                body = response.read()
                capture_http(body)
                data = json.loads(body.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            from tutoros.pack_audit import capture_http_error
            capture_http_error(exc)
            error = LLMError(_http_message(exc.code, self.settings.provider))
            error.http_status = exc.code
            raise error from None
        except IncompleteRead as exc:
            capture_http(exc.partial)
            raise LLMError("服务商响应传输中断。") from None
        except (TimeoutError, socket.timeout):
            raise LLMError(f"{self.settings.provider} 超过 {timeout} 秒没有返回，请稍后重试。") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise LLMError(f"{self.settings.provider} 返回内容无法识别，请稍后重试。") from None
        except (urllib.error.URLError, ConnectionError, HTTPException, ValueError):
            raise LLMError(f"无法连接 {self.settings.provider}，请检查网络和接口地址。") from None
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"] or ""
            if not isinstance(content, str):
                raise TypeError
            usage = data.get("usage") or {}
            reply = LLMReply(content, choice.get("finish_reason") or "", int(usage.get("prompt_tokens", 0)),
                             int(usage.get("completion_tokens", 0)),
                             "prompt_tokens" in usage and "completion_tokens" in usage,
                             total_tokens=usage.get("total_tokens"),
                             served_model=data.get("model") if isinstance(data.get("model"), str) else None)
        except (KeyError, IndexError, TypeError, ValueError):
            raise LLMError(f"{self.settings.provider} 返回结构异常，请稍后重试。") from None
        return reply

    def _record(self, purpose: str, model: str, reply: LLMReply | None, *, assessment_standard=None, receipt=None) -> None:
        # 只记录用途和用量，不记录 Prompt 或回复正文。
        if not self.usage_log:
            return
        try:
            self.usage_log.parent.mkdir(parents=True, exist_ok=True)
            with self.usage_log.open("a", encoding="utf-8") as handle:
                event = {**(receipt or {}), "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         "purpose": purpose, "model": model}
                if reply is not None and reply.usage_known:
                    event.update(prompt_tokens=reply.prompt_tokens, completion_tokens=reply.completion_tokens)
                if reply is not None and type(reply.total_tokens) is int and reply.total_tokens >= 0:
                    event["total_tokens"] = reply.total_tokens
                if reply is not None and reply.served_model:
                    event["served_model"] = reply.served_model
                if assessment_standard:
                    event["assessment_standard"] = assessment_standard
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass


def _http_message(code: int, provider: str = "DeepSeek") -> str:
    return {
        400: f"{provider} 未接受请求，请核对所选模型。",
        401: f"{provider} 密钥无效，请在系统设置重新测试连接。",
        402: f"{provider} 账户余额不足，请核对服务商账户。",
        403: f"{provider} 拒绝访问，请核对模型权限、余额和免费额度。",
        404: f"{provider} 未找到接口或模型，请核对模型名称和接口地址。",
        422: "请求参数不被接受，请核对模型名称和 max_tokens。",
        429: "请求太频繁，请稍等一分钟再试。",
    }.get(code, f"{provider} 服务暂时繁忙，请稍后重试。" if code >= 500 else f"{provider} 返回错误代码 {code}。")


def usage_summary(usage_log: Path, month: str | None = None) -> dict:
    """按月汇总调用次数和 token；month 形如 2026-11，默认当月（UTC）。"""
    month = month if month is not None else datetime.now(timezone.utc).strftime("%Y-%m")
    total = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    try:
        lines = usage_log.read_text(encoding="utf-8").splitlines()
    except OSError:
        return total
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("outcome") != "flash_rejected" and str(row.get("time", "")).startswith(month):
            total["calls"] += 1
            prompt = int(row.get("prompt_tokens", 0))
            completion = int(row.get("completion_tokens", 0))
            reported = row.get("total_tokens")
            total["prompt_tokens"] += prompt
            total["completion_tokens"] += completion
            total["total_tokens"] += reported if type(reported) is int and reported >= 0 else prompt + completion
    return total
