"""模型 JSON 调用、校验修复和审核的公共流程。"""
from dataclasses import dataclass, field
import json
import re

from tutoros.llm import LLMError

REVIEW_SYSTEM = ("你是严格的初中英语教研审题员。逐项检查备课讲义中的知识性错误和命题缺陷，只返回 JSON 对象。"
                 "宁可多报存疑，也不要漏报错误；没有把握的判断标为“存疑”而不是“错误”。")
SEVERITIES = ("错误", "存疑", "建议")


class AITaskError(Exception):
    """流水线失败；last_text 保留最后一次模型输出，方便老师手动修改。"""

    def __init__(self, message: str, last_text: str = "", reason: str = ""):
        super().__init__(message)
        self.last_text = last_text
        self.reason = reason


@dataclass
class Review:
    verdict: str
    issues: list[dict] = field(default_factory=list)
    note: str = ""

    @property
    def blocking(self) -> list[dict]:
        return [item for item in self.issues if item["severity"] in ("错误", "存疑")]

    def as_dict(self) -> dict:
        return {"verdict": self.verdict, "issues": self.issues, "note": self.note}


@dataclass
class TaskResult:
    data: object
    attempts: int
    tokens: int
    raw_text: str


def model_integer(value):
    """仅将完整整数字符串还原为数值，范围仍由各字段判断。"""
    if isinstance(value, str) and value.strip().isdecimal() and len(value.strip()) <= 6:
        return int(value)
    return value


def text_items(value):
    """模型单值与数组共用入口。保留短语、公式、答案内的标点和顺序。"""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise ValueError("需要文字或文字列表。")
    return [item.strip() if isinstance(item, str) else item for item in value]


def strip_fence(text: str) -> str:
    text = (text or "").strip().lstrip("﻿")
    fenced = re.fullmatch(r"```(?:json)?\s*\n?(.*?)\s*```", text, re.S | re.I)
    return fenced.group(1) if fenced else text


def json_object(text, *, object_pairs_hook=None, allow_card_list=False):
    """Accept JSON wrapped in fences or a provider's short explanatory text."""
    text = strip_fence(text)
    decoder = json.JSONDecoder(object_pairs_hook=object_pairs_hook)
    for mark in re.finditer(r"[\[{]" if allow_card_list else r"\{", text):
        try:
            value, _ = decoder.raw_decode(text, mark.start())
            return {"cards": value} if allow_card_list and isinstance(value, list) else value
        except json.JSONDecodeError:
            continue
    raise ValueError("没有返回完整的 JSON 对象。")


def question_payload(data):
    if not isinstance(data, dict):
        return {}, []
    payloads = [data, *(data[key] for key in ("data", "result") if isinstance(data.get(key), dict))]
    for payload in payloads:
        for key in ("questions", "items"):
            if isinstance(rows := payload.get(key), list) and rows:
                return {**data, **payload}, rows
    return data, []


# Protect single LaTeX slashes before decoding: JSON also accepts \f, \t, \b, \r and \n.
_SLASH = re.compile(r'\\\\|\\(?=(?:frac|begin|bar|beta|binom|boxed|big|times|theta|text|tan|to|triangle|rightarrow|right|rho|neq|ne|nu|notin|underline)\b|[^"\\/bfnrtu]|u(?![0-9a-fA-F]{4}))')


def generated_body(text):
    text = strip_fence(text)
    def protect(m):
        tail = text[m.start():]
        if re.match(r"\\[bfnrt]", tail) and not (
                re.match(r"\\(?:frac|begin|text|boxed|binom|bar)\s*\{", tail)
                or text[:m.start()].rsplit('"', 1)[-1].count('$') % 2
                or re.match(r"\\[a-z]+(?:\\[a-z]+|\{)", tail)):
            return m[0]
        return "\\\\"
    return _SLASH.sub(protect, text)


def question_body(text):
    body = generated_body(text)
    start = re.search(r'\{|\[(?=\s*[\[{\]"])', body)
    return body[start.start():] if start else body


def decode_body(body, *, object_pairs_hook=None):
    """Recover punctuation only outside quoted text, without inventing values."""
    decoder = json.JSONDecoder(object_pairs_hook=object_pairs_hook)
    try:
        return decoder.raw_decode(body)[0]
    except json.JSONDecodeError:
        body = re.sub(r'"(?:\\.|[^"\\])*"|([A-Za-z_]\w*)\s*(?=:)|,(?=\s*[\]}])',
                      lambda m: json.dumps(m[1]) if m[1] else m[0].removeprefix(","), body)
    for attempt in range(4):
        try:
            return decoder.raw_decode(body)[0]
        except json.JSONDecodeError as exc:
            pos = exc.pos
            if (attempt == 3 or exc.msg != "Expecting ',' delimiter" or
                    not re.match(r'"(?:[^"\\]|\\.)*"\s*:|\{', body[pos:]) or
                    not body[:pos].rstrip().endswith(('"', '}', ']'))):
                raise
            body = body[:pos] + "," + body[pos:]


def read_generated_json(text):
    """Recover a fenced or prefaced object and trailing commas outside strings."""
    return decode_body(question_body(text))


def run_json_task(client, *, purpose, messages, validate, max_repairs=2, model=None,
                  temperature=0.4, max_tokens=None, timeout=None, on_progress=None, reasoning=None,
                  repair_purpose=None, repair_message=None,
                  length_error="输出过长被截断，请精简文字后返回完整 JSON", failure_redactions=None,
                  compatible=False, object_pairs_hook=None) -> TaskResult:
    """on_progress(attempt, last_error) 在调用前触发；两个文案参数兼容旧入口。"""
    if getattr(client, "disable_json_retries", False) is True and not compatible:
        max_repairs = 0
    options = {"temperature": temperature}
    if compatible and getattr(client, "plain_json", False) is True:
        options["json_mode"] = False
    options.update((key, value) for key, value in
                   (("model", model), ("max_tokens", max_tokens), ("timeout", timeout),
                    ("reasoning", reasoning)) if value is not None)
    tokens, raw_text, failure = 0, "", None
    reason = ""
    for attempt in range(1, max_repairs + 2):
        last_error = str(failure or "")
        if on_progress is not None:
            on_progress(attempt, last_error)
        request_purpose = (repair_purpose or purpose) if attempt > 1 else purpose
        try:
            reply = client.chat(messages, purpose=request_purpose, **options)
        except LLMError as exc:
            if (not compatible or options.get("json_mode") is False
                    or getattr(exc, "http_status", None) not in (400, 422)):
                raise
            client.plain_json = True
            if attempt > max_repairs:
                raise
            failure = exc
            options["json_mode"] = False
            continue
        tokens += reply.prompt_tokens + reply.completion_tokens
        raw_text = reply.content
        try:
            if reply.finish_reason == "length":
                reason = "response_truncated"
                raise ValueError(length_error)
            reason = "invalid_json"
            if purpose in {"qgen_generate", "subject_paper_draft", "free_supply"}:
                parsed = decode_body(question_body(raw_text), object_pairs_hook=object_pairs_hook)
            elif compatible:
                parsed = json_object(raw_text, object_pairs_hook=object_pairs_hook,
                                     allow_card_list=purpose == "subject_knowledge_cards")
            else:
                parsed = json.loads(strip_fence(raw_text), object_pairs_hook=object_pairs_hook)
            reason = "invalid_structure"
            data = validate(parsed)
        except ValueError as exc:
            failure = exc
            last_error = str(exc)
            from tutoros.pack_audit import PackCall
            if isinstance(client, PackCall):
                client.reason({"stage": reason, "error": last_error})
            if failure_redactions is not None and callable(logger := getattr(client, "record_json_failure", None)):
                logger(request_purpose, reply, last_error, failure_redactions)
            if attempt > max_repairs:
                break
            request = (repair_message(last_error) if repair_message is not None else
                       f"没有通过程序校验：{last_error}。请修正后返回完整 JSON。")
            messages = [*messages, {"role": "assistant", "content": raw_text},
                        {"role": "user", "content": request}]
        else:
            return TaskResult(data, attempt, tokens, raw_text)
    if purpose in {"free_outline", "subject_paper_plan"}:
        stage = "章节计划未生成，尚未进入出题。"
        action = "可保留原要求重新生成，或分开填写各板块的题型和数量。"
    else:
        stage = "题目生成未完成。" if purpose in {"subject_paper_draft", "free_supply"} else "本次生成未完成。"
        action = ""
    if reason == "response_truncated":
        detail = "模型返回被截断。"
        action = "可将内容分成较小的部分生成。"
    elif reason == "invalid_json":
        detail = "模型没有返回完整的结构化数据。"
        action = "请重试本次生成。"
    else:
        detail = str(failure or "")
    attempts = f"已尝试自动修正 {max_repairs} 次。" if max_repairs else ""
    raise AITaskError(stage + detail + attempts + action, raw_text, reason) from failure


def parse_review(text: str) -> Review:
    try:
        data = json.loads(strip_fence(text))
    except json.JSONDecodeError:
        return Review("审题失败", note="审题结果无法解析，请人工逐题核对。")
    if not isinstance(data, dict):
        return Review("审题失败", note="审题结果格式异常，请人工逐题核对。")
    issues = []
    for item in data.get("issues") or []:
        if not isinstance(item, dict):
            continue
        severity = item.get("severity") if item.get("severity") in SEVERITIES else "存疑"
        problem = str(item.get("problem") or "").strip()
        if problem:
            issues.append({"severity": severity, "location": str(item.get("location") or "未注明位置").strip()[:200],
                           "problem": problem[:2000], "fix": str(item.get("fix") or "").strip()[:2000]})
    issues = issues[:50]
    verdict = "存疑" if any(i["severity"] in ("错误", "存疑") for i in issues) else "通过"
    return Review(verdict, issues, str(data.get("summary") or "").strip()[:1000])


def run_review(client, *, purpose, prompt, model=None, system=REVIEW_SYSTEM) -> Review:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    try:
        reply = client.chat(messages, purpose=purpose, model=model, temperature=0.1)
    except LLMError as exc:
        return Review("审题失败", note=str(exc) + " 请人工核对。")
    try:
        return parse_review(reply.content)
    except TypeError:
        return Review("审题失败", note="审题结果格式异常，请人工逐题核对。")
