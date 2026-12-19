"""历史回顾与分析复盘：有依据的文字记录、版本检查和可恢复作废。"""
from datetime import date
import json
import re
from uuid import uuid4

from tutoros.catalog import STAGES
from tutoros.database import connection
from tutoros.students import StudentNotFoundError, timestamp

SUBJECTS = tuple(dict.fromkeys(subject for stage in STAGES.values() for subject in stage["subjects"]))
REVIEW_TABLES = {"history": "history_reviews", "analysis": "analysis_reviews"}
HISTORY_FIELDS = {
    "title": "阶段标题", "period": "回顾时期", "start_month": "开始月份（可选）",
    "end_month": "结束月份（可选）", "certainty": "时间准确程度", "source": "资料来源与可靠程度",
    "starting_point": "当时的学习起点", "content": "教过的内容与进度",
    "progress": "可观察到的变化与进步", "difficulties": "持续困难",
    "homework": "作业执行情况", "examples": "具体例子与依据", "unknowns": "未知或待核实事项",
}
ANALYSIS_FIELDS = {
    "title": "复盘标题", "analysis_date": "分析日期", "period": "参考时期与记录",
    "summary": "现状概括 / 已核对复盘全文", "evidence": "事实与证据",
    "hypotheses": "可能原因与待验证判断", "adjustments": "教学调整",
    "goals": "未来 2～4 次课的短期目标", "follow_up": "下次复盘关注点",
    "private_notes": "教师内部备注（不用于家长反馈）",
}


class RecordConflictError(ValueError):
    pass


def clean_text(value, label, limit=6000, required=False):
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是文字。")
    value = value.strip()
    if required and not value:
        raise ValueError(f"请填写{label}。")
    if len(value) > limit:
        raise ValueError(f"{label}最多允许 {limit} 个字符。")
    return value


def valid_date(value, label):
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError(f"{label}请使用有效的 YYYY-MM-DD 日期。") from None
    if parsed.isoformat() != value or parsed > date.today():
        raise ValueError(f"{label}不能是未来日期，请记录真实发生的情况。")
    return value


def valid_subject(subject):
    if subject not in SUBJECTS:
        raise ValueError("请选择有效学科。")
    return subject


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def student_snapshot(conn, student_id):
    row = conn.execute("SELECT id, name, school_stage, grade, textbook FROM students WHERE id=?", (student_id,)).fetchone()
    if row is None:
        raise StudentNotFoundError("该学生档案已不存在，请刷新后重试。")
    return dict(row)


def validate_review(kind, body):
    if kind not in REVIEW_TABLES or not isinstance(body, dict):
        raise ValueError("记录类型或内容无效。")
    fields = HISTORY_FIELDS if kind == "history" else ANALYSIS_FIELDS
    allowed = set(fields) | {"quick_note"} | ({"confirmed"} if kind == "analysis" else set())
    if set(body) - allowed:
        raise ValueError("记录包含未知字段。")
    required = {"title", "period", "source"} if kind == "history" else {"title", "summary", "period"}
    result = {key: clean_text(body.get(key, ""), label, 16000 if key == "summary" else 6000,
                              required=key in required)
              for key, label in fields.items()}
    if "quick_note" in body:
        result["quick_note"] = clean_text(body["quick_note"], "合并速记", 100000)
    if kind == "history":
        if result["certainty"] not in ("约略", "明确"):
            raise ValueError("请选择时间准确程度。")
        for key in ("start_month", "end_month"):
            if result[key]:
                if not re.fullmatch(r"\d{4}-\d{2}", result[key]):
                    raise ValueError("可选月份请使用 YYYY-MM 格式。")
                valid_date(result[key] + "-01", "回顾月份")
        if result["start_month"] and result["end_month"] and result["start_month"] > result["end_month"]:
            raise ValueError("开始月份不能晚于结束月份。")
        if not result.get("quick_note") and not any(result[key] for key in ("starting_point", "content", "progress", "difficulties", "homework", "examples")):
            raise ValueError("请至少填写一项真实回顾内容。")
    else:
        valid_date(result["analysis_date"], "分析日期")
        if body.get("confirmed") is not True:
            raise ValueError("请先核对事实与措辞，再勾选复盘确认。")
        result["confirmed"] = True
    return result


def save_review(db_path, kind, student_id, subject, body, *, record_id=None,
                expected_revision=None, request_token=None):
    body = validate_review(kind, body)
    subject = valid_subject(subject)
    table = REVIEW_TABLES[kind]
    now = timestamp()
    day = body["analysis_date"] if kind == "analysis" else date.today().isoformat()
    encoded = json_text(body)
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        snapshot = student_snapshot(conn, student_id)
        scope = conn.execute("SELECT id FROM subjects WHERE name=?", (subject,)).fetchone()
        subject_id = scope[0] if scope else None
        if record_id is None:
            token = request_token or uuid4().hex
            old = conn.execute(f"SELECT * FROM {table} WHERE request_token=?", (token,)).fetchone()
            if old:
                if old["student_id"] != student_id or old["subject"] != subject or old["body"] != encoded:
                    raise RecordConflictError("此提交已保存，请刷新查看后再新增。")
                return old["id"]
            cursor = conn.execute(f"""INSERT INTO {table}
                (student_id, subject, record_date, body, snapshot, request_token, created_at, updated_at, subject_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (student_id, subject, day, encoded, json_text(snapshot), token, now, now, subject_id))
            return cursor.lastrowid
        # 原背景快照不随当前档案变化。通过 revision 阻止旧页面覆盖新内容。
        cursor = conn.execute(f"""UPDATE {table} SET subject=?, subject_id=?, body=?, record_date=?,
            revision=revision+1, updated_at=? WHERE id=? AND student_id=? AND revision=? AND archived=0""",
            (subject, subject_id, encoded, day if kind == "analysis" else get_review_date(conn, table, record_id),
             now, record_id, student_id, expected_revision))
        if cursor.rowcount != 1:
            raise RecordConflictError("记录已被修改或作废，请取消编辑、刷新后重试；本次内容未保存。")
        return record_id


def get_review_date(conn, table, record_id):
    row = conn.execute(f"SELECT record_date FROM {table} WHERE id=?", (record_id,)).fetchone()
    return row[0] if row else ""


def list_reviews(db_path, kind, student_id, subject="", include_archived=False):
    table = REVIEW_TABLES[kind]
    clauses, params = ["student_id=?"], [student_id]
    if subject:
        clauses.append("subject=?")
        params.append(subject)
    if not include_archived:
        clauses.append("archived=0")
    with connection(db_path) as conn:
        rows = conn.execute(f"SELECT * FROM {table} WHERE {' AND '.join(clauses)} ORDER BY record_date DESC, id DESC", params).fetchall()
    return [decode_record(row) for row in rows]


def decode_record(row):
    result = dict(row)
    result["body"] = json.loads(result["body"])
    if "snapshot" in result:
        result["snapshot"] = json.loads(result["snapshot"])
    return result


def set_archived(db_path, kind, record_id, archived, expected_revision):
    tables = {**REVIEW_TABLES, "lesson": "lessons"}
    if kind not in tables or not isinstance(archived, bool):
        raise ValueError("作废或恢复操作无效。")
    with connection(db_path) as conn:
        cursor = conn.execute(f"""UPDATE {tables[kind]} SET archived=?, revision=revision+1, updated_at=?
            WHERE id=? AND revision=? AND archived=?""",
            (int(archived), timestamp(), record_id, expected_revision, int(not archived)))
        if cursor.rowcount != 1:
            raise RecordConflictError("记录状态已变化，请刷新后重试。")
