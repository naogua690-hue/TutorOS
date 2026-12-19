"""Subject-scoped editable cards and immutable image assets."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import re
import json

from PIL import Image, ImageOps, UnidentifiedImageError

from tutoros.database import connection
from tutoros.students import timestamp
from tutoros.subjects import require_subject
from tutoros.teaching import clean_text


def create_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS teacher_catalog_points (
        id INTEGER PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES subjects(id),
        topic TEXT NOT NULL, name TEXT NOT NULL, UNIQUE(subject_id,topic,name))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS subject_assets (
        subject_id TEXT NOT NULL REFERENCES subjects(id), asset_id TEXT NOT NULL,
        sha256 TEXT NOT NULL, title TEXT NOT NULL, origin TEXT NOT NULL, image BLOB NOT NULL,
        created_at TEXT NOT NULL, facts TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(subject_id,asset_id), UNIQUE(subject_id,sha256))""")
    cols = {row[1] for row in conn.execute("PRAGMA table_info(subject_assets)")}
    if "facts" not in cols:
        conn.execute("ALTER TABLE subject_assets ADD COLUMN facts TEXT NOT NULL DEFAULT ''")
    conn.execute("""CREATE TABLE IF NOT EXISTS subject_asset_points (
        subject_id TEXT NOT NULL, asset_id TEXT NOT NULL, point_id TEXT NOT NULL,
        PRIMARY KEY(subject_id,asset_id,point_id),
        FOREIGN KEY(subject_id,asset_id) REFERENCES subject_assets(subject_id,asset_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS subject_memory_cards (
        id INTEGER PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES subjects(id), point_id TEXT NOT NULL,
        front TEXT NOT NULL, meaning TEXT NOT NULL, example TEXT NOT NULL, pitfall TEXT NOT NULL,
        created_at TEXT NOT NULL)""")
    conn.execute("""CREATE INDEX IF NOT EXISTS ix_subject_memory_cards_point
        ON subject_memory_cards(subject_id,point_id,id)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS subject_card_assignments(
        subject_id TEXT NOT NULL REFERENCES subjects(id), point_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL, memory_card_id INTEGER REFERENCES subject_memory_cards(id) ON DELETE SET NULL,
        PRIMARY KEY(subject_id,point_id,fingerprint))""")


def page_image(raw, *, page=1):
    if not 1 <= len(raw) <= 24 * 1024 * 1024:
        raise ValueError("请使用不超过 24 MB 的截图或 PDF。")
    if raw.startswith(b"%PDF-"):
        import pypdfium2 as pdfium

        from tutoros.qimport import PDF_LOCK

        try:
            with PDF_LOCK, pdfium.PdfDocument(raw) as pdf:
                if not 1 <= page <= len(pdf):
                    raise ValueError(f"请选择 PDF 第 1–{len(pdf)} 页。")
                with closing(pdf[page - 1]) as selected:
                    width, height = selected.get_size()
                    scale = min(300 / 72, 5600 / max(width, height))
                    with closing(selected.render(scale=scale)) as bitmap:
                        return bitmap.to_pil().convert("RGB")
        except pdfium.PdfiumError as exc:
            raise ValueError("PDF 无法读取，请核对文件与密码。") from exc
    try:
        with Image.open(BytesIO(raw)) as source:
            if source.format not in {"PNG", "JPEG", "WEBP"} or source.width * source.height > 36_000_000:
                raise ValueError("请使用 PNG、JPG 或 WebP，像素数不超过 3600 万。")
            return ImageOps.exif_transpose(source).convert("RGB")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError("截图无法读取。") from exc


def png(image):
    output = BytesIO()
    image.save(output, format="PNG", dpi=(300, 300), optimize=True)
    return output.getvalue()


def crop_image(image, box):
    left, top, right, bottom = box
    if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
        raise ValueError("裁剪框必须位于当前页内。")
    return png(image.crop(box))


def _normalize_facts(facts):
    if facts is None or facts == "":
        return []
    items = facts.splitlines() if isinstance(facts, str) else facts
    if not isinstance(items, (list, tuple)):
        raise ValueError("图形事实快照应为字符串或条目列表。")
    cleaned = []
    for item in items:
        text = clean_text(str(item), "图形事实", 200, required=False)
        if text and text not in cleaned:
            cleaned.append(text)
    if len(cleaned) > 20:
        raise ValueError("图形事实快照最多 20 条。")
    return cleaned


def _parse_facts(raw):
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return [raw.strip()] if isinstance(raw, str) and raw.strip() else []
    return [str(item) for item in data if str(item).strip()] if isinstance(data, list) else []


def _store_asset(conn, subject, title, origin, point, image, facts=None):
    title = clean_text(title, "素材标题", 160, required=True)
    origin = clean_text(origin, "素材来源", 300, required=True)
    require_subject(conn, subject)
    digest = sha256(image).hexdigest()
    asset_id = f"asset-{digest}"
    facts_list = _normalize_facts(facts)
    facts_json = json.dumps(facts_list, ensure_ascii=False) if facts_list else ""
    conn.execute("""INSERT INTO subject_assets(subject_id,asset_id,sha256,title,origin,image,created_at,facts)
        VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(subject_id,sha256) DO NOTHING""",
                 (subject, asset_id, digest, title, origin, image, timestamp(), facts_json))
    if facts_json:
        conn.execute("UPDATE subject_assets SET facts=? WHERE subject_id=? AND asset_id=? AND facts=''",
                     (facts_json, subject, asset_id))
    if point:
        conn.execute("""INSERT INTO subject_asset_points(subject_id,asset_id,point_id) VALUES (?,?,?)
                        ON CONFLICT DO NOTHING""", (subject, asset_id, point))
    return asset_id


def save_asset(db_path, subject, *, title, origin, point, image, facts=None):
    if image.startswith(b"%PDF-"):
        raise ValueError("保存题图前请把 PDF 页面裁为图片。")
    page_image(image)
    with connection(db_path) as conn:
        return _store_asset(conn, subject, title, origin, point, image, facts=facts)


def update_asset_facts(db_path, subject, asset_id, facts):
    facts_list = _normalize_facts(facts)
    facts_json = json.dumps(facts_list, ensure_ascii=False) if facts_list else ""
    with connection(db_path) as conn:
        cur = conn.execute(
            "UPDATE subject_assets SET facts=? WHERE subject_id=? AND asset_id=?",
            (facts_json, subject, asset_id),
        )
        if not cur.rowcount:
            raise ValueError("当前学科的锁定题图缺失或已损坏。")
    return facts_list


def get_asset(db_path, subject, asset_id):
    with connection(db_path) as conn:
        row = conn.execute("""SELECT * FROM subject_assets WHERE subject_id=? AND asset_id=?""",
                           (subject, asset_id)).fetchone()
    if row is None or sha256(row["image"]).hexdigest() != row["sha256"]:
        raise ValueError("当前学科的锁定题图缺失或已损坏。")
    data = dict(row)
    data["facts"] = _parse_facts(data.get("facts"))
    return data


def list_assets(db_path, subject, point=None, *, points=(), keyword='', limit=100, offset=0):
    with connection(db_path) as conn:
        rows = [dict(row) for row in conn.execute("""SELECT a.asset_id,a.sha256,a.title,a.origin,a.facts,
            (SELECT group_concat(t.point_id, '、') FROM subject_asset_points t
             WHERE (t.subject_id,t.asset_id)=(a.subject_id,a.asset_id)) AS points
            FROM subject_assets a WHERE a.subject_id=? AND (?='[]' OR EXISTS (
                SELECT 1 FROM subject_asset_points p WHERE p.subject_id=a.subject_id AND p.asset_id=a.asset_id AND p.point_id IN (SELECT value FROM json_each(?))))
            AND instr(lower(a.title || ' ' || a.origin || ' ' || a.asset_id),lower(?))>0
            ORDER BY a.created_at DESC, a.asset_id LIMIT ? OFFSET ?""", (subject, json.dumps([point] if point else points), json.dumps([point] if point else points), keyword, limit, offset))]
    for row in rows:
        row["facts"] = _parse_facts(row.get("facts"))
    return rows


def list_cards(db_path, subject, point=None, *, points=(), keyword='', limit=100, offset=0):
    with connection(db_path) as conn:
        return [dict(row) for row in conn.execute("""SELECT *,
            CASE WHEN EXISTS(SELECT 1 FROM subject_card_assignments a WHERE a.memory_card_id=subject_memory_cards.id)
                 THEN '未能唯一匹配，已归本单元首考点，请核对。' END AS assignment_warning FROM subject_memory_cards
            WHERE subject_id=? AND (?='[]' OR point_id IN (SELECT value FROM json_each(?))) AND
            instr(lower(front || ' ' || meaning || ' ' || example || ' ' || pitfall),lower(?))>0
            ORDER BY id DESC LIMIT ? OFFSET ?""", (subject, json.dumps([point] if point else points), json.dumps([point] if point else points), keyword, limit, offset))]


def save_card(db_path, subject, point, *, front, meaning, example, pitfall):
    fields = [clean_text(value, label, 2000, required=index < 2) for index, (label, value) in enumerate(
        zip(("正面", "释义或推导", "例句或应用", "易错坑"), (front, meaning, example, pitfall)))]
    with connection(db_path) as conn:
        require_subject(conn, subject)
        return conn.execute("""INSERT INTO subject_memory_cards(subject_id,point_id,front,meaning,example,pitfall,created_at)
            VALUES (?,?,?,?,?,?,?)""", (subject, point or "", *fields, timestamp())).lastrowid


def image_block(asset_id, alt):
    return {"type": "image", "storage": "subject_library", "asset_id": asset_id, "alt": alt}


def save_bank_item(db_path, subject, *, stem, options, answers, explanation, qtype, score, point, origin,
                   image=None, asset_id=None, alt="题图", verification=None, source_kind="teacher", facts=None):
    from tutoros.questions import save_questions_in_transaction

    if type(score) is not int or not 1 <= score <= 100:
        raise ValueError("单题分值须为 1–100 的整数。")
    if not answers:
        raise ValueError("请填写已核对的答案。")
    if not point:
        from tutoros.subject_adapters import point_labels
        matches = [ident for ident,label in point_labels(db_path,subject).items() if len(label)>1 and label in stem]
        if len(matches)==1:
            point=matches[0]
    if source_kind not in {"real", "teacher"}:
        raise ValueError("来源类型可以是真题或教师母题。")
    if image is not None:
        if image.startswith(b"%PDF-"):
            raise ValueError("保存题图前请把 PDF 页面裁为图片。")
        page_image(image)
    if image is not None and asset_id is not None:
        raise ValueError("请选择当前裁图或已保存素材。")
    origin = clean_text(origin, "题目来源", 300, required=True)
    alt = clean_text(alt, "题图名称", 160, required=True)
    if qtype == "fill" and not re.search(r"_{2,}", re.sub(r"\$[^$]*\$", "", stem)):
        stem += " ____"
    area = {"choice": "choice_grid", "fill": "blank_lines", "solution": "math_workspace"}.get(qtype)
    payload = {"schema_version": 1, "points_value": score, "origin": origin, "content": [], "answer_space": area}
    if verification:
        payload["verification"] = verification
    if qtype == "solution":
        criterion = clean_text(explanation, "采分依据", 3000, required=True)
        payload["rubric"] = {"max_points": score, "methods": [{"name": "参考解法",
            "steps": [{"id": "1", "criterion": criterion, "points": score}]}]}
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if image is not None:
            asset_id = _store_asset(conn, subject, alt, origin, point, image, facts=facts)
        if asset_id:
            payload["content"].append(image_block(asset_id, alt))
            snapshot = _normalize_facts(facts)
            if not snapshot:
                asset_row = conn.execute(
                    "SELECT facts FROM subject_assets WHERE subject_id=? AND asset_id=?",
                    (subject, asset_id),
                ).fetchone()
                if asset_row:
                    snapshot = _parse_facts(asset_row["facts"])
            if snapshot:
                payload["figure_facts"] = snapshot
            if not point:
                previous = conn.execute("SELECT point_id FROM subject_asset_points WHERE subject_id=? AND asset_id=? LIMIT 2",
                                        (subject,asset_id)).fetchall()
                if len(previous)==1:
                    point = previous[0][0]
        row = {"qtype": qtype, "stem": stem, "options": options, "answers": answers, "explanation": explanation,
               "points": [point] if point else [], "payload": payload}
        result = save_questions_in_transaction(conn, [row], subject_id=subject, source_kind=source_kind,
                                               trust="teacher", require_complete=True, allow_unclassified=True)
    return result["ids"][0], asset_id


def bind_asset(db_path, subject, question, asset_id, title, *, facts=None):
    from tutoros.questions import update_question

    payload = dict(question["payload"] or {"schema_version": 1})
    blocks = [block for block in payload.get("content", []) if block["type"] != "image"]
    if asset_id:
        asset = get_asset(db_path, subject, asset_id)
        blocks.append(image_block(asset_id, title))
        snapshot = _normalize_facts(facts) if facts is not None else asset["facts"]
        if snapshot:
            payload["figure_facts"] = snapshot
        else:
            payload.pop("figure_facts", None)
    else:
        payload.pop("figure_facts", None)
    payload["content"] = blocks
    payload.pop("asset_pack", None)
    return update_question(db_path, question["id"], {"payload": payload}, expected_revision=question["revision"],
                           subject_id=subject, trust=question["trust"])


def mixed_paper(db_path, subject, selected, *, minutes):
    from tutoros.questions import get_question

    sections = {"choice": "选择题", "fill": "填空题", "solution": "解答题"}
    items = []
    for question_id in selected:
        question = get_question(db_path, question_id, subject_id=subject)
        if not question or question["archived"]:
            raise ValueError("所选题目已变更，请重新选择。")
        payload = dict(question["payload"] or {}, subject_id=subject)
        items.append({**question, "points_value": payload.get("points_value", 1), "payload": payload})
    if not items:
        raise ValueError("请选择要组卷的题目。")
    from tutoros.questions import DRAW_TRUSTS
    if any(item["qtype"] not in sections or item["trust"] not in DRAW_TRUSTS or item["passage_id"] for item in items):
        raise ValueError("所选题目含整篇材料或未确认题，请重新选择独立题。")
    items.sort(key=lambda item: tuple(sections).index(item["qtype"]))
    return {"subject_id": subject, "kind": "试卷", "title": "题库混合练习", "math_items": items,
            "minutes": minutes, "sections": sections, "total_score": sum(item["points_value"] for item in items)}
