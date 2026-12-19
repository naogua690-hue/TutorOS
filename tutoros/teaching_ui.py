"""教学记录界面；草稿只在当前打开的会话保留，保存后才落库。"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from uuid import uuid4

import streamlit as st

from tutoros.database import backup_database, verify_backup
from tutoros.learning_ui import render_learning, render_learning_summary
from tutoros.routes_ui import render_route
from tutoros.exam_review_ui import render_exam_review
from tutoros.reports_ui import render_reports, render_stage_reports
from tutoros.lessons import (ATTENDANCE, HOMEWORK_STATUS, LESSON_FIELDS, PERSONAL_FIELDS,
                             get_lesson, list_lessons, previous_homework, save_lesson)
from tutoros.teaching import (ANALYSIS_FIELDS, HISTORY_FIELDS, SUBJECTS, list_reviews,
                              save_review, set_archived)

from tutoros.quick_notes import record_note

ERRORS = (ValueError, LookupError, sqlite3.Error, OSError)
KIND_LABELS = {"history": "历史教学回顾", "analysis": "分析复盘", "lesson": "课堂记录"}


def open_editor(kind, student_id=None, record=None):
    st.session_state["teaching_editor"] = {
        "kind": kind, "student_id": student_id, "record": deepcopy(record),
        "prefix": "record_" + uuid4().hex, "token": uuid4().hex,
    }


def close_editor():
    editor = st.session_state.pop("teaching_editor", None)
    if editor:
        st.session_state.pop(editor["prefix"] + "_draft", None)


def sync_draft(draft_key, field, widget_key):
    st.session_state[draft_key][field] = st.session_state[widget_key]


def input_field(editor, field, label, initial="", kind="area", options=None, disabled=False, limit=6000, formatter=str):
    prefix = editor["prefix"]
    draft_key = prefix + "_draft"
    draft = st.session_state.setdefault(draft_key, {})
    draft.setdefault(field, initial)
    key = prefix + "_" + field
    args = dict(key=key, on_change=sync_draft, args=(draft_key, field, key), disabled=disabled)
    value = draft[field]
    if kind == "select":
        value = st.selectbox(label, options, index=options.index(value) if value in options else 0, **args)
    elif kind == "multi":
        value = st.multiselect(label, options, default=value, format_func=formatter, **args)
    elif kind == "date":
        value = st.date_input(label, value=value, max_value=date.today(), **args)
    elif kind == "minutes":
        value = st.number_input(label, value=value, min_value=1, max_value=720, step=10, **args)
    elif kind == "check":
        value = st.checkbox(label, value=value, **args)
    elif kind == "text":
        value = st.text_input(label, value=value, max_chars=limit, **args)
    else:
        value = st.text_area(label, value=value, max_chars=limit, height=100, **args)
    draft[field] = value
    return value


def show_error(exc):
    st.error(str(exc) if isinstance(exc, (ValueError, LookupError)) else "数据库或备份文件暂时无法读写，请检查权限、磁盘空间后重试。")


def saved(message):
    close_editor()
    st.session_state["notice"] = message
    st.rerun()


def show_text(label, value):
    if value:
        st.markdown(f"**{label}**")
        st.text(value)


def show_record_time(record):
    zone = timezone(timedelta(hours=8))
    created, updated = (datetime.fromisoformat(record[key]).astimezone(zone).strftime("%Y-%m-%d %H:%M")
                        for key in ("created_at", "updated_at"))
    st.caption(f"录入 {created} · 更新 {updated}（北京时间）")


def record_actions(db_path, kind, record, student_id=None):
    key = f"{kind}_{record['id']}"
    if not record["archived"]:
        st.button("编辑记录", key=key + "_edit", on_click=open_editor, args=(kind, student_id, record))
    action = "恢复" if record["archived"] else "作废"
    checked = st.checkbox(f"确认{action}这份{KIND_LABELS[kind]} #{record['id']}", key=key + "_ack")
    if st.button(action + "记录", key=key + "_archive", disabled=not checked):
        try:
            set_archived(db_path, kind, record["id"], not bool(record["archived"]), record["revision"])
        except ERRORS as exc:
            show_error(exc)
        else:
            st.session_state.pop(key + "_ack", None)
            st.session_state["notice"] = f"记录已{action}，原内容仍保留。"
            st.rerun()


def render_reviews(db_path, student, kind, *, subject_id=None):
    label = KIND_LABELS[kind]
    st.subheader(label)
    if kind == "analysis":
        from tutoros.teaching_methods_ui import render_related_methods
        render_related_methods(db_path, "reflection")
    st.button("新增" + label, key=kind + "_new", on_click=open_editor, args=(kind, student["id"]))
    left, right = st.columns(2)
    with left:
        subject = "英语" if subject_id == "english" else st.selectbox(
            "筛选学科", ["全部学科", *SUBJECTS], key=kind + "_filter_subject")
    with right:
        archived = st.checkbox("显示已作废记录", key=kind + "_show_archived")
    records = list_reviews(db_path, kind, student["id"], "" if subject == "全部学科" else subject, archived)
    if not records:
        st.caption("暂无记录")
    fields = HISTORY_FIELDS if kind == "history" else ANALYSIS_FIELDS
    for record in records:
        status = " · 已作废" if record["archived"] else ""
        with st.expander(f"{record['body']['title']} · {record['subject']} · {record['record_date']} · #{record['id']}{status}"):
            merged_fields = ({key: title for key, title in fields.items() if key not in ("title", "start_month", "end_month", "certainty", "source", "period")}
                             if kind == "history" else {key: title for key, title in fields.items() if key in ("summary", "evidence", "hypotheses", "adjustments", "goals", "follow_up")})
            show_text("回顾速记" if kind == "history" else "复盘全文", record_note(record["body"], merged_fields))
            with st.expander("原分项、来源与内部备注"):
                for key, title in fields.items():
                    if key not in ("title", "analysis_date"):
                        show_text(title, record["body"].get(key, ""))
            snapshot = record["snapshot"]
            st.caption(f"录入时档案背景：{snapshot['school_stage'] or '未记录'} · {snapshot['grade']} · {snapshot['textbook'] or '教材未记录'}")
            show_record_time(record)
            record_actions(db_path, kind, record, student["id"])


def review_editor(db_path, students, editor):
    kind, record = editor["kind"], editor["record"]
    student = next((row for row in students if row["id"] == editor["student_id"]), None)
    if student is None:
        st.error("学生已不存在，请取消编辑后刷新。")
        st.button("取消编辑", key="teaching_cancel", on_click=close_editor)
        return
    st.subheader(("编辑" if record else "新增") + KIND_LABELS[kind] + " · " + student["name"])
    body = record["body"] if record else {}
    allowed = ["英语"] if st.session_state.get("active_subject") == "english" else list(SUBJECTS)
    subject = input_field(editor, "subject", "学科 *", record["subject"] if record else student["subjects"].split("、")[0],
                          "select", allowed)
    fields = HISTORY_FIELDS if kind == "history" else ANALYSIS_FIELDS
    values = {key: body.get(key, "") for key in fields}
    main_fields = ({key: label for key, label in HISTORY_FIELDS.items()
                    if key in ("starting_point", "content", "progress", "difficulties", "homework", "examples", "unknowns")}
                   if kind == "history" else {key: label for key, label in ANALYSIS_FIELDS.items()
                                              if key in ("summary", "evidence", "hypotheses", "adjustments", "goals", "follow_up")})
    initial_note = record_note(body, main_fields)
    main_key = "quick_note" if kind == "history" else "summary"
    note = input_field(editor, main_key, "阶段回顾速记 *" if kind == "history" else "已核对复盘全文 *", initial_note, limit=100000)
    values["period"] = input_field(editor, "period", fields["period"] + " *", body.get("period", ""))
    if kind == "history":
        values["source"] = input_field(editor, "source", fields["source"] + " *", body.get("source", ""))
    with st.expander("详细信息"):
        for field, label in fields.items():
            if field in ("period", "source") or (kind == "analysis" and field == "summary"):
                continue
            initial = body.get(field, "")
            if field == "title":
                initial = initial or ("阶段回顾" if kind == "history" else "分析复盘")
            if field == "analysis_date":
                values[field] = input_field(editor, field, label, date.fromisoformat(initial) if initial else date.today(), "date").isoformat()
            elif field == "certainty":
                values[field] = input_field(editor, field, label, initial or "约略", "select", ["约略", "明确"])
            else:
                values[field] = input_field(editor, field, label, initial, "text" if field in ("title", "start_month", "end_month") else "area", disabled="quick_note" in body and field in main_fields)
    if note != initial_note or "quick_note" in body:
        values["quick_note"] = note
    if kind == "analysis":
        values["summary"] = body.get("summary") or note[:16000]
        values["confirmed"] = input_field(editor, "confirmed", "我已核对事实与措辞，确认保存这份复盘", False, "check")
    if st.button("保存" + KIND_LABELS[kind], key="teaching_save", type="primary"):
        try:
            if kind == "analysis" and not note.strip():
                raise ValueError("请填写已核对复盘全文。")
            save_review(db_path, kind, student["id"], subject, values,
                        record_id=record["id"] if record else None,
                        expected_revision=record["revision"] if record else None, request_token=editor["token"])
        except ERRORS as exc:
            show_error(exc)
        else:
            saved(KIND_LABELS[kind] + "已保存。")
    st.button("取消编辑", key="teaching_cancel", on_click=close_editor)


def lesson_editor(db_path, students, editor):
    record = editor["record"]
    body = record["body"] if record else {}
    st.subheader("编辑课堂记录" if record else "新增课堂记录")
    day = input_field(editor, "lesson_date", "授课日期 *", date.fromisoformat(record["lesson_date"]) if record else date.today(), "date")
    subject = input_field(editor, "subject", "授课学科 *", record["subject"] if record else "英语", "select", list(SUBJECTS))
    minutes = input_field(editor, "minutes", "实际课时（分钟）", record["duration_minutes"] if record else 120, "minutes")
    names = {row["id"]: f"{row['name']} · {row['grade']} · #{row['id']}" for row in students}
    initial_ids = list(record["participants"]) if record else ([editor["student_id"]] if editor["student_id"] else [])
    # 用稳定编号作为控件值，同名学生不会混淆。
    selected_ids = input_field(editor, "participants", "参与学生 *（可多选）", initial_ids, "multi", list(names), disabled=bool(record), formatter=names.get)
    st.caption("参与学生编号：" + "；".join(names[sid] for sid in selected_ids))
    values = {field: body.get(field, "") for field in LESSON_FIELDS}
    public_fields = {key: label for key, label in LESSON_FIELDS.items() if key != "source"}
    initial_note = record_note(body, public_fields)
    note = input_field(editor, "content", "课堂速记 *", initial_note, limit=60000)
    values["content"] = body.get("content") or note[:6000]
    if note != initial_note or "quick_note" in body:
        values["quick_note"] = note
    with st.expander("补充资料"):
        for field, label in LESSON_FIELDS.items():
            if field != "content":
                values[field] = input_field(editor, field, label, body.get(field, ""), disabled="quick_note" in body and field not in ("source", "common_homework"))
        values["is_backfill"] = input_field(editor, "is_backfill", "这是补录的旧课（需要填写资料来源）", body.get("is_backfill", False), "check")
    participants = {}
    by_id = {row["id"]: row for row in students}
    if selected_ids:
        for tab, sid in zip(st.tabs([names[sid] for sid in selected_ids]), selected_ids):
            with tab:
                old = record["participants"].get(sid, {}) if record else {}
                personal = old.get("body", {})
                prefix = f"student_{sid}_"
                attendance = input_field(editor, prefix + "attendance", "出席情况", personal.get("attendance", "待确认"), "select", list(ATTENDANCE))
                st.caption("出席状态默认待确认；缺席或待确认不能填写本次出席表现。")
                homework = previous_homework(db_path, sid, subject, day.isoformat(), record["id"] if record else None)
                if homework:
                    st.caption(f"上次作业参考：{homework['date']} · 课堂 #{homework['id']}")
                    if homework["common_note"] or homework["personal_note"]:
                        with st.expander("上次记录"):
                            show_text("上次课堂速记", homework["common_note"])
                            show_text("上次个人速记", homework["personal_note"])
                    show_text("上次共同作业", homework["common"])
                    show_text("上次个人作业", homework["personal"])
                    if not homework["common"] and not homework["personal"]:
                        st.caption("上次课没有单独标记作业分项，请结合速记核对。")
                else:
                    st.caption("没有此前出席课堂的作业记录，请按实际情况填写。")
                item = {"attendance": attendance}
                initial_personal = record_note(personal, PERSONAL_FIELDS)
                # 一对一只需公共速记；小班和已有个人记录直接显示个人速记。
                if len(selected_ids) > 1 or initial_personal:
                    personal_note = input_field(editor, prefix + "quick_note", "个人速记（可选）", initial_personal, limit=60000)
                    if personal_note != initial_personal or "quick_note" in personal:
                        item["quick_note"] = personal_note
                    st.caption("缺席或待确认时，只记录作业、联系等已知情况，不填写本次出席表现。")
                elif "quick_note" in personal:
                    item["quick_note"] = personal["quick_note"]
                with st.expander("个人记录"):
                    item["homework_status"] = input_field(editor, prefix + "homework_status", "上次作业状态", personal.get("homework_status", "未检查"), "select", list(HOMEWORK_STATUS))
                    if len(selected_ids) == 1 and not initial_personal:
                        extra = input_field(editor, prefix + "quick_note", "个人速记（可选）", personal.get("quick_note", ""), limit=60000)
                        if extra or "quick_note" in personal:
                            item["quick_note"] = extra
                    for field, label in PERSONAL_FIELDS.items():
                        item[field] = input_field(editor, prefix + field, label, personal.get(field, ""), disabled="quick_note" in personal and field not in ("assigned_homework", "homework_detail"))
                with st.expander("学段信息"):
                    snapshot = old.get("snapshot", by_id[sid])
                    item["snapshot"] = {field: input_field(editor, prefix + "snapshot_" + field, "当时" + label,
                                                          snapshot.get(field, ""), "text", limit=300)
                                        for field, label in (("school_stage", "学段"), ("grade", "年级"), ("textbook", "教材"))}
                participants[sid] = item
    else:
        st.caption("请选择参与学生")
    if record:
        st.caption("编辑时参与学生固定。")
    if st.button("保存课堂记录", key="teaching_save", type="primary"):
        try:
            if not note.strip():
                raise ValueError("请填写课堂速记。")
            save_lesson(db_path, day.isoformat(), subject, minutes, values, participants,
                        lesson_id=record["id"] if record else None,
                        expected_revision=record["revision"] if record else None, request_token=editor["token"])
        except ERRORS as exc:
            show_error(exc)
        else:
            saved("课堂记录已保存。")
    st.button("取消编辑", key="teaching_cancel", on_click=close_editor)


def render_editor(db_path, students):
    editor = st.session_state["teaching_editor"]
    if editor["kind"] == "lesson":
        lesson_editor(db_path, students, editor)
    else:
        review_editor(db_path, students, editor)


def render_lessons(db_path, students, student_id=None, *, subject_id=None):
    if st.session_state.get("teaching_editor"):
        render_editor(db_path, students)
        return
    st.subheader("课堂记录")
    if not students:
        st.write("请先在「学生」中建档。")
        return
    st.button("新增课堂记录", key="lesson_new", on_click=open_editor, args=("lesson", student_id))
    for key in ("lesson_filter_start", "lesson_filter_end"):
        if isinstance(value := st.session_state.get(key), str):
            st.session_state[key] = date.fromisoformat(value) if value else None
    columns = st.columns(2)
    with columns[0]:
        subject = st.selectbox("筛选学科", ["全部学科", *SUBJECTS], key="lesson_filter_subject")
        start = st.date_input("开始日期", value=None, key="lesson_filter_start")
    with columns[1]:
        if student_id is None:
            names = {None: "全部学生", **{row["id"]: f"{row['name']} · #{row['id']}" for row in students}}
            student_id = st.selectbox("筛选学生", list(names), format_func=names.get, key="lesson_filter_student")
        end = st.date_input("结束日期", value=None, key="lesson_filter_end")
    archived = st.checkbox("显示已作废记录", key="lesson_show_archived")
    try:
        records = list_lessons(db_path, student_id, "" if subject == "全部学科" else subject,
                               start.isoformat() if start else "", end.isoformat() if end else "", archived,
                               subject_id=subject_id)
    except ERRORS as exc:
        show_error(exc)
        return
    if not records:
        st.caption("暂无课堂记录")
    for item in records:
        record = get_lesson(db_path, item["id"])
        status = " · 已作废" if record["archived"] else ""
        if not status and not record["source_active"]:
            status = " · 关联课次已作废"
        title = (record["body"].get("quick_note", record["body"]["content"]) or "课堂记录").splitlines()[0][:32]
        with st.expander(f"{record['lesson_date']} · {record['subject']} · {title} · #{record['id']}{status}"):
            duration = f"实际课时 {record['duration_minutes']} 分钟"
            if record["duration_minutes"] == 1 and record["body"].get("source") == "工作台一句话速记":
                duration = "课时未记"
            st.caption(f"{duration} · {'补录旧课' if record['body']['is_backfill'] else '课堂记录'}")
            show_text("课堂速记", record_note(record["body"], {key: label for key, label in LESSON_FIELDS.items() if key != "source"}))
            with st.expander("原始资料"):
                for field, label in LESSON_FIELDS.items():
                    show_text(label, record["body"][field])
            visible = {sid: personal for sid, personal in record["participants"].items() if student_id is None or sid == student_id}
            for sid, personal in visible.items():
                st.markdown(f"**{personal['snapshot']['name']} · #{sid}**")
                data, snapshot = personal["body"], personal["snapshot"]
                st.caption(f"{data['attendance']} · 上次作业：{data['homework_status']} · 当时：{snapshot['school_stage'] or '未记录'} / {snapshot['grade']} / {snapshot['textbook'] or '教材未记录'}")
                show_text("个人速记", record_note(data, PERSONAL_FIELDS))
                with st.expander(f"原始资料 · #{sid}"):
                    for field, label in PERSONAL_FIELDS.items():
                        show_text(label, data[field])
            show_record_time(record)
            if not record["archived"] and not record["source_active"]:
                st.caption("提示：到课堂的已作废课次恢复后，这条记录会重新生效。")
            else:
                record_actions(db_path, "lesson", record, student_id)


def render_student_teaching(db_path, student, students, show_profile, *, subject_id=None):
    section_key = f"student_section_{student['id']}"
    legacy = {
        "档案概览": "档案", "历史回顾": "档案", "学情": "档案", "课堂记录": "课堂",
        "分析复盘": "课堂", "家长反馈": "课堂", "智能备课": "计划", "下次课": "计划",
    }
    if previous := legacy.get(st.session_state.get(section_key)):
        st.session_state[section_key] = previous
    editor = st.session_state.get("teaching_editor") or st.session_state.get("prep_editor")
    sections = ("档案", "课堂", "计划")
    if st.session_state.get(section_key) not in sections:
        st.session_state[section_key] = sections[0]
    section = st.segmented_control("查看内容", sections, required=True, key=section_key,
                                   disabled=bool(editor), label_visibility="collapsed")
    english = "英语" in student["subjects"].split("、")
    if editor:
        if st.session_state.get("prep_editor"):
            from tutoros.prep_ui import render_prep
            render_prep(db_path, students, student["id"])
        else:
            render_editor(db_path, students)
        return

    if section == "档案":
        show_profile(student)
        if english:
            render_learning_summary(db_path, student["id"])
            with st.expander("进阶 · 学情明细与手动状态"):
                render_learning(db_path, student["id"])
        with st.expander("历史回顾"):
            render_reviews(db_path, student, "history", subject_id=subject_id)
        return

    st.subheader(student["name"])
    st.caption(f"{student['grade']} · {student['subjects']} · 档案 #{student['id']}")
    if section == "课堂":
        if english:
            with st.expander("考后复盘", key=f"student_exam_{student['id']}"):
                render_exam_review(db_path, student["id"])
        if english and st.session_state.get("report_focus_student") == student["id"]:
            st.subheader("微信短反馈（直接复制）")
            render_reports(db_path, student["id"], subject_id=subject_id)
            with st.expander("课堂记录"):
                render_lessons(db_path, students, student["id"], subject_id=subject_id)
        else:
            render_lessons(db_path, students, student["id"], subject_id=subject_id)
            if english:
                with st.expander("微信短反馈（直接复制）"):
                    render_reports(db_path, student["id"], subject_id=subject_id)
        if english:
            with st.expander("阶段学习报告（归档）", key=f"stage_panel_{student['id']}"):
                render_stage_reports(db_path, student, subject_id=subject_id)
        with st.expander("分析复盘"):
            render_reviews(db_path, student, "analysis", subject_id=subject_id)
    else:
        from tutoros.prep_ui import render_prep
        if english:
            render_route(db_path, student["id"])
        render_prep(db_path, students, student["id"])


def render_backup(db_path, root):
    st.subheader("备份与检查")

    if st.button("立即备份", key="backup_create", type="primary"):
        try:
            path = backup_database(db_path)
        except ERRORS as exc:
            show_error(exc)
        else:
            st.success("备份已保存。")
            st.code(str(path), language="text")
    directory = Path(db_path).parent / "backups"
    files = sorted(directory.glob("*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True) if directory.exists() else []
    if files:
        st.caption("最近备份 · " + datetime.fromtimestamp(files[0].stat().st_mtime).strftime("%Y-%m-%d %H:%M"))
        with st.expander("检查历史备份"):
            selected = st.selectbox("选择本机备份进行恢复验证", files, format_func=lambda path: path.name, key="backup_file")
            verify = st.button("检查备份并验证临时恢复", key="backup_verify")
        if verify:
            try:
                result = verify_backup(selected, Path(db_path).parent / "restore-checks")
            except ERRORS as exc:
                show_error(exc)
            else:
                st.success(f"备份完整性与临时恢复通过，数据库结构版本 {result['version']}。正式数据未替换。")
                labels = {"students": "学生", "student_subject_profiles": "分科档案", "history_reviews": "历史回顾",
                          "analysis_reviews": "分析复盘", "lessons": "课堂", "lesson_students": "个人课堂记录",
                          "lesson_plans": "备课包", "lesson_plan_students": "备课参与学生", "kp_cards": "讲解卡",
                          "kp_card_history": "讲解卡历史", "materials": "资料", "material_notes": "资料摘录",
                          "passages": "语篇", "questions": "题目", "question_points": "题目标签", "jobs": "后台任务",
                          "worker_state": "后台状态", "sessions": "课次", "session_students": "课次学生",
                          "session_modules": "课次模块", "student_modules": "学情", "evidence": "学情证据",
                          "papers": "练习卷", "paper_questions": "卷面题号", "attempts": "作答", "captures": "原文速记",
                          "teaching_method_cards": "教学方法卡", "teaching_method_history": "方法修订",
                          "method_usages": "方法审题", "question_review_decisions": "题目处理决定",
                          "routes": "路线模板", "student_routes": "个人学习路线", "exam_dates": "考试日期",
                          "session_preps": "课次备课", "paper_question_students": "学生专属卷题号",
                          "reports": "家长反馈", "voice_samples": "反馈范本", "exam_reviews": "考后复盘",
                          "stage_reports": "阶段学习报告", "stage_report_history": "阶段报告历史",
                          "exam_review_history": "考后复盘历史"}
                st.write("；".join(f"{labels.get(table, table)} {count} 条" for table, count in result["counts"].items()))
    else:
        st.caption("暂无备份")
