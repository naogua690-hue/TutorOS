"""Read packaged methods with subject-scoped teacher revisions."""
import json
from uuid import uuid4

from tutoros import teaching_methods as methods
from tutoros.database import connection
from tutoros.students import timestamp
from tutoros.subject_packs import active_pack
from tutoros.teaching import RecordConflictError


def entries(db, subject):
    pack = active_pack(db, subject, allow_unregistered=subject == "english")
    cards = {}
    if pack and pack.archive is not None:
        for key, path in pack.manifest.get("cards", {}).items():
            cards[key] = json.loads(pack.read(path))
    elif subject == "english":
        for release in methods.SKILL_RELEASES:
            root = methods.SKILL_ROOT / release
            for path in (root / "cards" if (root / "cards").is_dir() else root).glob("*.json"):
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and data.get("id") in methods.packaged_methods():
                    cards[data["id"]] = data
    prefix = subject + ":"
    rows = {}
    for key, card in cards.items():
        rows[key] = dict(key=key, title=card["title"], layer=card.get("layer", "kb_archive"),
                         body=card, revision=0, origin="内置", enabled=card.get("status") not in ("withdrawn","disputed"))
    for row in methods.list_methods(db):
        ext = row["external_id"]
        if ext.startswith(prefix):
            key = ext[len(prefix):]
        elif subject == "english" and ":" not in ext:
            key = ext
        else:
            continue
        previous = rows.get(key, {})
        rows[key] = dict(key=key, title=row["title"], layer=row["body"].get("layer", previous.get("layer", "kb_archive")),
                         body={**previous.get("body", {}), **row["body"]}, revision=row["revision"],
                         origin="本机修订", enabled=row["status"] not in ("withdrawn","disputed"))
    return list(rows.values())


def save(db, subject, key, body, revision, enabled):
    current = next((r for r in entries(db, subject) if r["key"] == key), None)
    if key and not current:
        raise ValueError("找不到此方法卡。")
    key = key or uuid4().hex
    ext = key if subject == "english" else subject + ":" + key
    ident = "method:" + ext
    title = str(body.get("title") or "").strip()
    if not title or not str(body.get("principle") or body.get("runtime_rule") or "").strip():
        raise ValueError("请填写标题和教学原则。")
    body.setdefault("principle", body.get("runtime_rule", ""))
    raw = json.dumps(body, ensure_ascii=False)
    status = "approved" if enabled else "withdrawn"
    now = timestamp()
    with connection(db) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT revision FROM teaching_method_cards WHERE id=?", (ident,)).fetchone()
        if (row[0] if row else 0) != revision:
            raise RecordConflictError("方法卡已在别处修改，请刷新。")
        if row:
            conn.execute("UPDATE teaching_method_cards SET title=?,body=?,status=?,revision=revision+1,updated_at=? WHERE id=?",
                         (title, raw, status, now, ident))
        else:
            conn.execute("""INSERT INTO teaching_method_cards(id,external_id,title,role,body,raw_json,source_path,
                         source_package_hash,status,revision,created_at,updated_at) VALUES(?,?,?,?,?,?,'','',?,1,?,?)""",
                         (ident, ext, title, key[0], raw, raw, status, now, now))
        methods._history(conn, ident, revision+1, raw, status, "老师保存", "teacher", now)
    return {"key": key, "revision": revision+1}
