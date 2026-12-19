"""Preview an intake locally or with an explicitly requested model call."""
import json
import re

from tutoros.catalog import STAGES
from tutoros.database import connection
from tutoros.students import StudentProfile, insert_student
from tutoros.teaching import clean_text, json_text
from tutoros.students import timestamp

GRADES = {grade: stage for stage, info in STAGES.items() for grade in info["grades"]}
ALIASES = {"初一": "七年级", "初二": "八年级", "初三": "九年级",
           "高一": "高中一年级", "高二": "高中二年级", "高三": "高中三年级"}


_INTRO = re.compile(r"^([^，,；;、\s]{1,24})[\s，,；;]+(" +
                    "|".join(map(re.escape, sorted((*GRADES, *ALIASES), key=len, reverse=True))) +
                    r")(?:[\s，,；;]+|$)(.*)$")


def parse_students(text):
    clean_text(text, "学生资料", 15000, required=True)
    lines = [line for line in text.splitlines() if line.strip()]
    if not 1 <= len(lines) <= 20:
        raise ValueError("请每行写一位学生，每次最多 20 位。")
    rows = []
    for line in lines:
        if intro := _INTRO.fullmatch(line.strip()):
            name, grade, rest = intro.groups()
            fields = re.split(r"[,，\s;；]+", rest, maxsplit=1)
            subjects = fields[0]
            summary = fields[1] if len(fields) > 1 else ""
            if subjects.startswith(("学生", "基础", "孩子", "目前", "平时")) or len(subjects) > 20:
                subjects, summary = "", rest
            rows.append(dict(name=name,grade=ALIASES.get(grade,grade),subjects=subjects,summary=summary))
            continue
        parts = re.split(r"[,，\t;；]", line.strip(), maxsplit=3)
        if len(parts) == 1:
            parts = re.split(r"\s+", line.strip(), maxsplit=3)
        name, grade, subjects, summary = (parts + [""] * 4)[:4]
        name, grade, subjects, summary = (value.strip() for value in (name, grade, subjects, summary))
        rows.append({"name": name, "grade": ALIASES.get(grade, grade), "subjects": subjects, "summary": summary})
    return rows


def match_course(db, course, source, rows):
    """Use an explicitly named installed course, keeping separate subjects in a mixed intake."""
    from tutoros.subject_adapters import catalog
    if not course or course not in source:
        return
    with connection(db) as conn:
        subject = conn.execute("SELECT id FROM subjects WHERE name=?", (course,)).fetchone()
    if not subject:
        return
    lines = [line.strip() for line in source.splitlines() if line.strip()]
    if len(lines) != len(rows):
        return
    branches = {m.get("discipline") for m in catalog(db,subject[0]).get("modules",[])}
    if "道德与法治" in branches:
        branches.add("道法")
    for line, row in zip(lines,rows):
        if row["name"] not in line or course not in line:
            continue
        others = [s for s in re.split("[、,/， ]+",row["subjects"]) if s and s not in branches and s != course]
        row["subjects"] = "、".join([course,*others])


def preview_students(db_path, text, *, use_ai=False):
    if not use_ai:
        return parse_students(text)
    original = clean_text(text, "学生资料", 15000, required=True)
    from tutoros.ai_task import AITaskError, run_json_task
    from tutoros.library_jobs import _client
    from tutoros.llm import LLMError
    from tutoros.prep import replace_text

    with connection(db_path) as conn:
        names = {row[0]: f"已建学生{index:03}" for index, row in enumerate(
            conn.execute("SELECT DISTINCT name FROM students ORDER BY name"), 1)}
    for line in original.splitlines():
        if intro := _INTRO.fullmatch(line.strip()):
            names.setdefault(intro[1], f"新生{len(names)+1:03}")
    lookup = {alias: name for name, alias in names.items()}
    scrubbed = re.sub(r"(?<!\d)(?:1[3-9]\d{9}|\d{17}[\dXx])(?!\d)", "[号码已隐藏]", original)
    scrubbed = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[邮箱已隐藏]", scrubbed)
    scrubbed = replace_text(scrubbed, names)

    def decode(result):
        rows = result.get("students")
        if isinstance(rows,dict):
            rows = [rows]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
            raise ValueError("没有可用的学生预览。")
        parsed = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("学生预览格式无效。")
            item = {key: clean_text(row.get(key, ""), key, limit)
                    for key, limit in (("name", 80), ("grade", 30), ("subjects", 100), ("summary", 3000))}
            if not item["name"] or item["name"] not in scrubbed:
                raise ValueError("姓名来源不明确。")
            item["name"] = lookup.get(item["name"], item["name"])
            item["grade"] = ALIASES.get(item["grade"], item["grade"])
            parsed.append(item)
        return parsed

    try:
        from tutoros.subject_rules import RuleCompiler
        rules = RuleCompiler.compile({},"",[],task="intake")
        return run_json_task(_client(db_path), purpose="student_intake", max_repairs=1, compatible=True,
            max_tokens=2500, timeout=30, validate=decode, messages=[{"role": "system", "content": (
                rules + "从老师提供的自然语言或对话提取明确提到的待建档学生，只输出 JSON。"
                '格式 {"students":[{"name":"保留原文姓名或代号","grade":"规范年级",'
                '"subjects":"用顿号分隔的科目","summary":"明确提到的学习情况"}]}。'
                "小学一至六年级用一年级到六年级，初中七至九年级，高中用高中一年级到高中三年级。"
                "缺失字段填空字符串，不推测年级、科目、成绩，不抄联系方式或家长信息。")},
                {"role": "user", "content": scrubbed},
            ]).data
    except (LLMError, AITaskError, ValueError):
        return parse_students(original)


def confirm_students(db_path, raw_text, rows, *, token, allow_same_name=False):
    clean_text(raw_text, "学生资料", 15000, required=True)
    if not 1 <= len(rows) <= 20:
        raise ValueError("每次确认 1 至 20 位学生。")
    token = clean_text(token, "提交编号", 120, required=True)
    profiles = []
    for index, row in enumerate(rows, 1):
        try:
            stage = GRADES.get(row["grade"])
            if not stage:
                raise ValueError("请选择有效年级。")
            subjects = "、".join(dict.fromkeys(filter(None, re.split(r"[、,/，\s]+", row["subjects"].strip()))))
            profile = StudentProfile(name=row["name"], grade=row["grade"], subjects=subjects, school_stage=stage)
            clean_text(row["summary"], "学习速记", 3000)
            profiles.append((profile, row["summary"]))
        except ValueError as exc:
            raise ValueError(f"第 {index} 位学生：{exc}") from exc
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("""SELECT raw_text,parsed FROM captures WHERE kind='student_intro'
                              AND json_extract(context,'$.token')=?""", (token,)).fetchone()
        if old:
            saved = json.loads(old["parsed"])
            if old["raw_text"] != raw_text or saved["rows"] != rows:
                raise ValueError("本次建档已保存，请重新整理新内容。")
            return saved["student_ids"]
        names = [profile.name for profile, _ in profiles]
        if not allow_same_name and (len(set(names)) != len(names) or any(
            conn.execute("SELECT 1 FROM students WHERE name=?", (name,)).fetchone() for name in names
        )):
            raise ValueError("发现同名。请先确认是否已有档案，或勾选允许新建。")
        ids = [insert_student(conn, profile, quick_summary=summary or None) for profile, summary in profiles]
        now = timestamp()
        conn.execute("""INSERT INTO captures(kind,raw_text,context,parsed,status,created_at,confirmed_at)
                        VALUES ('student_intro',?,?,?,'confirmed',?,?)""",
                     (raw_text, json_text({"token": token}), json_text({"rows": rows, "student_ids": ids}), now, now))
    return ids
