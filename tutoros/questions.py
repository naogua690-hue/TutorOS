"""题库：资料、语篇、题目、知识点标签与可信等级。

一道题 = 一个空或一个小题；语篇只存一次，每个空自带知识点标签。题目只作废、不删除。
AI 原创题默认是“未验证”，通过盲解验证或老师确认后才能升级；备课默认只用前三级。
"""
import hashlib
import json
import re

from tutoros.database import connection
from tutoros.exam_standard import bank_item_problems
from tutoros.knowledge import point_names
from tutoros.question_payload import validate_payload
from tutoros.students import timestamp
from tutoros.subjects import ENGLISH, require_subject
from tutoros.teaching import RecordConflictError

QTYPES = {"choice": "单选", "fill": "填空", "cloze": "完形", "reading": "阅读", "task": "任务型", "writing": "写作",
          "solution": "解答题"}
SOURCE_KINDS = {"real": "真题", "workbook": "作业本", "ai_original": "AI原创", "teacher": "老师自编"}
MATERIAL_KINDS = {"real_exam": "真题/试卷", "workbook": "作业本", "handout": "讲义", "ai_batch": "AI批次", "other": "其他"}
TRUST_LABELS = {"printed": "印刷答案", "teacher": "老师确认", "ai_verified": "AI盲解一致", "unverified": "未验证", "flagged": "存疑"}
TRUST_RANK = {name: i for i, name in enumerate(TRUST_LABELS)}
DRAW_TRUSTS = ("printed", "teacher", "ai_verified")  # 备课默认可用
OPEN_TYPES = ("task", "writing", "solution")  # 开放题必须老师确认
AMBIGUITY = "ambiguity_review"
LETTERS = "ABCDE"


class DuplicateMaterialError(Exception):
    def __init__(self, material_id):
        super().__init__("这份资料已经导入过。")
        self.material_id = material_id


def normalize(text: str) -> str:
    text = re.sub(r"^\s*\d+\s*[.．、)）]\s*", "", str(text or ""))
    return " ".join(text.replace("’", "'").split()).casefold()


def norm_option(text: str) -> str:
    """选项只做空白和大小写归一，不能去掉开头的数字：选项 “9.”“18.” 如果被当成题号会全变成空串。"""
    return " ".join(str(text or "").replace("’", "'").split()).casefold()


def fingerprint(question: dict, passage_body: str = "", *, passage_payload=None) -> str:
    parts = [question["qtype"], normalize(question["stem"]), [norm_option(o) for o in question.get("options", [])]]
    if passage_body:
        parts += [hashlib.sha256(normalize(passage_body).encode()).hexdigest()[:16], question.get("no")]
    if question.get("subject_id") not in (None, ENGLISH) or question.get("payload"):
        payload = question.get("payload") or {}
        parts.append([question.get("subject_id") or ENGLISH, payload.get("type_id"), payload.get("content")])
        if payload.get("asset_pack"):
            parts.append(payload["asset_pack"])
    if passage_payload:
        parts.append([passage_payload.get("content"), passage_payload.get("asset_pack"), question.get("no")])
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def blank_count(stem: str) -> int:
    """题干里有几个空（连续的下划线算一个）。"""
    return len(re.findall(r"_+", re.sub(r"\$[^$\n]+\$", "", stem)))


def _words(stem: str) -> set[str]:
    stem = re.sub(r"\([^)]*\)", " ", stem)  # 括号里的提示词不算
    return set(re.findall(r"[a-z]+", normalize(stem)))


def near_duplicate(a: str, b: str, *, threshold: float = 0.8) -> bool:
    """两个题干的单词集合高度重合（忽略括号提示、空格和标点）就算近似重复。"""
    wa, wb = _words(a), _words(b)
    if min(len(wa), len(wb)) < 4:
        return normalize(a) == normalize(b)
    return len(wa & wb) / len(wa | wb) >= threshold


def _clean(text, path, limit=6000):
    if not isinstance(text, str) or not text.strip() or len(text) > limit:
        raise ValueError(f"{path} 应为非空文字，最多{limit}字。")
    return text.strip()


def _payload_json(payload):
    return json.dumps(payload, ensure_ascii=False) if payload is not None else None


def _subject_pack(conn, subject_id, reference=None):
    from tutoros.subject_packs import Pack

    if reference is None:
        row = conn.execute("""SELECT p.manifest,p.manifest_sha256,p.archive FROM subjects s
            JOIN subject_packs p ON (p.id,p.version)=(s.pack_id,s.pack_version) WHERE s.id=?""", (subject_id,)).fetchone()
    else:
        row = conn.execute("""SELECT manifest,manifest_sha256,archive FROM subject_packs
            WHERE subject_id=? AND id=? AND version=? AND manifest_sha256=?""", (subject_id, *reference)).fetchone()
    return Pack(json.loads(row[0]), row[1], row[2]) if row else None


def _subject_points(conn, subject_id):
    pack = _subject_pack(conn, subject_id)
    local = {f"local-point-{ident}": name for ident, name in conn.execute(
        "SELECT id,name FROM teacher_catalog_points WHERE subject_id=?", (subject_id,))}
    if subject_id == ENGLISH and (pack is None or pack.archive is None):
        return {**point_names(), **local}
    points = {point["id"]: point["name"] for module in (pack.section("catalog", {}).get("modules", []) if pack else [])
              for point in module.get("points", [])}
    if pack:
        from tutoros.math_pack import PACK_ID
        if pack.manifest["id"] == PACK_ID:
            from tutoros.subject_catalog import math_chapter_points
            points.update(math_chapter_points())
    return {**points, **local}


def _pin_payload_assets(conn, subject_id, payload):
    if not payload:
        return
    images = [block for block in payload.get("content", []) if block["type"] == "image"]
    asset_ids = {block["asset_id"] for block in images if block.get("storage") != "subject_library"}
    for block in images:
        if block.get("storage") == "subject_library" and not conn.execute(
                "SELECT 1 FROM subject_assets WHERE subject_id=? AND asset_id=?", (subject_id, block["asset_id"])).fetchone():
            raise ValueError("题目引用了当前学科之外或已缺失的图形资产。")
    if asset_ids:
        pack = _subject_pack(conn, subject_id, payload.get("asset_pack"))
        if not pack or not asset_ids <= pack.manifest.get("assets", {}).keys():
            raise ValueError("题目引用了当前学科包未登记的图形资产。")
        payload["asset_pack"] = [pack.manifest["id"], pack.manifest["version"], pack.digest]


def validate_question(q, *, source_kind: str | None = None, subject_id=ENGLISH, valid_points=None, allow_unclassified=False) -> dict:
    """校验并规范一道题；只检查结构，不能证明答案正确。
    填空题：一个空时 answers 是“都算对的写法”；多个空时 answers 按空的顺序一一对应。"""
    if not isinstance(q, dict):
        raise ValueError("题目格式不正确。")
    where = f"第{q.get('no') or '?'}题"
    qtype = q.get("qtype")
    if qtype not in QTYPES:
        raise ValueError(f"{where}题型无效：{qtype}")
    payload = validate_payload(q.get("payload"), needs_solution=qtype == "solution")
    stem = _clean(q.get("stem"), where + "题干")
    options = q.get("options") or []
    if not isinstance(options, list) or len(options) > 5:
        raise ValueError(where + "选项应为最多5项的列表。")
    options = [_clean(re.sub(r"^\s*[A-E][.．、:：)]\s*", "", str(o)), where + "选项", 1000) for o in options]
    answers = q.get("answers", [])
    if not isinstance(answers, list):
        raise ValueError(where + "答案应为列表。")
    answers = [_clean(a, where + "答案", 1000) for a in answers]
    if qtype in ("choice", "cloze", "reading"):
        if not 2 <= len(options) <= 5:
            raise ValueError(f"{where}选择题需要2～5个选项。")
        if len({norm_option(o) for o in options}) != len(options):
            raise ValueError(where + "选项有重复。")
        if len(answers) != 1 or answers[0] not in LETTERS[:len(options)]:
            raise ValueError(f"{where}选择题答案应为一个选项字母（A～{LETTERS[len(options) - 1]}）。")
    elif qtype == "fill":
        spec = (payload or {}).get("answer_spec", {})
        if not answers and not spec:
            raise ValueError(where + "填空题至少要有1个可接受答案。")
        blanks = blank_count(stem)
        if blanks == 0 and not spec:
            stem = f"{stem} ____"
            blanks = 1
        elif blanks == 0:
            raise ValueError(where + "填空题题干应包含 ____ 空格。")
        if spec:
            if len(spec["blanks"]) != blanks:
                raise ValueError(where + "题干空数与答案结构不一致。")
        elif blanks > 1:
            # 一个题干里有多个空：answers 按空的顺序逐个给出，允许相同。
            if len(answers) != blanks:
                raise ValueError(f"{where}题干有{blanks}个空，答案应按顺序写{blanks}项，现在是{len(answers)}项。")
        elif len({normalize(a) for a in answers}) != len(answers):
            raise ValueError(where + "答案有重复。")  # 只有一个空时，answers 是“都算对”的写法，不应重复
    if isinstance(verification := (payload or {}).get("verification"), dict):
        from tutoros.math_calculation import verify_key

        values = [options[LETTERS.index(answers[0])]] if options and answers and answers[0] in LETTERS[:len(options)] else answers
        if q.get("bounded_verification"):
            from tutoros.sympy_eval import bounded_verify
            report = bounded_verify(verification, values)
        else:
            report = verify_key(verification, values)
        if report["status"] == "mismatch":
            raise ValueError(report["message"])
        payload["local_check"] = report
    difficulty = q.get("difficulty", 2)
    if type(difficulty) is not int or not 1 <= difficulty <= 3:
        raise ValueError(where + "难度应为1～3。")
    valid = point_names() if valid_points is None and subject_id == ENGLISH else valid_points or {}
    points = q.get("points")
    if not isinstance(points, list) or not (1 if subject_id == ENGLISH and not allow_unclassified else 0) <= len(points) <= 4:
        raise ValueError(where + "需要1～4个知识点标签。")
    unknown = [p for p in points if p not in valid]
    if unknown:
        raise ValueError(f"{where}知识点编号不存在：{'、'.join(map(str, unknown))}")
    tags = q.get("error_tags") or {}
    if not isinstance(tags, dict) or len(tags) > 8 or any(not isinstance(k, str) or not isinstance(v, str) for k, v in tags.items()):
        raise ValueError(where + "错因标签应为“错误选项/错答 → 错因”的字典（最多8项）。")
    return {"qtype": qtype, "stem": stem, "options": options, "answers": answers, "no": q.get("no"),
            **({"payload": payload} if payload is not None else {}),
            "explanation": str(q.get("explanation") or "").strip()[:3000], "difficulty": difficulty,
            "points": list(dict.fromkeys(points)), "error_tags": {k.strip(): v.strip() for k, v in tags.items()}}


# ---------- 资料 ----------

def get_material(db_path, material_id: int, *, subject_id=ENGLISH) -> dict | None:
    with connection(db_path) as conn:
        row = conn.execute("SELECT * FROM materials WHERE id=? AND coalesce(subject_id,'english')=?",
                           (material_id, subject_id)).fetchone()
    return dict(row) if row else None


def find_material_by_hash(db_path, file_hash: str, *, subject_id=ENGLISH) -> dict | None:
    with connection(db_path) as conn:
        row = conn.execute("SELECT * FROM materials WHERE file_hash=? AND coalesce(subject_id,'english')=?",
                           (file_hash, subject_id)).fetchone()
    return dict(row) if row else None


def list_materials(db_path, *, subject_id=ENGLISH) -> list[dict]:
    with connection(db_path) as conn:
        rows = conn.execute("""SELECT m.*, (SELECT COUNT(*) FROM questions q WHERE q.material_id=m.id AND q.archived=0) AS question_count,
            (SELECT COUNT(*) FROM material_notes n WHERE n.material_id=m.id) AS note_count
            FROM materials m WHERE coalesce(m.subject_id,'english')=? ORDER BY m.id DESC""", (subject_id,)).fetchall()
    return [dict(r) for r in rows]


def save_material(db_path, *, title, kind, file_hash, file_name="", region="", year="", grade="", source_note="",
                  page_count=0, status="pending", note="", subject_id=None) -> int:
    if kind not in MATERIAL_KINDS or status not in ("pending", "incomplete", "confirmed"):
        raise ValueError("资料类型或状态无效。")
    title = _clean(title, "资料标题", 200)
    now = timestamp()
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if subject_id is not None:
            require_subject(conn, subject_id)
        old = conn.execute("SELECT id FROM materials WHERE file_hash=? AND coalesce(subject_id,'english')=?",
                           (file_hash, subject_id or ENGLISH)).fetchone()
        if old:
            raise DuplicateMaterialError(old["id"])
        return conn.execute("""INSERT INTO materials(title,kind,region,year,grade,source_note,file_name,file_hash,page_count,status,note,created_at,updated_at,subject_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (title, kind, region.strip(), str(year).strip(), grade.strip(), source_note.strip(),
                                                      file_name, file_hash, int(page_count), status, note.strip(), now, now, subject_id)).lastrowid


def set_material_status(db_path, material_id: int, status: str, note: str = "", *, subject_id=ENGLISH) -> None:
    if status not in ("pending", "incomplete", "confirmed"):
        raise ValueError("资料状态无效。")
    with connection(db_path) as conn:
        if conn.execute("""UPDATE materials SET status=?, note=?, updated_at=?
                           WHERE id=? AND coalesce(subject_id,'english')=?""",
                        (status, note.strip(), timestamp(), material_id, subject_id)).rowcount != 1:
            raise ValueError("资料不存在。")


def save_notes(db_path, material_id: int, notes: list[dict], *, valid_points=None) -> int:
    """知识点讲解摘录：{page, title, points[], body}。points 必须是知识树里的编号（模块或细分点均可）。"""
    valid = valid_points if valid_points is not None else set(point_names()) | {p.split(".")[0] for p in point_names()}
    rows = []
    for n in notes:
        body = _clean(n.get("body"), "讲解摘录", 20000)
        points = [p for p in (n.get("points") or []) if p in valid]
        rows.append((material_id, int(n.get("page") or 0), str(n.get("title") or "").strip()[:200], json.dumps(points, ensure_ascii=False), body, timestamp()))
    with connection(db_path) as conn:
        conn.executemany("INSERT INTO material_notes(material_id,page,title,points,body,created_at) VALUES (?,?,?,?,?,?)", rows)
    return len(rows)


def notes_for_module(db_path, module_id: str, *, limit_chars: int = 12000, subject_id=ENGLISH) -> list[dict]:
    """某模块相关的讲解摘录（标签是该模块或其细分点），用于起草讲解卡。"""
    with connection(db_path) as conn:
        rows = conn.execute("""SELECT n.*, m.title AS material_title FROM material_notes n JOIN materials m ON m.id=n.material_id
            WHERE coalesce(m.subject_id,'english')=? ORDER BY n.id""", (subject_id,)).fetchall()
    result, used = [], 0
    for r in rows:
        points = json.loads(r["points"])
        if any(p == module_id or p.startswith(module_id + ".") for p in points):
            if used + len(r["body"]) > limit_chars:
                break
            used += len(r["body"])
            result.append({"material": r["material_title"], "page": r["page"], "title": r["title"], "body": r["body"]})
    return result


# ---------- 题目 ----------

def save_questions(db_path, questions: list[dict], *, material_id: int | None = None, passage: dict | None = None,
                   source_kind: str, trust: str = "unverified", verify_info: dict | None = None,
                   require_complete=False, subject_id=None) -> dict:
    """一次事务保存同一语篇（或无语篇）下的若干题。指纹重复的跳过。返回 {added, duplicate, ids}。
    每道题可用自己的 "trust" 和 "verify_info"（导入时逐题不同），没有就用统一参数。"""
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return save_questions_in_transaction(conn, questions, material_id=material_id, passage=passage,
                                             source_kind=source_kind, trust=trust, verify_info=verify_info,
                                             require_complete=require_complete, subject_id=subject_id)


def save_questions_in_transaction(conn, questions, *, source_kind, material_id=None, passage=None,
                                  trust="unverified", verify_info=None, require_complete=False, fingerprint_scope="",
                                  subject_id=None, allow_unclassified=False):
    if source_kind not in SOURCE_KINDS or trust not in TRUST_LABELS:
        raise ValueError("题目来源或可信等级无效。")
    scope = subject_id or ENGLISH
    if subject_id is not None:
        require_subject(conn, subject_id)
    if material_id is not None:
        related = conn.execute("SELECT subject_id FROM materials WHERE id=?", (material_id,)).fetchone()
        if related is None or (related[0] or ENGLISH) != scope:
            raise ValueError("题目所用资料不属于当前学科。")
    valid = _subject_points(conn, scope)
    cleaned = [validate_question(q, subject_id=scope, valid_points=valid, allow_unclassified=allow_unclassified) for q in questions]
    for question in cleaned:
        _pin_payload_assets(conn, scope, question.get("payload"))
    levels = [q.get("trust", trust) for q in questions]
    if any(level not in TRUST_LABELS for level in levels):
        raise ValueError("题目可信等级无效。")
    infos = [q.get("verify_info", verify_info) for q in questions]
    passage_payload = validate_payload(passage.get("payload")) if passage else None
    _pin_payload_assets(conn, scope, passage_payload)
    passage_body = (_clean(passage.get("body"), "共享题面", 30000) if passage and not passage_payload
                    else (passage or {}).get("body", ""))
    now = timestamp()
    added, duplicate, ids = 0, 0, []
    passage_id = None
    for index, (q, level_in, info) in enumerate(zip(cleaned, levels, infos)):
        fp = fingerprint({**q, "subject_id": scope}, passage_body, passage_payload=passage_payload)
        if fingerprint_scope:
            fp = hashlib.sha256(f"{fingerprint_scope}:{index}:{fp}".encode()).hexdigest()
        if conn.execute("SELECT 1 FROM questions WHERE fingerprint=?", (fp,)).fetchone():
            if require_complete:
                raise ValueError("整批含有重复题，未保存。")
            duplicate += 1
            continue
        if passage and passage_id is None:
            passage_id = conn.execute("""INSERT INTO passages(material_id,kind,body,created_at,subject_id,payload)
                                         VALUES (?,?,?,?,?,?)""",
                                      (material_id, passage.get("kind", "other"), passage_body, now, subject_id,
                                       _payload_json(passage_payload))).lastrowid
        # 开放题没法盲解，一律不低于“未验证”，不会因为批量导入变成已验证。
        level = "unverified" if q["qtype"] in OPEN_TYPES and level_in == "ai_verified" else level_in
        if scope == ENGLISH and level in DRAW_TRUSTS and (problem := bank_item_problems({**q, "passage_body": passage_body})):
            if require_complete:
                raise ValueError(problem)
            level = "flagged"
        qid = conn.execute("""INSERT INTO questions(material_id,passage_id,no,qtype,stem,options,answers,explanation,difficulty,source_kind,
            trust,verify_info,error_tags,fingerprint,created_at,updated_at,subject_id,payload)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (material_id, passage_id, q["no"], q["qtype"], q["stem"], json.dumps(q["options"], ensure_ascii=False),
             json.dumps(q["answers"], ensure_ascii=False), q["explanation"], q["difficulty"], source_kind, level,
             json.dumps(info, ensure_ascii=False) if info else "", json.dumps(q["error_tags"], ensure_ascii=False), fp, now, now,
             subject_id, _payload_json(q.get("payload")))).lastrowid
        conn.executemany("INSERT INTO question_points(question_id,point_id) VALUES (?,?)", [(qid, p) for p in q["points"]])
        added += 1
        ids.append(qid)
        if source_kind == "ai_original" and isinstance(info,dict) and info.get("origin") == "generate":
            if conn.execute("select 1 from sqlite_master where type='table' and name='question_metadata'").fetchone():
                group = info.get("unit_group_id")
                group = f"gen-{material_id}-{group}" if isinstance(group,str) and group.strip() else None
                conn.execute("INSERT INTO question_metadata(question_id,unit_group_id,difficulty) VALUES(?,?,?)",
                             (qid,group,info.get("difficulty")))
    return {"added": added, "duplicate": duplicate, "ids": ids}


def _row_to_question(row, points):
    q = dict(row)
    for key, default in (("options", []), ("answers", []), ("error_tags", {})):
        q[key] = json.loads(q[key]) if q[key] else default
    q["verify_info"] = json.loads(q["verify_info"]) if q["verify_info"] else None
    q["points"] = points.get(q["id"], [])
    for key in ("payload", "passage_payload"):
        if key in q:
            q[key] = json.loads(q[key]) if q[key] else None
    return q


def list_questions(db_path, *, module_id=None, point_id=None, qtype=None, trusts=None, source_kind=None,
                   material_id=None, include_archived=False, limit=200, offset=0, subject_id=ENGLISH, keyword="", point_ids=(), images_only=False, count_only=False) -> list[dict] | int:
    clauses, params = ["coalesce(q.subject_id,'english')=?"], [subject_id]
    if keyword:
        clauses.append("instr(lower(q.stem), lower(?)) > 0")
        params.append(keyword)
    if point_id:
        clauses.append("q.id IN (SELECT question_id FROM question_points WHERE point_id=?)"); params.append(point_id)
    elif module_id:
        clauses.append("q.id IN (SELECT question_id FROM question_points WHERE point_id=? OR point_id LIKE ?)")
        params += [module_id, module_id + ".%"]
    if point_ids:
        placeholders = ",".join("?" for _ in point_ids)
        clauses.append(f"q.id IN (SELECT question_id FROM question_points WHERE point_id IN ({placeholders}))")
        params.extend(point_ids)
    if images_only:
        clauses.append("""EXISTS (SELECT 1 FROM json_each(q.payload, '$.content') b
                        WHERE json_extract(b.value, '$.type')='image')""")
    for column, value in (("q.qtype", qtype), ("q.source_kind", source_kind), ("q.material_id", material_id)):
        if value:
            clauses.append(column + "=?"); params.append(value)
    if trusts:
        clauses.append("q.trust IN (%s)" % ",".join("?" * len(trusts))); params += list(trusts)
    if not include_archived:
        clauses.append("q.archived=0")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with connection(db_path) as conn:
        if count_only:
            return conn.execute("SELECT count(*) FROM questions q" + where, params).fetchone()[0]
        rows = conn.execute(f"""SELECT q.*, p.body AS passage_body, p.kind AS passage_kind, p.payload AS passage_payload FROM questions q
            LEFT JOIN passages p ON p.id=q.passage_id{where} ORDER BY q.material_id, q.passage_id, q.no, q.id LIMIT ? OFFSET ?""",
                            (*params, int(limit), int(offset))).fetchall()
        ids = [r["id"] for r in rows]
        points: dict[int, list[str]] = {}
        if ids:
            for r in conn.execute("SELECT question_id, point_id FROM question_points WHERE question_id IN (%s) ORDER BY point_id" % ",".join("?" * len(ids)), ids):
                points.setdefault(r["question_id"], []).append(r["point_id"])
    return [_row_to_question(r, points) for r in rows]


def iter_questions(db_path, **filters):
    """遍历所有符合筛选的题，单次查询保持在 SQLite 参数上限内。"""
    offset = 0
    while True:
        page = list_questions(db_path, limit=500, offset=offset, **filters)
        yield from page
        if len(page) < 500:
            return
        offset += len(page)


def get_question(db_path, question_id: int, *, subject_id=ENGLISH) -> dict | None:
    with connection(db_path) as conn:
        return read_question(conn, question_id, subject_id=subject_id)


def read_question(conn, question_id: int, *, subject_id=ENGLISH) -> dict | None:
    row = conn.execute("""SELECT q.*, p.body AS passage_body, p.kind AS passage_kind,p.payload AS passage_payload FROM questions q
        LEFT JOIN passages p ON p.id=q.passage_id WHERE q.id=? AND coalesce(q.subject_id,'english')=?""",
                       (question_id, subject_id)).fetchone()
    if row is None:
        return None
    points = {question_id: [r[0] for r in conn.execute("SELECT point_id FROM question_points WHERE question_id=? ORDER BY point_id", (question_id,))]}
    return _row_to_question(row, points)


def ambiguity_review(question):
    return (question.get("verify_info") or {}).get(AMBIGUITY) or {}


def unresolved_alternatives(question):
    accepted = {norm_option(answer) for answer in question["answers"]}
    found = {norm_option(item["alternative"]): item["alternative"]
             for item in ambiguity_review(question).get("findings", [])}
    return [answer for normalized, answer in found.items() if normalized not in accepted]


def update_question(db_path, question_id: int, fields: dict, *, expected_revision: int, trust: str | None = None,
                    verify_info: dict | None = None, subject_id=ENGLISH) -> int:
    """老师编辑题目。fields 同 validate_question 的输入（qtype/stem/options/answers/points…）。保存后默认升为“老师确认”。"""
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return update_question_in_transaction(conn, question_id, fields, expected_revision=expected_revision,
                                              trust=trust, verify_info=verify_info, subject_id=subject_id)


def update_question_in_transaction(conn, question_id, fields, *, expected_revision, trust=None, verify_info=None, subject_id=ENGLISH):
    current = read_question(conn, question_id, subject_id=subject_id)
    if current is None:
        raise ValueError("题目不存在。")
    if current["revision"] != expected_revision:
        raise RecordConflictError("题目已在别处修改，请刷新后再编辑；本次内容未保存。")
    merged = {**{k: current[k] for k in ("qtype", "stem", "options", "answers", "no", "explanation", "difficulty", "points",
                                         "error_tags", "payload")}, **fields}
    clean = validate_question(merged, subject_id=subject_id, valid_points=_subject_points(conn, subject_id),
                              allow_unclassified=not current["points"])
    _pin_payload_assets(conn, subject_id, clean.get("payload"))
    new_trust = trust or "teacher"
    if new_trust not in TRUST_LABELS:
        raise ValueError("可信等级无效。")
    if hold := ambiguity_review(current):
        changed = (normalize(clean["stem"]) != normalize(current["stem"])
                   or clean["qtype"] != current["qtype"]
                   or list(map(norm_option, clean["options"])) != list(map(norm_option, current["options"]))
                   or list(map(norm_option, clean["answers"])) != list(map(norm_option, current["answers"]))
                   or (clean["qtype"] in OPEN_TYPES and normalize(clean["explanation"]) != normalize(current["explanation"])))
        if changed:
            history = [*hold.get("recheck_history", []), *([hold["recheck"]] if hold.get("recheck") else [])]
            hold = {**hold, "state": "awaiting_recheck", "edited_revision": expected_revision + 1,
                    "recheck_history": history}
            hold.pop("recheck", None)
            new_trust = "unverified"
        elif hold["state"] in ("needs_revision", "awaiting_recheck"):
            new_trust = current["trust"]
        verify_info = {**(current.get("verify_info") or {}), **(verify_info or {}), AMBIGUITY: hold}
        if changed:
            for key in ("blind_solve", "manual_open_recheck"):
                verify_info.pop(key, None)
    fp = fingerprint({**clean, "subject_id": subject_id}, current.get("passage_body") or "",
                     passage_payload=current.get("passage_payload"))
    if subject_id == ENGLISH and new_trust in DRAW_TRUSTS and (problem := bank_item_problems({**clean, "passage_body": current["passage_body"]})):
        raise ValueError(problem + " 请修订并重新审题。")
    clash = conn.execute("SELECT id FROM questions WHERE fingerprint=? AND id<>?", (fp, question_id)).fetchone()
    if clash:
        raise ValueError(f"修改后与题库中的 #{clash['id']} 重复。")
    cursor = conn.execute("""UPDATE questions SET qtype=?,stem=?,options=?,answers=?,explanation=?,difficulty=?,error_tags=?,fingerprint=?,
        trust=?,payload=?,verify_info=CASE WHEN ? THEN ? ELSE verify_info END,revision=revision+1,updated_at=? WHERE id=? AND revision=?""",
        (clean["qtype"], clean["stem"], json.dumps(clean["options"], ensure_ascii=False), json.dumps(clean["answers"], ensure_ascii=False),
         clean["explanation"], clean["difficulty"], json.dumps(clean["error_tags"], ensure_ascii=False), fp, new_trust,
         _payload_json(clean.get("payload")),
         verify_info is not None, json.dumps(verify_info, ensure_ascii=False) if verify_info else "", timestamp(), question_id, expected_revision))
    if cursor.rowcount != 1:
        raise RecordConflictError("题目已在别处修改，请刷新后再编辑；本次内容未保存。")
    conn.execute("DELETE FROM question_points WHERE question_id=?", (question_id,))
    conn.executemany("INSERT INTO question_points(question_id,point_id) VALUES (?,?)", [(question_id, p) for p in clean["points"]])
    return expected_revision + 1


def set_trust(db_path, question_id: int, trust: str, *, expected_revision: int, verify_info: dict | None = None, subject_id=ENGLISH) -> int:
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return set_trust_in_transaction(conn, question_id, trust, expected_revision=expected_revision, verify_info=verify_info, subject_id=subject_id)


def set_trust_in_transaction(conn, question_id, trust, *, expected_revision, verify_info=None, subject_id=ENGLISH):
    if trust not in TRUST_LABELS:
        raise ValueError("可信等级无效。")
    question = read_question(conn, question_id, subject_id=subject_id)
    if not question or question["revision"] != expected_revision:
        raise RecordConflictError("题目已在别处修改或不存在，请刷新后重试。")
    if trust in DRAW_TRUSTS:
        if problem := bank_item_problems(question):
            raise ValueError(problem + " 请修订并重新审题。")
    if hold := ambiguity_review(question):
        if trust in DRAW_TRUSTS and hold["state"] != "resolved":
            if hold["state"] != "awaiting_recheck":
                raise ValueError("这道题已因歧义暂停使用，请先修改题面或判分规则。")
            proof = _ambiguity_recheck(question, trust, verify_info or {})
            hold = {**hold, "state": "resolved", "recheck": {"revision": expected_revision, **proof}}
        if hold["state"] == "needs_revision" and trust == "unverified":
            raise ValueError("请先修改有歧义的题面、答案或判分规则。")
        verify_info = {**(question.get("verify_info") or {}), **(verify_info or {}), AMBIGUITY: hold}
    cursor = conn.execute("""UPDATE questions SET trust=?,verify_info=CASE WHEN ? THEN ? ELSE verify_info END,revision=revision+1,updated_at=?
        WHERE id=? AND revision=?""", (trust, verify_info is not None, json.dumps(verify_info, ensure_ascii=False) if verify_info else "",
                                      timestamp(), question_id, expected_revision))
    if cursor.rowcount != 1:
        raise RecordConflictError("题目已在别处修改或不存在，请刷新后重试。")
    return expected_revision + 1


def _ambiguity_recheck(question, trust, info):
    if question["qtype"] in OPEN_TYPES and trust == "teacher":
        review = info.get("manual_open_recheck") or {}
        if (review.get("revision") == question["revision"] and str(review.get("work") or "").strip()
                and str(review.get("reason") or "").strip()):
            return {"method": "teacher_open", "work": review["work"], "reason": review["reason"]}
        raise ValueError("请先记录独立作答和新评分规则的核对结果。")
    if trust == "ai_verified" and question["qtype"] not in OPEN_TYPES:
        from tutoros.prompts.objective_review import checked_alternative, rendered_objective_surface
        from tutoros.qgen import answers_match

        solve = info.get("blind_solve") or {}
        names, got = solve.get("models"), solve.get("answers")
        if (isinstance(names, list) and all(isinstance(name, str) and name.strip() for name in names)
                and len({name.strip().casefold() for name in names}) >= 2
                and isinstance(got, dict) and set(got) == set(names) and solve.get("revision") == question["revision"]
                and solve.get("expected") == question["answers"] and solve.get("doubts") == {}
                and all(answers_match(question, value) for value in got.values())):
            if question["qtype"] == "fill" and blank_count(question["stem"]) == 1:
                expected = set(map(normalize, question["answers"]))
                if any(set(map(normalize, value if isinstance(value, list) else [value])) - expected for value in got.values()):
                    raise ValueError("新版本仍有未收录的可接受答案。")
            elif question["options"] and any(isinstance(value, list) and len(value) != 1 for value in got.values()):
                raise ValueError("新版本仍未锁定唯一选项。")
            accepted = {norm_option(answer) for answer in question["answers"]}
            visible = rendered_objective_surface(question)

            def excludes(raw, model):
                answer = got[model]
                proof = checked_alternative(visible, raw, answer if isinstance(answer, list) else [answer])
                if proof["verdict"] != "excluded" or norm_option(proof["alternative"]) in accepted:
                    raise ValueError("新版本仍有未能排除的替代答案。")
                return proof

            counters = solve.get("counterchecks") or {}
            reported = solve.get("reported_checks") or {}
            excluded = {norm_option(excludes(counters.get(model), model)["alternative"]) for model in names}
            for alternative in unresolved_alternatives(question):
                key = norm_option(alternative)
                if key not in excluded and norm_option(excludes(reported.get(key), names[-1])["alternative"]) != key:
                    raise ValueError("尚未核对原先上报的另一种答案。")
            return {"method": "dual_blind", "models": names}
    raise ValueError("新版本须经两个不同模型独立盲解通过，才恢复到默认题库。")


def set_archived(db_path, question_id: int, archived: bool, *, expected_revision: int) -> int:
    with connection(db_path) as conn:
        cursor = conn.execute("UPDATE questions SET archived=?,revision=revision+1,updated_at=? WHERE id=? AND revision=?",
                              (int(archived), timestamp(), question_id, expected_revision))
        if cursor.rowcount != 1:
            raise RecordConflictError("题目已在别处修改或不存在，请刷新后重试。")
    return expected_revision + 1


def coverage(db_path, *, subject_id=ENGLISH) -> dict[str, dict]:
    """每个细分点的题数，按可信等级分：{point_id: {trust: n, 'total': n}}。只统计未作废的题。"""
    result: dict[str, dict] = {}
    with connection(db_path) as conn:
        for r in conn.execute("""SELECT qp.point_id, q.trust, COUNT(*) AS n FROM question_points qp JOIN questions q ON q.id=qp.question_id
            WHERE q.archived=0 AND coalesce(q.subject_id,'english')=? GROUP BY qp.point_id, q.trust""", (subject_id,)):
            entry = result.setdefault(r["point_id"], {"total": 0})
            entry[r["trust"]] = r["n"]
            entry["total"] += r["n"]
    return result


def review_queue(db_path, *, sample=False, limit=10, subject_id=ENGLISH) -> tuple[int, list[dict]]:
    state = "json_extract(NULLIF(q.verify_info,''),'$.ambiguity_review.state')"
    criteria = f"(q.trust='flagged' OR (q.trust='unverified' AND {state}='awaiting_recheck'))"
    sort = f"CASE WHEN {state} IN ('needs_revision','awaiting_recheck') THEN 0 ELSE 1 END, id"
    if sample:
        criteria = "q.trust='ai_verified' AND q.source_kind='ai_original' AND q.id % 10 = 0"
        sort = "id"
    where = " WHERE q.archived=0 AND coalesce(q.subject_id,'english')=? AND " + criteria
    with connection(db_path) as conn:
        count = conn.execute("SELECT count(*) FROM questions q" + where, (subject_id,)).fetchone()[0]
        ids = [row[0] for row in conn.execute("SELECT id FROM questions q" + where + f" ORDER BY {sort} LIMIT ?",
                                            (subject_id, limit))]
    return count, [question for qid in ids if (question := get_question(db_path, qid, subject_id=subject_id))]
