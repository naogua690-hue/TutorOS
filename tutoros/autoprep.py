"""一键备课流水线：生成 → 程序校验 → 自动修复 → 审题 →（可选）按审题意见修正。

只处理已代号化的 Prompt 与讲义 JSON；姓名还原仍由 prep.parse_and_restore_plan 在本机完成。
程序校验只证明结构和题量；审题结论来自模型，界面必须交给老师终审，不能当作已证明正确。
"""
from dataclasses import dataclass
import json
from typing import Callable

from tutoros.ai_task import AITaskError, REVIEW_SYSTEM, SEVERITIES, Review, parse_review, strip_fence
from tutoros.exam_standard import EXAM_STANDARD, NO_CUE_RULE
from tutoros.llm import DeepSeekClient, LLMError
from tutoros.prep import parse_and_restore_plan
from tutoros.vocabulary import align_plan_meanings

SYSTEM_PROMPT = ("你是浙江省初中英语（外研版新教材）资深备课教师。严格按用户给出的输出契约只返回一个 JSON 对象，"
                 "不要输出解释文字。知识讲解必须准确；不确定的内容注明“待老师核实”，不得编造教材内容、成绩或错词。"
                 + EXAM_STANDARD)
REVIEW_CHECKLIST = (
    "每道题的答案是否唯一且正确，解析是否与答案一致",
    "语法规则、词性、词形变化、音节拆分与助记是否准确",
    "原创语篇的人物、时间、数量、因果是否自洽，完形/阅读答案能否由原文支持",
    "选项是否存在两个都能成立或同义重复的情况",
    "学生卷（student_handout 的题干、标题、作业）是否泄露答案",
    "知识讲义的例句是否与正式练习重复或提前给出答案",
    "内容是否超出所给教材单元或老师指定范围，是否把推测说成教材官方内容",
    "中文表述是否通顺、适合初中生理解",
)


AutoPrepError = AITaskError


@dataclass
class AutoPrepResult:
    raw_json: str          # 代号版、已通过校验的 JSON 文本，可直接填入回填框
    restored: dict         # 已还原姓名的讲义，用于预览
    attempts: int
    review: Review | None
    tokens: int


def generate_plan(client: DeepSeekClient, prompt: str, alias_map: dict, duration: int, mode: str, *,
                  vocabulary=None, require_guide=False, max_repairs: int = 2,
                  on_progress: Callable[[str], None] | None = None,
                  start_messages: list[dict] | None = None) -> tuple[str, dict, int, int]:
    """返回（代号版JSON文本, 还原后讲义, 调用次数, token合计）。校验失败时把错误回传给模型修正。"""
    progress = on_progress or (lambda _: None)
    base = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
    messages = list(start_messages or base)
    tokens, last_text, last_error = 0, "", ""
    for attempt in range(1, max_repairs + 2):
        progress("正在生成讲义…" if attempt == 1 else f"第 {attempt - 1} 次自动修正：{last_error[:60]}")
        reply = client.chat(messages, purpose="prep_generate" if attempt == 1 else "prep_repair")
        tokens += reply.prompt_tokens + reply.completion_tokens
        last_text = strip_fence(reply.content)
        if reply.finish_reason == "length":
            last_error = "输出过长被截断"
            # 截断的JSON无法局部修补，从头生成并要求压缩篇幅。
            messages = base + [{"role": "user", "content": "上一次输出超过长度上限被截断。请压缩讲解、话术与解析的文字篇幅，"
                                                        "题量保持不变，务必输出完整、可解析的 JSON。"}]
            continue
        try:
            restored = parse_and_restore_plan(last_text, alias_map, duration, mode,
                                              vocabulary=vocabulary, require_knowledge_guide=require_guide)
        except ValueError as exc:
            last_error = str(exc)
            messages = messages + [
                {"role": "assistant", "content": last_text},
                {"role": "user", "content": "这份 JSON 没有通过程序校验，错误：" + last_error +
                 "\n请只修正这个问题（可能还有同类问题一并修正），其余内容保持不变，重新返回完整 JSON。"}]
            continue
        body = json.loads(last_text)
        align_plan_meanings(body, vocabulary)  # 回填框里也放已对齐词义的版本
        canonical = json.dumps(body, ensure_ascii=False, indent=2)
        return canonical, restored, attempt, tokens
    raise AutoPrepError(f"自动修正 {max_repairs} 次后仍未通过校验：{last_error}。可以再点一次生成，"
                        "或在下方回填框手动修改后保存。", last_text)


def review_plan(client: DeepSeekClient, plan_json: str, materials: dict) -> tuple[Review, int]:
    """审题：只发送代号版讲义和本课依据。失败不阻断，交由老师人工核对。"""
    prompt = ("请审查下面的初中英语备课讲义。逐项检查：\n" +
              "\n".join(f"{i}. {item}" for i, item in enumerate(REVIEW_CHECKLIST, 1)) +
              "\n\n返回 JSON：{\"summary\": \"一句话总体评价\", \"issues\": [{\"severity\": \"错误|存疑|建议\", "
              "\"location\": \"如 part3 语法填空第4空\", \"problem\": \"具体问题\", \"fix\": \"修改建议，含正确答案\"}]}。"
              "没有问题时 issues 为空数组。只报告真实问题，不要复述正确内容。\n\n## 本课依据\n" +
              json.dumps(materials, ensure_ascii=False, indent=2) + "\n\n## 待审讲义 JSON\n" + plan_json)
    try:
        reply = client.chat([{"role": "system", "content": REVIEW_SYSTEM + EXAM_STANDARD + NO_CUE_RULE}, {"role": "user", "content": prompt}],
                            purpose="prep_review", model=client.settings.review_model, temperature=0.1)
    except LLMError as exc:
        return Review("审题失败", note=str(exc) + " 讲义已生成，请人工逐题核对。"), 0
    if reply.finish_reason == "length":
        return Review("审题失败", note="审题输出被截断，请人工逐题核对。"), reply.prompt_tokens + reply.completion_tokens
    return parse_review(reply.content), reply.prompt_tokens + reply.completion_tokens


def run_auto_prep(client, prompt, alias_map, duration, mode, materials, *, vocabulary=None,
                  require_guide=False, review=True, on_progress=None) -> AutoPrepResult:
    raw, restored, attempts, tokens = generate_plan(client, prompt, alias_map, duration, mode, vocabulary=vocabulary,
                                                    require_guide=require_guide, on_progress=on_progress)
    result_review = None
    if review:
        (on_progress or (lambda _: None))("正在审题：检查答案、语法讲解和文章逻辑…")
        result_review, used = review_plan(client, raw, materials)
        tokens += used
    return AutoPrepResult(raw, restored, attempts, result_review, tokens)


def revise_with_review(client, prompt, plan_json, issues, alias_map, duration, mode, materials, *,
                       vocabulary=None, require_guide=False, on_progress=None) -> AutoPrepResult:
    """把审题指出的错误/存疑交回模型修正，再校验并重新审题。"""
    if not issues:
        raise AutoPrepError("没有需要修正的审题意见。", plan_json)
    feedback = "\n".join(f"- [{i['severity']}] {i['location']}：{i['problem']}" + (f"（建议：{i['fix']}）" if i["fix"] else "")
                         for i in issues)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt},
                {"role": "assistant", "content": plan_json},
                {"role": "user", "content": "审题员指出以下问题，请逐条核实：确实有误的修正，判断无误的保持原样。"
                 "保持题量、编号和其他内容不变，返回完整 JSON。\n" + feedback}]
    raw, restored, attempts, tokens = generate_plan(client, prompt, alias_map, duration, mode, vocabulary=vocabulary,
                                                    require_guide=require_guide, on_progress=on_progress,
                                                    start_messages=messages)
    (on_progress or (lambda _: None))("修正完成，重新审题…")
    new_review, used = review_plan(client, raw, materials)
    return AutoPrepResult(raw, restored, attempts, new_review, tokens + used)
