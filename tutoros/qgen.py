"""AI 原创出题与盲解验证。

出题依据当前学科考点；已有确认讲解时优先使用。
验证：让不同的模型在看不到答案的情况下独立做题，答案全部一致才升为“AI盲解一致”，否则标为“存疑”。
开放题（任务型、写作）没法盲解，一律留在“未验证”，必须老师过目。
"""
import json
import re
from typing import Callable
from uuid import uuid4

from tutoros.ai_task import AITaskError, run_json_task
from tutoros.exam_standard import ASSESSMENT_STANDARD_ID, BLIND_STANDARD, bank_item_problems, no_cue_group
from tutoros.knowledge import dropped_rule, get_card, get_module
from tutoros.llm import DeepSeekClient, LLMError
from backend.app.services.subject_specs import programmatic_checks
from tutoros.subject_rules import estimate, read_rules, prompt as rule_prompt, normalize_option
from tutoros.question_checks import check_card_fields
from tutoros.prompts.objective_review import checked_alternative, countercheck_prompt, rendered_objective_surface
from tutoros.prompts.qgen import SYSTEM, generation_prompt as build_generation_prompt, solve_prompt
from tutoros.questions import (OPEN_TYPES, ambiguity_review, blank_count, get_question, list_questions,
                               near_duplicate, norm_option, normalize, save_material, save_questions, set_trust,
                               unresolved_alternatives, validate_question)
from tutoros.students import timestamp
from tutoros.teaching_methods import skill_prompt, stage_context

GEN_TYPES = ("choice", "fill")
SOLVABLE = ("choice", "fill", "cloze", "reading")
SOLVE_BATCH = 12


class CardNotConfirmedError(ValueError):
    pass


def _section_for(card_body: dict, point_id: str) -> dict | None:
    return next((s for s in card_body["sections"] if s["point_id"] == point_id), None)


def generation_prompt(module: dict, point_id: str, section: dict, count: int, qtypes: tuple, existing: list[str]) -> str:
    return build_generation_prompt(module, point_id, section, count, qtypes, existing, dropped=dropped_rule())


def generate_for_point(db_path, client: DeepSeekClient, point_id: str, *, count: int = 10, qtypes: tuple = GEN_TYPES,
                       on_progress: Callable[[str], None] | None = None, max_repairs: int = 1, subject_id="english",
                       stage="初中", topic="", dedup=None, point_plan: list[tuple[str, str]] | None = None) -> dict:
    """按当前学科的考点出题。已确认讲解卡可提供额外依据。"""
    progress = on_progress or (lambda _: None)
    allowed = GEN_TYPES if subject_id == "english" else (*GEN_TYPES, "solution")
    if not 1 <= count <= 20 or not qtypes or any(t not in allowed for t in qtypes):
        raise ValueError("一次可出1至20道，请选择当前学科支持的题型。")
    if point_id == "Q02.2":
        if "fill" not in qtypes:
            raise ValueError("无提示词专项需要选择填空题型。")
        qtypes = ("fill",)
    if point_plan:
        revision = None
        valid_points = {point for point, _ in point_plan}
        known = list_questions(db_path, point_ids=tuple(valid_points), limit=300, subject_id=subject_id)
    else:
        module_id = point_id.split(".")[0]
        if subject_id == "english" and not point_id.startswith("local-point-"):
            module = get_module(module_id)
            card_key = module_id
        else:
            from tutoros.subject_adapters import catalog
            module = next((m for m in catalog(db_path,subject_id).get("modules",[]) if any(p["id"]==point_id for p in m["points"])),None)
            if not module:
                raise ValueError("当前学科没有该考点。")
            card_key = subject_id + ":" + module["id"]
        card = get_card(db_path, card_key)
        section = _section_for(card["body"], point_id) if card and card["status"] == "confirmed" else None
        revision = card["revision"] if section else None
        if section is None:
            point = next((p for p in module["points"] if p["id"] == point_id), None)
            if not point:
                raise ValueError("当前模块没有该考点。")
            section = {"point_id": point_id, "rules": [point["name"]], "examples": [], "contrasts": [], "pitfalls": []}
        valid_points = {p["id"] for p in module["points"]}
        known = list_questions(db_path, point_id=point_id, limit=300, subject_id=subject_id)
    existing = [q["stem"][:60] for q in known[:40]]
    methods = stage_context(db_path, "draft", qtypes, subject_id=subject_id, short=True)
    config = read_rules(db_path, subject_id)
    discipline = config["base_card_id"]
    switches = config["check_switches"]
    rules = programmatic_checks(discipline)
    if point_plan:
        instruction = (f"按所列顺序生成 {count} 道，题型仅用 {','.join(qtypes)}。"
                       "questions 数组第 n 项必须主要考查第 n 项考点。填空用 ____。"
                       "单选给四个不带序号的选项，accepted_answers 写唯一正确选项字母。"
                       + json.dumps({"逐题考点": [name for _, name in point_plan], "已有题干": existing}, ensure_ascii=False))
    elif subject_id == "english" and not point_id.startswith("local-point-"):
        instruction = (f"{ASSESSMENT_STANDARD_ID}。按{point_id}出{count}题，题型为{','.join(qtypes)}。"
                       "单选给四个文字选项，答案字母；填空用 ____；给词不能等于任一接受答案。"
                       + ("无提示词的独立单空填空题，不附括号提示或词框。" if point_id=="Q02.2" else "")
                       + "依据：" + json.dumps(section["rules"],ensure_ascii=False)[:230]
                       + "。避免重复：" + json.dumps(existing[:4],ensure_ascii=False)[:150])
    else:
        instruction = ("选择题四个选项不带序号，accepted_answers 写唯一正确选项字母。填空用 ____。"
                       "按所选题型给出约定数量。解答题 rubric 各步以整数计分。"
                       +json.dumps({"考点": section, "题型": qtypes, "数量": count, "已有题干": existing}, ensure_ascii=False))
    if topic:
        from tutoros.free_prep import _redactions
        from tutoros.prep import replace_text
        topic = replace_text(topic, _redactions(db_path))
    messages = [{"role":"system", "content": rule_prompt(config, stage, qtypes)},
                {"role":"user", "content": instruction + skill_prompt(methods) + ("\n教师要求：" + topic if topic else "")}]
    if subject_id != "english":
        messages[1]["content"] += f"\n本次只生成 {count} 道，qtype 仅用 {','.join(qtypes)}。教师整卷的其他题型由系统另行生成。"
    rule_tokens = estimate(messages[0]["content"])
    progress(f"正在为 {point_id} 出题…")

    def validate(data):
        items = data.get("questions") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            raise ValueError("没有 questions 列表")
        return items

    try:
        task = run_json_task(
            client, purpose="qgen_generate", messages=messages, validate=validate,
            max_repairs=min(1, max_repairs), temperature=0.7, max_tokens=16000,
            length_error="输出过长被截断",
            repair_message=lambda error: f"无法解析：{error}。请返回完整合法的 JSON。",
        )
    except AITaskError as exc:
        raise ValueError("出题结果无法解析：" + str(exc.__cause__ or "")) from exc
    questions, skipped = [], []
    def accept(raw, index):
        if not isinstance(raw, dict):
            raise ValueError("题目应为对象")
        raw = dict(raw)
        if raw.get("payload") is not None and not isinstance(raw["payload"], dict):
            raise ValueError("扩展字段应为对象")
        if raw.get("payload"):
            raw["payload"] = {k:v for k,v in raw["payload"].items() if k!="local_check"}
        if raw.get("qtype") not in qtypes:
            raise ValueError("题型不符合本次要求")
        if raw.get("qtype") == "solution" and isinstance(raw.get("rubric"), list):
            if not all(isinstance(s, dict) for s in raw["rubric"]):
                raise ValueError("采分步骤格式无效")
            steps = [{"id":str(i),"criterion":s.get("criterion"),"points":s.get("score")}
                     for i,s in enumerate(raw["rubric"],1)]
            raw["payload"] = {**(raw.get("payload") or {}),"schema_version":1,
                              "rubric":{"max_points":raw.get("score"),"methods":[{"steps":steps}]}}
        if "accepted_answers" in raw:
            raw["answers"] = raw["accepted_answers"]
        if "solution" in raw:
            raw["explanation"] = raw["solution"]
        if switches["strict_option_latex"] and isinstance(raw.get("options"),list):
            raw["options"] = [normalize_option(option, chemistry=discipline in {"chemistry", "zj_science"})
                              for option in raw["options"]]
        if not switches["arithmetic_check"]:
            raw.pop("verification",None)
            if raw.get("payload"):
                raw["payload"] = {k:v for k,v in raw["payload"].items() if k!="verification"}
        if isinstance(raw.get("verification"),dict):
            raw["payload"] = {**(raw.get("payload") or {}),"schema_version":1,"verification":raw["verification"]}
        continuous = None
        if type(raw.get("difficulty")) is float:
            value = raw["difficulty"]
            if not .05 <= value <= .95:
                raise ValueError("难度超出范围")
            raw["difficulty"] = 1 if value < .35 else 3 if value > .65 else 2
            continuous = value
        if point_plan:
            raw["points"] = [point_plan[index - 1][0]]
        else:
            points = raw["points"] if isinstance(raw.get("points"), list) else []
            raw["points"] = [p for p in points if isinstance(p, str)]
            if point_id not in raw["points"]:
                raw["points"].insert(0, point_id)
        raw["no"] = None
        raw["bounded_verification"] = True
        clean = validate_question(raw, subject_id=subject_id, valid_points=valid_points)
        clean["bounded_verification"] = True
        chemistry = check_card_fields(raw, discipline, switches)
        if (point_plan[index - 1][0] if point_plan else point_id) == "Q02.2" and not no_cue_group([clean]):
            raise ValueError("题面带提示或缺少有效英文答案，不属于无提示词填空")
        if any(near_duplicate(clean["stem"], other["stem"]) for other in known + questions):
            raise ValueError("与已有题或本批其他题近似重复")
        if dedup and dedup(clean):
            raise ValueError("当前学科题库已有相同题目")
        clean["verify_info"] = {"origin":"generate","card_revision":revision,"model":client.settings.model,
                                "local_check_status":"ai_local_checked","rule_tokens_estimated":rule_tokens,"methods":methods,
                                "difficulty":continuous,"unit_group_id":raw.get("unit_group_id")}
        report = (clean.get("payload") or {}).get("local_check")
        if chemistry == "undetermined" or (report and report["status"] != "checked") or (
                not report and chemistry != "checked" and discipline in {"math","physics","chemistry","zj_science","generic"}):
            clean["verify_info"]["local_check_status"] = "ai_local_unverified"
        questions.append(clean)

    failed = []
    for index, raw in enumerate(task.data, 1):
        if (point_plan and index > len(point_plan)) or (subject_id != "english" and len(questions) >= count):
            break
        try:
            accept(raw, index)
        except ValueError as exc:
            failed.append((index, raw, str(exc)))
    if subject_id != "english":
        failed = failed[:max(0,count-len(questions))]
    fixed = []
    if failed and max_repairs and task.attempts == 1:
        prompt = json.dumps([{"题目": raw, "原因": reason} for _, raw, reason in failed], ensure_ascii=False)
        try:
            fixed = run_json_task(client, purpose="qgen_generate", messages=[
                messages[0], {"role":"user","content":"仅修复以下题，按原顺序返回 questions 数组。" + prompt}],
                validate=validate, max_repairs=0, max_tokens=16000).data
        except (AITaskError, LLMError):
            pass
    for pos, (index, raw, reason) in enumerate(failed):
        if len(fixed) == len(failed):
            try:
                accept(fixed[pos], index)
                continue
            except ValueError as exc:
                reason = str(exc)
        skipped.append({"index":index, "reason":reason, "stem":str(raw.get("stem") or "")[:60] if isinstance(raw,dict) else ""})
    if not questions:
        return {"added":0,"ids":[],"duplicate":0,"skipped":skipped,"material_id":None}
    from tutoros.job_progress import check_cancelled
    check_cancelled()
    material_label = (topic or "单元练习") if point_plan else point_id
    material_id = save_material(db_path, title=f"AI原创 · {material_label} · {timestamp()[:16].replace('T', ' ')}", kind="ai_batch",
                                subject_id=None if subject_id=="english" else subject_id, file_hash="gen-" + uuid4().hex, status="pending", note=f"出题模型 {client.settings.model}")
    result = save_questions(db_path, questions, material_id=material_id, source_kind="ai_original", trust="unverified", subject_id=None if subject_id=="english" else subject_id,
                            verify_info={"origin": "generate", "card_revision": revision, "model": client.settings.model, "local_check_status":"ai_local_checked",
                                         "methods": [{k: v for k, v in c.items() if k != "guidance"} for c in methods]})
    return {**result, "skipped": skipped, "material_id": material_id}


# ---------- 盲解验证 ----------

def answers_match(q: dict, got) -> bool:
    """模型作答是否与题库答案一致。选择题比字母；单空填空看是否在“都算对”的写法里；多空填空按顺序逐个比。"""
    got = got if isinstance(got, list) else [got]
    got = [str(g).strip() for g in got if str(g).strip()]
    if not got:
        return False
    if q["qtype"] in ("choice", "cloze", "reading"):
        if len(got) != 1:
            return False
        choice = re.fullmatch(r"([A-E])(?:\s*[.、:：)）]\s*.*)?", got[0], flags=re.IGNORECASE)
        if choice:
            return choice[1].upper() == q["answers"][0]
        # Solvers sometimes return the option text without its final sentence period.
        text = re.sub(r"(?<=[a-z])\.$", "", norm_option(got[0]))
        matching = [letter for letter, option in zip("ABCDE", q.get("options", []))
                    if re.sub(r"(?<=[a-z])\.$", "", norm_option(option)) == text]
        return matching == [q["answers"][0]]
    expected = [normalize(a) for a in q["answers"]]
    if len(re.findall(r"_+", q["stem"])) > 1:
        return [normalize(g) for g in got] == expected
    return normalize(got[0]) in set(expected)


def _groups(questions: list[dict]):
    by_passage: dict = {}
    singles = []
    for q in questions:
        (by_passage.setdefault(q["passage_id"], []) if q["passage_id"] else singles).append(q)
    for items in by_passage.values():
        for i in range(0, len(items), SOLVE_BATCH):
            yield items[i:i + SOLVE_BATCH]
    for i in range(0, len(singles), SOLVE_BATCH):
        yield singles[i:i + SOLVE_BATCH]


def _validate_solve(data):
    if not isinstance(data, dict):
        raise ValueError("盲解结果不是 JSON 对象")
    result = {key: data.get(key) or {} for key in ("answers", "doubts", "counterchecks")}
    if any(not isinstance(items, dict) for items in result.values()):
        raise ValueError("盲解结果中的 answers、doubts 和 counterchecks 应为对象。")
    return result


def _recheck_alternatives(client, question, models, got, solved, proof, subject_id="english"):
    """Bind the two blind counterchecks and the previously reported alternative to the revised item."""
    qid = str(question["id"])
    visible = rendered_objective_surface(question)
    tried = set()
    expected = {norm_option(answer) for answer in question["answers"]}
    for model in models:
        answer = got[model]
        counter = checked_alternative(visible, solved[model]["counterchecks"].get(qid),
                                      answer if isinstance(answer, list) else [answer])
        proof["counterchecks"][model] = counter
        alternate = norm_option(counter["alternative"])
        if counter["verdict"] != "excluded" or alternate in expected:
            raise ValueError(f"{model} 的异答检查未通过：“{counter['quote']}”。{counter['reason']}")
        tried.add(alternate)
    pending = [answer for answer in unresolved_alternatives(question) if norm_option(answer) not in tried]
    if not pending:
        return
    model = models[-1]
    prompt = (solve_prompt([visible]) + "\n这是两次盲解均已提交后的定向复验。请逐一回填下面曾被报告的异答，"
              "按学生实际看见的材料判定能否成立。只返回一个 JSON 对象，包含 checks 数组，每项必须有 "
              'alternative、quote（题面原句）、reason、verdict（"excluded"、"possible" 或 "insufficient"）。\n'
              + json.dumps(pending, ensure_ascii=False))
    result = run_json_task(
        client, purpose="qgen_recheck_reported", model=model, temperature=0, max_repairs=0,
        messages=[{"role": "system", "content": (SYSTEM + BLIND_STANDARD + skill_prompt(stage_context(None, "verify")) if subject_id=="english" else "你是独立解题教师，只根据学生题面作答。")}, {"role": "user", "content": prompt}],
        validate=lambda data: data["checks"] if isinstance(data, dict) and isinstance(data.get("checks"), list) else [],
    ).data
    answer = got[model]
    checks = [checked_alternative(visible, item, answer if isinstance(answer, list) else [answer]) for item in result]
    expected_entries = {norm_option(answer) for answer in pending}
    if len(checks) != len(expected_entries) or {norm_option(c["alternative"]) for c in checks} != expected_entries:
        raise ValueError("定向复验须逐一对应原上报答案。")
    for counter in checks:
        proof["reported_checks"][norm_option(counter["alternative"])] = counter
    for alternate in pending:
        counter = proof["reported_checks"].get(norm_option(alternate))
        if not counter:
            raise ValueError(f"未核对原上报答案 {alternate}。")
        if counter["verdict"] != "excluded":
            raise ValueError(f"原上报答案 {alternate} 仍未排除：“{counter['quote']}”。{counter['reason']}")


def verification_models(client, models=None) -> tuple:
    configured = models or (client.settings.model, client.settings.review_model)
    if isinstance(client, DeepSeekClient):
        from tutoros.llm import models_for_request
        configured = [models_for_request(client.settings, "qgen_verify", model)
                      for model in configured if model.strip()]
    by_name = {model.strip().casefold(): model.strip() for model in configured if model.strip()}
    if len(by_name) < 2:
        raise ValueError("盲解验证需要两个不同的模型。请在设置中配置不同的生成模型和审核模型。")
    return tuple(by_name.values())


def verify_questions(db_path, client: DeepSeekClient, *, question_ids: list[int] | None = None, models: tuple | None = None,
                     on_progress: Callable[[str], None] | None = None, subject_id="english") -> dict:
    """对“未验证”的题做盲解。默认用两个不同模型（生成模型 + 审核模型）。返回统计。"""
    progress = on_progress or (lambda _: None)
    if question_ids is None:
        pool = list_questions(db_path, trusts=("unverified",), limit=5000, subject_id=subject_id)
    else:
        pool = [q for q in (get_question(db_path, i, subject_id=subject_id) for i in question_ids) if q and not q["archived"]]
    pool = [q for q in pool if (q.get("verify_info") or {}).get("origin") != "paper_candidate"]
    todo = [q for q in pool if q["trust"] == "unverified" and q["qtype"] in SOLVABLE]
    open_left = sum(1 for q in pool if q["qtype"] in OPEN_TYPES)
    models = verification_models(client, models) if todo else ()
    stats = {"checked": len(todo), "verified": 0, "flagged": 0, "open_left": open_left, "failed_batches": 0, "models": list(models)}
    for n, group in enumerate(_groups(todo), 1):
        progress(f"盲解验证第 {n} 组（{len(group)} 题 × {len(models)} 个模型）…")
        recheck = {str(q["id"]) for q in group if ambiguity_review(q).get("state") == "awaiting_recheck"}
        surface = [rendered_objective_surface(q) for q in group] if recheck else group
        prompt = solve_prompt(surface) + countercheck_prompt(sorted(recheck))
        if subject_id != "english":
            prompt = solve_prompt(surface).replace("初中英语题", "本学科试题").replace("按语法和语境", "按题面条件")
        solved: dict[str, dict] = {}
        for model in models:
            try:
                task = run_json_task(
                    client, purpose="qgen_verify", model=model, temperature=0, max_tokens=16000,
                    messages=[{"role": "system", "content": (SYSTEM + BLIND_STANDARD + skill_prompt(stage_context(None, "verify")) if subject_id=="english" else "你是独立解题教师，只根据学生题面作答。")}, {"role": "user", "content": prompt}],
                    validate=_validate_solve, max_repairs=0,
                )
                solved[model] = task.data
            except AITaskError:
                solved[model] = None
        if any(v is None for v in solved.values()):
            stats["failed_batches"] += 1  # 没拿到完整结果就不升级，保持“未验证”
            continue
        for q in group:
            key = str(q["id"])
            got = {m: solved[m]["answers"].get(key) for m in models}
            doubts = {m: str(solved[m]["doubts"][key]) for m in models if solved[m]["doubts"].get(key)}
            agree = all(answers_match(q, got[m]) for m in models) and not doubts and not bank_item_problems(q)
            if agree and q["qtype"] == "fill" and blank_count(q["stem"]) == 1:
                expected = set(map(normalize, q["answers"]))
                agree = all(set(map(normalize, answer if isinstance(answer, list) else [answer])) <= expected
                            for answer in got.values())
            proof = {"models": list(models), "answers": got, "expected": q["answers"], "doubts": doubts,
                     "revision": q["revision"]}
            if agree and key in recheck:
                proof.update(counterchecks={}, reported_checks={})
                try:
                    _recheck_alternatives(client, q, models, got, solved, proof, subject_id)
                except AITaskError:
                    stats["failed_batches"] += 1
                    # Keep the revised item pending so the same version can be retried.
                    continue
                except ValueError as exc:
                    proof["recheck_error"] = str(exc)
                    agree = False
            info = {**(q["verify_info"] or {}), "assessment_standard": ASSESSMENT_STANDARD_ID, "blind_solve": proof}
            set_trust(db_path, q["id"], "ai_verified" if agree else "flagged", expected_revision=q["revision"], verify_info=info, subject_id=subject_id)
            stats["verified" if agree else "flagged"] += 1
    return stats
