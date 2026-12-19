"""原文按标题合并；不推断学情、不把教师私人备注混入公开速记。"""
from tutoros.catalog import foundation_modules, legacy_foundation_modules

SUMMARY_LIMIT = 500000


def merge_fields(body, fields):
    return "\n\n".join(f"【{label}】\n{body[key]}" for key, label in fields.items()
                       if isinstance(body.get(key), str) and body[key].strip())


def student_summary(student, *, subject=None):
    # NULL 表示沿用旧分项；空字符串表示老师主动清空，不能再自动补回。
    if student.get("quick_summary") is not None:
        return student["quick_summary"]
    blocks = []
    general = merge_fields(student, {
        "current_scores": "原有成绩", "learning_foundation": "原有学习基础",
        "personality": "性格特点", "execution_ability": "作业与执行能力",
        "teaching_preferences": "教学风格偏好"})
    if general:
        blocks.append(general)
    for row in student.get("subject_profiles", []):
        if subject and row["subject"] != subject:
            continue
        labels = dict((*foundation_modules(row["school_stage"], row["subject"]),
                       *legacy_foundation_modules(row["school_stage"], row["subject"])))
        basis = row.get("learning_foundation", {})
        content = merge_fields(row, {"current_scores": "成绩", "notes": "学科补充说明"})
        details = merge_fields(basis, {key: labels.get(key, key) for key in basis})
        if content or details:
            blocks.append(f"【{row['school_stage']} · {row['subject']}】\n" + "\n\n".join(filter(None, (content, details))))
    return "\n\n".join(blocks)


def record_note(body, fields):
    return body["quick_note"] if "quick_note" in body else merge_fields(body, fields)
