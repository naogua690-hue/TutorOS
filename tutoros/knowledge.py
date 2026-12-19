"""知识库：知识点树（资源文件）与讲解卡（数据库）。

知识点树是课程定义，随代码版本管理；讲解卡是老师的教学内容，存数据库并保留每次保存的历史版本。
AI 起草的讲解卡一律是草稿，必须老师确认后才算定稿。
"""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata
from typing import Callable

from tutoros.ai_task import run_json_task, run_review
from tutoros.database import connection
from tutoros.prompts.card import (CARD_REVIEW_CHECKLIST, CARD_RULES, CARD_SYSTEM, STYLE_GUIDE,
                                  card_prompt as build_card_prompt, card_review_prompt)
from tutoros.students import timestamp
from tutoros.teaching import RecordConflictError

TREE_PATH = Path(__file__).with_name("resources") / "knowledge" / "english_junior.json"
HIGH_SCHOOL_TREE_PATH = Path(__file__).with_name("resources") / "knowledge" / "high_school_core.json"
STATUS_LABELS = {None: "未起草", "draft": "草稿", "confirmed": "已确认"}
STATUS_ICONS = {None: "⚪", "draft": "🟡", "confirmed": "✅"}
SOURCE_LABELS = {"ai_draft": "AI 起草", "teacher": "老师编写", "ai_edited": "AI 起草后老师修改"}
TEXT_LIMIT = 2000
LIST_LIMITS = {"rules": 8, "examples": 6, "contrasts": 5, "pitfalls": 6, "uncertain": 6, "diffs": 6}


@lru_cache(maxsize=1)
def load_tree() -> dict:
    data = json.loads(TREE_PATH.read_text(encoding="utf-8"))
    seen = set()
    for module in data["modules"]:
        ids = [module["id"]] + [p["id"] for p in module["points"]]
        if seen & set(ids) or len(set(ids)) != len(ids):
            raise ValueError("知识点编号重复：" + module["id"])
        seen |= set(ids)
        if any(not p["id"].startswith(module["id"] + ".") for p in module["points"]):
            raise ValueError("细分点编号须以所属模块编号开头：" + module["id"])
    return data


@lru_cache(maxsize=1)
def load_high_school_tree() -> dict:
    return json.loads(HIGH_SCHOOL_TREE_PATH.read_text(encoding="utf-8"))


def high_school_catalog(subject_key: str | None = None) -> dict:
    data = deepcopy(load_high_school_tree())
    if subject_key is None:
        return data
    subjects = data.get("subjects", {})
    if subject_key not in subjects:
        raise ValueError(f"暂未收录高中学科：{subject_key}")
    return subjects[subject_key]


def dropped_topics() -> list[str]:
    """老师已明确决定不讲的话题。教辅资料里常带着它们，讲解卡和出题都不能让它们“回来”。"""
    return list(load_tree().get("dropped", []))


def dropped_rule() -> str:
    topics = "、".join(dropped_topics())
    return (f"老师已决定初中阶段不讲这些内容：{topics}。讲解卡不要写，题目也不要考；"
            "资料摘录里出现这些内容时直接忽略（如“不用冠词”只作为冠词用法的一部分顺带提到，不要展开成单独的知识点）。") if topics else ""


def list_modules(group: str | None = None) -> list[dict]:
    modules = sorted(load_tree()["modules"], key=lambda m: m["order"])
    return [deepcopy(m) for m in modules if group is None or m["group"] == group]


def get_module(module_id: str) -> dict:
    for module in load_tree()["modules"]:
        if module["id"] == module_id:
            return deepcopy(module)
    raise ValueError("知识库中没有这个模块：" + str(module_id))


def point_names() -> dict[str, str]:
    return {p["id"]: p["name"] for m in load_tree()["modules"] for p in m["points"]}


# ---------- 讲解卡结构 ----------

def _text(value, path, *, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value.strip()) or len(value) > TEXT_LIMIT:
        raise ValueError(f"{path} 应为{'' if allow_empty else '非空'}文字，最多{TEXT_LIMIT}字。")
    return value.strip()


def _strings(value, path, limit, *, allow_empty=True):
    if not isinstance(value, list) or len(value) > limit or (not allow_empty and not value):
        raise ValueError(f"{path} 应为最多{limit}条的列表{'' if allow_empty else '（至少1条）'}。")
    return [_text(item, f"{path}第{i}条") for i, item in enumerate(value, 1)]


def validate_card(body, module: dict, *, require_all_points=False) -> dict:
    """校验并规范讲解卡。只检查结构，不能证明内容正确。"""
    if isinstance(body, dict) and "subject_category" in body:
        return validate_general_card(body, body["subject_category"], body.get("generated_mode"))
    if not isinstance(body, dict) or set(body) - {"overview", "sections"}:
        raise ValueError("讲解卡只能包含 overview 和 sections。")
    valid = {p["id"]: p["name"] for p in module["points"]}
    sections = body.get("sections")
    if not isinstance(sections, list) or not 1 <= len(sections) <= len(valid):
        raise ValueError(f"讲解卡需要1～{len(valid)}个板块。")
    result = {"overview": _text(body.get("overview", ""), "全景概述", allow_empty=True), "sections": []}
    seen = set()
    for n, section in enumerate(sections, 1):
        where = f"第{n}个板块"
        allowed = {"point_id", "title", "rules", "mnemonic", "table", "examples", "contrasts", "pitfalls", "uncertain", "diffs"}
        if not isinstance(section, dict) or set(section) - allowed:
            raise ValueError(where + "字段不正确。")
        pid = section.get("point_id")
        if pid not in valid or pid in seen:
            raise ValueError(f"{where}的细分点编号无效或重复：{pid}")
        seen.add(pid)
        item = {"point_id": pid, "title": _text(section.get("title") or valid[pid], where + "标题"),
                "rules": _strings(section.get("rules", []), where + "规则", LIST_LIMITS["rules"], allow_empty=False),
                "mnemonic": _text(section.get("mnemonic", ""), where + "口诀", allow_empty=True),
                "table": None, "examples": [], "contrasts": [],
                "pitfalls": _strings(section.get("pitfalls", []), where + "易错点", LIST_LIMITS["pitfalls"]),
                "uncertain": _strings(section.get("uncertain", []), where + "待核实", LIST_LIMITS["uncertain"]),
                "diffs": _strings(section.get("diffs", []), where + "与老师讲义的出入", LIST_LIMITS["diffs"])}
        table = section.get("table")
        if table:
            headers, rows = table.get("headers") if isinstance(table, dict) else None, table.get("rows") if isinstance(table, dict) else None
            if not isinstance(headers, list) or not 2 <= len(headers) <= 8 or not isinstance(rows, list) or not 1 <= len(rows) <= 20:
                raise ValueError(where + "表格需要2～8列表头和1～20行。")
            headers = [_text(h, where + "表头") for h in headers]
            clean_rows = []
            for row in rows:
                if not isinstance(row, list) or len(row) != len(headers):
                    raise ValueError(where + "表格每行的格数要和表头一致。")
                clean_rows.append([_text(c, where + "表格", allow_empty=True) for c in row])
            item["table"] = {"headers": headers, "rows": clean_rows}
        examples = section.get("examples", [])
        if not isinstance(examples, list) or not 1 <= len(examples) <= LIST_LIMITS["examples"]:
            raise ValueError(f"{where}需要1～{LIST_LIMITS['examples']}个例句。")
        for e in examples:
            if not isinstance(e, dict) or set(e) - {"en", "cn", "note"}:
                raise ValueError(where + "例句需要 en、cn，可选 note。")
            item["examples"].append({"en": _text(e.get("en"), where + "例句英文"), "cn": _text(e.get("cn"), where + "例句中文"),
                                     "note": _text(e.get("note", ""), where + "例句说明", allow_empty=True)})
        contrasts = section.get("contrasts", [])
        if not isinstance(contrasts, list) or len(contrasts) > LIST_LIMITS["contrasts"]:
            raise ValueError(where + "对比最多5组。")
        for c in contrasts:
            if not isinstance(c, dict) or set(c) - {"wrong", "right", "why"}:
                raise ValueError(where + "对比需要 wrong、right、why。")
            item["contrasts"].append({k: _text(c.get(k), f"{where}对比{k}") for k in ("wrong", "right", "why")})
        result["sections"].append(item)
    if require_all_points and seen != set(valid):
        missing = [valid[p] for p in valid if p not in seen]
        raise ValueError("讲解卡没有覆盖这些细分点：" + "；".join(missing))
    order = list(valid)
    result["sections"].sort(key=lambda s: order.index(s["point_id"]))
    return result


GENERAL_FIELDS = ("core_explanation", "exam_focus", "pitfalls", "strategy_template", "worked_example")
SUBJECT_CATEGORIES = ("language", "stem", "humanities")


def validate_general_card(body, category, mode):
    if not isinstance(body, dict) or category not in SUBJECT_CATEGORIES or mode not in ("prefilled", "on_demand", "manual"):
        raise ValueError("讲解卡缺少有效的学科大类或生成来源。")
    validated = {"subject_category": category, "generated_mode": mode}
    for key in GENERAL_FIELDS:
        value = body.get(key)
        try:
            validated[key] = _text(value, key)
        except ValueError as exc:
            if key not in body:
                reason = "missing_field"
            elif not isinstance(value, str):
                reason = "field_type"
            elif not value.strip():
                reason = "empty_field"
            else:
                reason = "field_too_long"
            raise CardFieldError(str(exc), key, reason) from exc
    return validated


class CardFieldError(ValueError):
    def __init__(self, message, field, reason):
        super().__init__(message)
        self.field = field
        self.reason = reason


_CONFLICTING_VALUE = object()
_MODULE_LABELS = ("card_key", "module_id", "id", "module_name", "name")


class _CardObject(dict):
    """Keep conflicting members visible until the requested modules are resolved."""
    def __init__(self, pairs):
        super().__init__()
        self.pairs = list(pairs)
        for key, value in self.pairs:
            if key in self and self[key] != value:
                self[key] = _CONFLICTING_VALUE
            else:
                self[key] = value


def generate_general_cards(client, modules, category, mode, scope, constitution, *, repairs=1, partial=False, diagnostics=None,
                           fallback_cards=None):
    requested = {module["id"]: module for module in modules}
    if len(requested) != len(modules):
        raise ValueError("本次请求的知识模块编号重复，请核对目录。")

    def normalized(value):
        return "".join(ch for ch in unicodedata.normalize("NFKC", value).casefold() if ch.isalnum())

    ids, folded_ids, names, slots, rows = {}, {}, {}, {}, []
    for index, module in enumerate(modules, 1):
        key = module["id"]
        points = module.get("points") or [{"id": key, "name": module["name"]}]
        slot = module.get("slot_index", index)
        slots[slot] = key
        for point in [module, *points]:
            ids.setdefault(point["id"], set()).add(key)
            folded_ids.setdefault(unicodedata.normalize("NFC",point["id"].strip()).casefold(),set()).add(key)
            name = normalized(point["name"])
            if name:
                names.setdefault(name,set()).add(key)
        rows.append({**module,"card_key":key,"slot_index":slot,"point_id":points[0]["id"],
                     "point_name":points[0]["name"]})

    def pairs(obj):
        return obj.pairs if isinstance(obj,_CardObject) else obj.items()

    def entries(group, label=None):
        if isinstance(group, list):
            for item in group:
                yield from entries(item, label)
        elif isinstance(group, dict):
            fields = set(group)
            if fields.intersection((*GENERAL_FIELDS, *_MODULE_LABELS, "slot_index","point_id","point_name","body","card")) or label is not None:
                yield label, group
            else:
                for name, item in pairs(group):
                    yield from entries(item,None if name=="cards" else name)
        else:
            yield label, group

    def match(label, item):
        labels = [label] if label is not None else []
        positions = []
        if isinstance(item,dict):
            for field, value in pairs(item):
                if field in (*_MODULE_LABELS,"point_id","point_name"):
                    labels.append(value)
                elif field == "slot_index" and type(value) is int:
                    positions.append(value)
        labels = [value for value in labels if isinstance(value,str)]
        exact = set().union(*(ids.get(value,set()) for value in labels))
        if exact:
            return exact, 3
        by_slot={slots[n] for n in positions if n in slots}
        if by_slot:
            return by_slot, 2
        folded=set().union(*(folded_ids.get(unicodedata.normalize("NFC",v.strip()).casefold(),set()) for v in labels))
        if folded:
            return folded, 1
        words = {normalized(value) for value in labels} - {""}
        exact_names = set().union(*(names.get(word,set()) for word in words))
        if exact_names:
            return exact_names, 1
        return {key for word in words for name,keys in names.items()
                if word in name or name in word for key in keys}, 1

    def decode(reply):
        groups = [value for name,value in pairs(reply) if name == "cards"]
        if not groups:
            groups = [reply]
        else:
            siblings = [(name, value) for name,value in pairs(reply)
                        if name!="cards" and isinstance(value,(list,dict))]
            if siblings:
                groups.append(_CardObject(siblings))
        if not all(isinstance(group,(list,dict)) for group in groups):
            raise ValueError("部分模块缺少知识卡。")
        issues = []
        grouped = {}
        validated = {}
        matched = set()
        private_errors = []

        def fallback(body, entry, reason):
            issues.append({"entry":entry,"reason":reason})
            if fallback_cards is not None and body not in fallback_cards:
                fallback_cards.append(body)

        for entry,(label,item) in enumerate((pair for group in groups for pair in entries(group)),1):
            candidates, rank = match(label,item)
            key = next(iter(candidates)) if len(candidates)==1 else None
            bodies = [v for k,v in pairs(item) if k in ("body","card")] if isinstance(item,dict) else []
            if not bodies or isinstance(item,dict) and any(f in item for f in GENERAL_FIELDS):
                bodies.append(item)
            for raw in bodies:
                try:
                    body = validate_general_card(raw,category,mode)
                except ValueError as exc:
                    private_errors.append({"entry":entry,"candidate_modules":sorted(candidates),"validation_error":str(exc)})
                    issue = {"entry":entry,"reason":"invalid_structure"}
                    if isinstance(exc,CardFieldError):
                        issue.update(field=exc.field,reason=exc.reason)
                    if key:
                        matched.add(key)
                        issue["module"] = list(requested).index(key)+1
                    issues.append(issue)
                    continue
                if key:
                    grouped.setdefault(key,[]).append((rank,body,entry))
                else:
                    fallback(body,entry,"ambiguous_key" if candidates else "unmatched_default_point")
        for key, items in grouped.items():
            best = max(rank for rank,_,_ in items)
            choices = [body for rank,body,_ in items if rank==best]
            if all(body==choices[0] for body in choices):
                validated[key] = choices[0]
                matched.add(key)
            for rank,body,entry in items:
                if body != validated.get(key):
                    if key in validated and rank < best:
                        issues.append({"entry":entry,"reason":"superseded_alias"})
                    else:
                        fallback(body,entry,"ambiguous_key")
        for position,key in enumerate(requested,1):
            if key not in matched:
                issues.append({"module":position,"reason":"missing_key" if any(groups) else "empty_cards"})
        if diagnostics is not None:
            diagnostics["matched"] = len(matched)
            diagnostics["issues"].extend(issues)
        if issues:
            from tutoros.pack_audit import PackCall
            if isinstance(client,PackCall):
                client.reason({"target_modules":list(requested),"issues":issues,"validation_errors":private_errors})
        if not partial and len(validated)!=len(requested):
            raise ValueError("部分模块缺少通过校验且可唯一对应的知识卡。")
        return validated

    return run_json_task(client, purpose="subject_knowledge_cards", compatible=True, object_pairs_hook=_CardObject, max_repairs=repairs,
        timeout=120, max_tokens=4500, temperature=.2, validate=decode, messages=[
            {"role": "system", "content": (
                "给教师生成简洁、可直接教学的五要素知识卡，只返回 JSON。"
                "每张卡使用本次模块的 point_id、从1起的整数 slot_index 和 point_name 标明归属；字典可直接使用 card_key。"
                "每张卡含 core_explanation 核心精讲、"
                "exam_focus 考法与切入点、pitfalls 易错避坑、strategy_template 解题模板或记忆支架、"
                "worked_example 代表例题和精析，全部为中文字符串，可用 $...$ 公式。"
                "例题须自足，地方考法无来源时写作参考。")},
            {"role": "user", "content": json.dumps({"modules": rows, "subject_category": category,
                "scope": scope, "constitution": constitution}, ensure_ascii=False)},
        ]).data


# ---------- 存储 ----------

def get_card(db_path, module_id: str) -> dict | None:
    with connection(db_path) as conn:
        row = conn.execute("SELECT * FROM kp_cards WHERE module_id=?", (module_id,)).fetchone()
    if row is None:
        return None
    card = dict(row)
    card["body"] = json.loads(card["body"])
    card["review"] = json.loads(card["review"]) if card["review"] else None
    return card


def card_statuses(db_path) -> dict[str, str]:
    with connection(db_path) as conn:
        return {r["module_id"]: r["status"] for r in conn.execute("SELECT module_id, status FROM kp_cards")}


def card_history(db_path, module_id: str) -> list[dict]:
    with connection(db_path) as conn:
        rows = conn.execute("SELECT revision, status, source, saved_at FROM kp_card_history WHERE module_id=? ORDER BY revision DESC",
                            (module_id,)).fetchall()
    return [dict(r) for r in rows]


def save_card(db_path, module_id: str, body: dict, *, status: str = "draft", source: str = "teacher",
              review: dict | None = None, expected_revision: int | None = None, module_spec=None) -> int:
    """新建传 expected_revision=None；修改必须传当前 revision，防止旧页面覆盖新内容。返回新 revision。
    review 为 None 时保留原有审核结果。"""
    module = module_spec or get_module(module_id)
    if status not in ("draft", "confirmed") or source not in SOURCE_LABELS:
        raise ValueError("讲解卡状态或来源无效。")
    clean = validate_card(body, module)
    encoded = json.dumps(clean, ensure_ascii=False)
    review_text = json.dumps(review, ensure_ascii=False) if review else ""
    now = timestamp()
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT revision FROM kp_cards WHERE module_id=?", (module_id,)).fetchone()
        if row is None:
            if expected_revision is not None:
                raise RecordConflictError("这张讲解卡已不存在，请刷新页面。")
            insert_card(conn, module_id, encoded, status, source, review_text, now)
            return 1
        else:
            if expected_revision != row["revision"]:
                raise RecordConflictError("讲解卡已在别处修改，请刷新后再编辑；本次内容未保存。")
            revision = row["revision"] + 1
            # 老师修改时不传审核结果，保留上一次 AI 审核供对照；重新起草会传入新的审核结果。
            conn.execute("""UPDATE kp_cards SET body=?, status=?, source=?, review=CASE WHEN ? THEN ? ELSE review END,
                revision=?, updated_at=? WHERE module_id=?""",
                (encoded, status, source, review is not None, review_text, revision, now, module_id))
        conn.execute("INSERT INTO kp_card_history(module_id, revision, body, status, source, saved_at) VALUES (?,?,?,?,?,?)",
                     (module_id, revision, encoded, status, source, now))
    return revision


def insert_card(conn, module_id, encoded, status, source, review_text, now):
    added = conn.execute("""INSERT INTO kp_cards(module_id,body,status,source,review,revision,created_at,updated_at)
        VALUES (?,?,?,?,?,1,?,?) ON CONFLICT(module_id) DO NOTHING""",
        (module_id, encoded, status, source, review_text, now, now)).rowcount
    if added:
        conn.execute("""INSERT INTO kp_card_history(module_id,revision,body,status,source,saved_at)
                        VALUES (?,1,?,?,?,?)""", (module_id, encoded, status, source, now))
    return added


def confirm_card(db_path, module_id: str, expected_revision: int) -> int:
    card = get_card(db_path, module_id)
    if card is None:
        raise ValueError("还没有这张讲解卡。")
    return save_card(db_path, module_id, card["body"], status="confirmed", source=card["source"],
                     review=card["review"], expected_revision=expected_revision)


# ---------- AI 起草 ----------

def card_prompt(module: dict, notes: list[dict] | None = None) -> str:
    return build_card_prompt(module, notes, dropped=dropped_rule())


def _squash(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text)).casefold()


def flag_unfounded_diffs(body: dict, source: str) -> dict:
    """“与老师讲义的出入”引用的原话必须真的出现在讲义/摘录里；找不到的加警告，防止 AI 编造讲义里没有的说法。"""
    haystack = _squash(source)
    for section in body["sections"]:
        checked = []
        for diff in section.get("diffs", []):
            quote = _squash(re.split(r"→|->", diff, maxsplit=1)[0])
            ok = len(quote) >= 4 and quote in haystack
            checked.append(diff if ok else "⚠ 在你提供的讲义/摘录里找不到这句原话，可能是 AI 记错：" + diff)
        section["diffs"] = checked
    return body


def draft_card(client, module_id: str, *, max_repairs: int = 2, review: bool = True,
               on_progress: Callable[[str], None] | None = None, notes: list[dict] | None = None) -> tuple[dict, dict | None]:
    """返回（规范后的讲解卡, 审核结果）。审核失败不阻断。"""
    progress = on_progress or (lambda _: None)
    module = get_module(module_id)
    messages = [{"role": "system", "content": CARD_SYSTEM},
                {"role": "user", "content": card_prompt(module, notes)}]

    def validate(data):
        body = validate_card(data, module, require_all_points=True)
        source = (module.get("teacher_reference") or "") + " " + " ".join(n["body"] for n in (notes or []))
        return flag_unfounded_diffs(body, source)

    task = run_json_task(
        client, purpose="kb_card_draft", messages=messages, validate=validate, max_repairs=max_repairs,
        temperature=0.3, length_error="输出过长被截断，请精简文字",
        repair_message=lambda error: "没有通过程序校验：" + error + "。请修正后返回完整 JSON。",
        on_progress=lambda attempt, error: progress(
            "正在起草讲解卡…" if attempt == 1 else f"第 {attempt - 1} 次自动修正：{error[:60]}"),
    )
    if not review:
        return task.data, None
    progress("正在审核讲解卡的知识准确性…")
    result = run_review(client, purpose="kb_card_review", prompt=card_review_prompt(task.data),
                        model=client.settings.review_model)
    return task.data, result.as_dict()


def draft_scoped_card(db_path, key, spec):
    from tutoros.teaching_drafts import draft
    subject = key.split(":",1)[0] if ":" in key else "english"
    old = get_card(db_path,key)
    if subject not in ("english", "math"):
        if old:
            return {"revision": old["revision"]}
        from tutoros.library_jobs import _client
        from tutoros.subject_adapters import teaching_context
        context = teaching_context(db_path, subject)
        body = generate_general_cards(_client(db_path), [spec], context["subject_category"], "on_demand",
                                      context["scope"], context["constitution"])[spec["id"]]
        return {"revision": save_card(db_path, key, body, module_spec=spec, source="ai_draft",
                                     expected_revision=None)}
    instruction = ("按模块逐点讲解。返回 overview 字符串和 sections 数组。每节含原 point_id、title、"
                   "rules 字符串数组、examples 对象数组（en 为例句或例题，cn 为释义或解法）、pitfalls 字符串数组。"
                   "所有字符串非空，每个考点至少一个规则和例题。")
    body = draft(db_path,subject,"kb_card_draft",instruction,spec,
                 lambda data:validate_card(data,spec,require_all_points=True))
    return {"revision":save_card(db_path,key,body,module_spec=spec,source="ai_draft",
                                 expected_revision=old["revision"] if old else None)}
