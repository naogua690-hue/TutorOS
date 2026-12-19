"""教学方法卡的导入、修订和按任务选取。"""
from hashlib import sha256
from functools import lru_cache
import json
from pathlib import Path
import re

from tutoros.database import connection
from tutoros.students import timestamp
from tutoros.teaching import RecordConflictError, clean_text

ARCHIVE = Path(__file__).resolve().parents[1] / "library" / "teaching_kb" / "v1.0"
ROLES = {"T": "教师教学", "S": "学生策略", "A": "出题", "Q": "审题与治理"}
STATUSES = {"draft": "待审", "approved": "已确认", "disputed": "存疑", "withdrawn": "已撤回"}
FIELDS = ("title", "principle", "steps", "example", "cautions")
TASKS = {
    "prep": ("T03", "T02", "T06"),
    "reflection": ("T01", "T04", "T05"),
    "review": ("A01", "A03", "Q01"),
}
STRATEGIES = {"reading": ("S01", "S02", "S03"), "cloze": ("S04",),
              "task": ("S05",), "writing": ("S06",), "fill": ("S04",)}


def _body(data):
    result = {}
    for field in FIELDS:
        value = data.get(field)
        if field in ("steps", "cautions"):
            if not isinstance(value, list) or len(value) > 12 or (field == "steps" and not value):
                raise ValueError("请填写操作步骤，步骤和注意事项分别最多 12 条。")
            result[field] = [clean_text(v, "条目", 800, required=True) for v in value]
        else:
            result[field] = clean_text(value, field, 2000, required=field != "example")
    return result


def import_archive(db_path, folder=ARCHIVE) -> int:
    folder = Path(folder).resolve()
    manifest_bytes = (folder / "manifest.json").read_bytes()
    hashes = json.loads(manifest_bytes.decode("utf-8-sig"))["files"]

    def checked(relative):
        path = (folder / relative).resolve()
        if not path.is_relative_to(folder):
            raise ValueError("归档包含不允许的文件路径。")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != hashes.get(relative):
            raise ValueError(f"归档校验失败：{relative}")
        return raw.decode("utf-8-sig")

    index = json.loads(checked("index.json"))
    if index.get("schema") != "tutoros-teaching-kb-1" or index["entry_count"] != len(index["entries"]):
        raise ValueError("方法归档索引格式无效。")
    rows = {}
    for item in index["entries"]:
        ext = item["id"]
        if not re.fullmatch(r"[TSAQ]\d{2}", ext) or item["path"] != f"cards/{ext}.json" or ext in rows:
            raise ValueError("方法归档包含重复或无效编号。")
        original = checked(item["path"])
        data = json.loads(original)
        if data["id"] != ext or data["title"] != item["title"]:
            raise ValueError("方法正文与索引不一致。")
        rows[ext] = (_body(data), original, item["path"])
    added = 0
    now = timestamp()
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ext, (body, raw, path) in rows.items():
            mid = f"method:{ext}"
            encoded = json.dumps(body, ensure_ascii=False)
            count = conn.execute("""INSERT INTO teaching_method_cards
                (id,external_id,title,role,body,raw_json,source_path,source_package_hash,status,revision,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,'draft',1,?,?) ON CONFLICT(id) DO NOTHING""",
                (mid, ext, body["title"], ext[0], encoded, raw, path, sha256(manifest_bytes).hexdigest(), now, now),
            ).rowcount
            if count:
                _history(conn, mid, 1, encoded, "draft", "归档导入", "import", now)
                added += 1
    return added


def _history(conn, mid, rev, body, status, reason, actor, now):
    conn.execute("""INSERT INTO teaching_method_history(method_id,revision,body,status,reason,actor,created_at)
                    VALUES (?,?,?,?,?,?,?)""", (mid, rev, body, status, reason, actor, now))


def _decoded(row):
    return {**dict(row), "body": json.loads(row["body"])}


def list_methods(db_path, *, query="", role=None):
    with connection(db_path) as conn:
        rows = conn.execute("SELECT * FROM teaching_method_cards WHERE (? IS NULL OR role=?) ORDER BY id", (role, role))
        return [_decoded(row) for row in rows if query.casefold().strip() in
                f"{row['id']} {row['title']} {row['body']}".casefold()]


def _methods_by_external_ids(db_path, ids):
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    with connection(db_path) as conn:
        rows = conn.execute(f"SELECT * FROM teaching_method_cards WHERE external_id IN ({placeholders})", ids)
        return {row["external_id"]: _decoded(row) for row in rows}


def history(db_path, method_id):
    with connection(db_path) as conn:
        return [_decoded(row) for row in conn.execute(
            "SELECT * FROM teaching_method_history WHERE method_id=? ORDER BY revision DESC", (method_id,))]


def save_method(db_path, method_id, expected_revision, *, body=None, status=None, reason=""):
    reason = clean_text(reason, "理由", 1000, required=True)
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM teaching_method_cards WHERE id=?", (method_id,)).fetchone()
        if not row or row["revision"] != expected_revision:
            raise RecordConflictError("方法卡已被修改，请刷新后再提交。")
        if body is not None:
            clean = _body(body)
            encoded, title, status = json.dumps(clean, ensure_ascii=False), clean["title"], "draft"
        else:
            encoded, title = row["body"], row["title"]
        if status not in STATUSES:
            raise ValueError("请选择有效的方法状态。")
        if encoded == row["body"] and status == row["status"]:
            return expected_revision
        now = timestamp()
        revision = expected_revision + 1
        conn.execute("""UPDATE teaching_method_cards SET body=?,title=?,status=?,revision=?,updated_at=?
                        WHERE id=? AND revision=?""", (encoded, title, status, revision, now, method_id, expected_revision))
        _history(conn, method_id, revision, encoded, status, reason, "teacher", now)
        return revision


def method_ids(task, qtype=None):
    return TASKS[task] + (STRATEGIES.get(qtype, ()) if task == "review" else ())


def relevant(db_path, task, *, qtype=None, drafts=(), cards=None):
    ids = list(dict.fromkeys([*method_ids(task, qtype), *(mid.removeprefix("method:") for mid in drafts)]))
    by_id = _methods_by_external_ids(db_path, ids) if cards is None else {row["external_id"]: row for row in cards}
    rows = [by_id[mid] for mid in ids if mid in by_id]
    return [row for row in rows if row["status"] == "approved" or
            (row["status"] == "draft" and row["id"] in drafts)][:5]


def task_refs(rows):
    return [{"id": row["id"], "revision": row["revision"], "status": row["status"]} for row in rows]


def method_context(rows):
    context = []
    for row in rows:
        body = row["body"]
        text = "\n".join([body["principle"], *body["steps"], *body["cautions"]])
        item = {**task_refs([row])[0], "title": body["title"][:80], "guidance": text[:800]}
        context.append(item)
    return context


# 五轮教学技能包和本地可编辑方法库分别维护版本。归档仅作教研参考。
SKILL_ROOT = Path(__file__).resolve().parents[1] / "docs/skills/english-teaching/references"
SKILL_RELEASES = ("", "update-2026-11-15", "update-2026-11-21")
DRAFT_CARDS = {"reading": "S07", "cloze": "S08", "fill": "S10", "choice": "S10",
               "task": "S09", "writing": "T13"}


def normalized_sha256(raw):
    return sha256(raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")).hexdigest()


@lru_cache(maxsize=1)
def packaged_methods():
    cards = {}
    for release in SKILL_RELEASES:
        root = SKILL_ROOT / release
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        for name, digest in manifest["files"].items():
            if not re.fullmatch(r"(?:cards/)?[TSAQ]\d{2}\.json", name):
                continue
            raw = (root / name).read_bytes()
            if normalized_sha256(raw) != digest and sha256(raw).hexdigest() != digest:
                raise ValueError(f"教学技能卡 {name} 的内容与版本清单不一致。")
            card = json.loads(raw)
            rule = card.get("runtime_rule", "")
            layer = card.get("layer", "kb_archive")
            if layer not in {"runtime", "kb_archive"} or not isinstance(rule, str) or len(rule) > 180:
                raise ValueError(f"教学技能卡 {name} 的运行规则无效。")
            if layer == "runtime" and not rule.strip():
                raise ValueError(f"教学技能卡 {name} 缺运行规则。")
            cards[card["id"]] = {
                "id": "method:" + card["id"], "title": card["title"], "version": card["version"],
                "package": manifest["knowledge_version"], "sha256": digest, "status": card["status"],
                "layer": layer, "runtime_rule": rule,
            }
    return cards


def skills_for_questions(qtypes=()):
    return list(dict.fromkeys(["A06", *(DRAFT_CARDS[kind] for kind in qtypes if kind in DRAFT_CARDS)]))[:3]


def stage_context(db_path, stage, qtypes=(), *, short=False, explicit=None, subject_id="english", reference=None):
    from tutoros.subject_adapters import resolve_cards
    return resolve_cards(db_path, stage, qtypes, subject_id=subject_id, reference=reference, short=short, explicit=explicit)


def _english_stage_context(db_path, stage, qtypes=(), *, short=False, explicit=None):
    """Select a bounded snapshot. Explicit recall is for a teacher-selected card."""
    ids = {
        "draft": skills_for_questions(qtypes),
        "verify": ["A07", "Q09"],
        "session": ["T15", "T14"],
        "export": [],
    }[stage]
    if stage == "export":
        return []
    if short:
        ids = ids[:2]
    chosen = (explicit or "").removeprefix("method:")
    if chosen:
        ids = [*ids[:1 if short else 2], chosen]
    package = packaged_methods()
    local = _methods_by_external_ids(db_path, ids) if db_path is not None else {}
    limit = 600 if short else 1200
    selected = []
    for ext in dict.fromkeys(ids):
        card, override = package.get(ext), local.get(ext)
        if not card or (card["layer"] != "runtime" and ext != chosen):
            continue
        if override and override["status"] in ("withdrawn", "disputed"):
            continue
        record = {"id": card["id"], "version": card["version"], "package": card["package"], "rule": card["runtime_rule"]}
        if override and (override["status"] == "approved" or (ext == chosen and override["status"] == "draft")):
            record.update(version=str(override["revision"]), package="local",
                          rule=override["body"]["principle"][:180])
        # UTF-8 byte length plus transport overhead is a conservative budget for
        # the byte-based tokenizer, including the IDs and versions in the model input.
        while record["rule"] and len(skill_prompt([*selected, record]).encode("utf-8")) + 48 > limit:
            record["rule"] = record["rule"][:-1]
        if record["rule"]:
            selected.append(record)
    return selected


def skill_prompt(cards):
    if not cards:
        return ""
    return "\n教学方法参考：" + json.dumps(cards, ensure_ascii=False, separators=(",", ":"))
