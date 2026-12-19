"""TutorOS 中文学生档案界面。"""

import logging
from pathlib import Path
import sqlite3

import streamlit as st

from tutoros.after_class_ui import render_after_class
from tutoros.classroom_ui import render_teaching
from tutoros.course_prep_ui import open_course_workspace
from tutoros.prep_layout import prep_context
from tutoros.students import (
    FIELD_LABELS, StudentNotFoundError, StudentProfile, SubjectProfile, create_student,
    delete_student, get_student, initialize_database, list_students, update_student,
)
from tutoros.catalog import STAGES, foundation_modules, legacy_foundation_modules
from tutoros.quick_notes import student_summary, SUMMARY_LIMIT
from tutoros import __version__
from tutoros.teaching_ui import render_backup, render_lessons, render_student_teaching
from tutoros.sessions_ui import render_sessions
from tutoros.prep_ui import render_prep
from tutoros.workbench_ui import navigate, render_workbench
from tutoros.settings_ui import render_about, render_settings
from tutoros.knowledge_ui import render_knowledge
from tutoros.questions_ui import render_questions
from tutoros.jobs_ui import render_jobs
from tutoros.runtime_database import isolated_database, release_preset
from tutoros.subjects import ENGLISH, list_subjects, students_for_subject
from tutoros.onboarding_ui import cold_start, connection_form, manage_packs
from tutoros.subject_ui import generic_page, generic_student, select_subject


ROOT = Path(__file__).resolve().parent
DB_PATH = None
LOGGER = logging.getLogger(__name__)
PAGE_LABELS = {
    "教师工作台": "工作台", "学生档案": "学生", "课堂记录": "课堂",
    "智能备课": "备课", "题库": "题库", "设置": "学科包与底座", "学科知识库": "学科知识库",
}
NAVIGATION = {
    "高频日常": {"题库": "识题切图入库", "智能备课": "备课与三档出卷", "教师工作台": "速记与家长反馈"},
    "资产与档案": {"学生档案": "学生档案与课堂", "学科知识库": "学科知识库", "设置": "学科包与底座"},
}


def reset_page_view():
    st.session_state.pop("creating_student", None)
    st.session_state.pop("prep_knowledge_open", None)
    st.session_state.pop("report_focus_student", None)
    st.session_state.pop("capture_feedback_session", None)
    st.session_state.pop("free_result_id", None)
    st.session_state.pop("free_result_student", None)
    st.session_state.pop("qb_card_origin", None)
    st.session_state.pop("student_mobile_detail", None)
    st.session_state.pop("prep_view_id", None)
    st.session_state.pop("prep_detail_origin", None)
    st.session_state.pop("prep_detail_student", None)
    st.session_state.pop("course_workspace", None)
    st.session_state.pop("independent_prep_job", None)


def switch_page(page):
    reset_page_view()
    st.session_state["page"] = page


def set_view(key, value):
    st.session_state[key] = value


def render_classroom(students):
    if not students:
        st.write("要记录某位学生的课堂，请先在「学生」中建档。")
        with st.container(horizontal=True):
            st.button("建立学生档案", on_click=navigate, args=("新增学生",))
            st.button("去备课", on_click=navigate, args=("智能备课",))
        return
    if st.session_state.get("teaching_editor"):
        render_lessons(DB_PATH, students, subject_id=st.session_state.get("active_subject"))
        return
    if st.session_state.get("capture_open_session"):
        st.session_state["classroom_view"] = "速记"
    elif st.session_state.get("teach_session_requested"):
        st.session_state["classroom_view"] = "讲题"
    elif st.session_state.get("session_open_requested") or st.session_state.pop("lesson_list_requested", False):
        st.session_state["classroom_view"] = "记录"
    records, teach, capture = st.tabs(("记录", "讲题", "速记"), key="classroom_view", on_change="rerun")
    if records.open:
        with records:
            render_sessions(DB_PATH, students, subject_id=st.session_state.get("active_subject"))
            with st.expander("历史课堂记录", expanded=bool(st.session_state.pop("lesson_history_requested", False))):
                render_lessons(DB_PATH, students, subject_id=st.session_state.get("active_subject"))
    if teach.open:
        with teach:
            render_teaching(DB_PATH, students)
    if capture.open:
        with capture:
            render_after_class(DB_PATH, students)



def remember_widget(draft_key: str, field: str, widget_key: str) -> None:
    st.session_state[draft_key][field] = st.session_state[widget_key]


def draft_text(prefix: str, field: str, label: str, initial: str = "", *,
               multiline: bool = True, limit: int = 3000, help_text: str | None = None,
               height: int = 80) -> str:
    draft_key = f"{prefix}_draft"
    draft = st.session_state[draft_key]
    draft.setdefault(field, initial)
    widget_key = f"{prefix}_{field}"
    options = dict(value=draft[field], max_chars=limit, key=widget_key,
                   on_change=remember_widget, args=(draft_key, field, widget_key), help=help_text)
    value = st.text_area(label, height=height, **options) if multiline else st.text_input(label, **options)
    draft[field] = value
    return value


def draft_select(prefix: str, field: str, label: str, options: tuple | list,
                 initial: str | None = None, *, disabled: bool = False) -> str | None:
    draft_key = f"{prefix}_draft"
    draft = st.session_state[draft_key]
    draft.setdefault(field, initial)
    value = draft[field]
    widget_key = f"{prefix}_{field}"
    selected = st.selectbox(label, options, index=options.index(value) if value in options else None,
                            placeholder="点击选择", disabled=disabled, key=widget_key,
                            on_change=remember_widget, args=(draft_key, field, widget_key))
    draft[field] = selected
    return selected


def rebuild_summary(prefix):
    draft = st.session_state[prefix + "_draft"]
    def live(field, default=""):
        return st.session_state.get(f"{prefix}_{field}", draft.get(field, default))

    sources = {**draft["_current_sources"]}
    # 按钮在分项前面，同一次请求中分项的 on_change 可能尚未运行。
    sources.update({key: live(key) for key in FIELD_LABELS if key in draft})
    sources["subject_profiles"] = []
    for row in draft["_current_sources"]["subject_profiles"]:
        record = {**row, "learning_foundation": dict(row["learning_foundation"])}
        field_prefix = f"subject_{row['school_stage']}_{row['subject']}"
        record["current_scores"] = live(field_prefix + "_scores", row["current_scores"])
        record["notes"] = live(field_prefix + "_notes", row["notes"])
        for module, _ in foundation_modules(row["school_stage"], row["subject"]):
            key = field_prefix + "_basis_" + module
            value = live(key, record["learning_foundation"].get(module, ""))
            if module in record["learning_foundation"] or value.strip():
                record["learning_foundation"][module] = value
        sources["subject_profiles"].append(record)
    text = student_summary(sources)
    draft["quick_summary"] = text
    st.session_state[prefix + "_quick_summary"] = text


def profile_form(prefix: str, existing: dict | None = None) -> tuple[StudentProfile, list[SubjectProfile], str | None]:
    # 控件外另存草稿：Streamlit 会清理不再显示的控件，但切换学段/学科不应丢失输入。
    values = existing or {}
    draft_key = f"{prefix}_draft"
    draft = st.session_state.setdefault(draft_key, {})
    records = draft.setdefault("_records", {
        (row["school_stage"], row["subject"]): row for row in values.get("subject_profiles", [])
    })
    result = {key: values.get(key, "") for key in FIELD_LABELS}
    result["name"] = draft_text(prefix, "name", "姓名或称呼 *", values.get("name", ""), multiline=False, limit=80)
    grades = [grade for info in STAGES.values() for grade in info["grades"]]
    if values.get("grade") and values["grade"] not in grades:
        grades.append(values["grade"])
    grade = draft_select(prefix, "grade", "年级 *", grades, values.get("grade") or None)
    stage = next((key for key, info in STAGES.items() if grade in info["grades"]), values.get("school_stage", ""))
    result["school_stage"], result["grade"] = stage, grade or ""
    subject_options = STAGES[stage]["subjects"] if stage else tuple(dict.fromkeys(
        subject for info in STAGES.values() for subject in info["subjects"]))
    subject_options = tuple(dict.fromkeys((*subject_options, *st.session_state.get("registered_subject_names", ()))))
    subject_field = f"subjects_{stage or 'unset'}"
    draft.setdefault(subject_field, [subject for subject in values.get("subjects", "").split("、") if subject in subject_options])
    selected_subjects = st.multiselect("授课学科 *（可多选）", subject_options, default=draft[subject_field],
                                      disabled=not grade, placeholder="点击选择学科", key=f"{prefix}_{subject_field}",
                                      on_change=remember_widget, args=(draft_key, subject_field, f"{prefix}_{subject_field}"))
    draft[subject_field] = selected_subjects
    result["subjects"] = "、".join(selected_subjects)
    initial_summary = student_summary(values)
    draft.setdefault("_initial_summary", initial_summary)
    summary = draft_text(prefix, "quick_summary", "学习情况速记（可选）", initial_summary, limit=SUMMARY_LIMIT, height=220,
                         help_text="可以直接写：目前大致水平、一个具体表现、主要困难、下一步想解决什么。不知道的留空或写待观察。")
    st.button("按原分项重新整理速记（替换当前草稿）", key=prefix + "_rebuild", on_click=rebuild_summary, args=(prefix,))
    with st.container():
        result["textbook"] = draft_text(prefix, "textbook", "教材版本", values.get("textbook", ""), multiline=False, limit=300)
        st.subheader("分科成绩与学习基础")
        if selected_subjects and stage:
            for tab, subject in zip(st.tabs(selected_subjects), selected_subjects):
                with tab:
                    record = records.setdefault((stage, subject), {})
                    field_prefix = f"subject_{stage}_{subject}"
                    draft_text(prefix, f"{field_prefix}_scores", f"{subject} · 当前成绩描述", record.get("current_scores", ""),
                               help_text="填写考试日期、分数和满分，也可以直接描述成绩情况。")
                    st.markdown("**学习基础**")
                    modules = foundation_modules(stage, subject)
                    columns = st.columns(1 if stage == "初中" and subject == "社会" else 2)
                    for position, (module, label) in enumerate(modules):
                        with columns[position % len(columns)]:
                            draft_text(prefix, f"{field_prefix}_basis_{module}", f"{subject} · {label}",
                                       record.get("learning_foundation", {}).get(module, ""))
                    old_foundation = record.get("learning_foundation", {})
                    old_items = [(label, old_foundation[key])
                                 for key, label in legacy_foundation_modules(stage, subject)
                                 if old_foundation.get(key)]
                    if old_items:
                        with st.expander("旧版社会分项"):
                            for label, description in old_items:
                                st.markdown(f"**{label}**")
                                st.text(description)
                    draft_text(prefix, f"{field_prefix}_notes", f"{subject} · 补充说明", record.get("notes", ""))

        result["current_scores"] = values.get("current_scores", "")
        result["learning_foundation"] = values.get("learning_foundation", "")
        if result["current_scores"] or result["learning_foundation"] or (values and not values.get("school_stage")):
            with st.expander("原有档案内容"):
                st.caption(f"原有年级：{values.get('grade', '')}；原有授课科目：{values.get('subjects', '')}。请在上方选择对应学段、年级和学科。")
                for key in ("current_scores", "learning_foundation"):
                    if values.get(key):
                        result[key] = draft_text(prefix, key, f"原有{FIELD_LABELS[key]}", values[key])

        st.subheader("学生整体情况")
        help_text = {
            "execution_ability": "记录观察到的作业完成习惯、独立完成能力等。",
            "teaching_preferences": "例如：先讲例题、分步提示、增加互动。",
            "notes": "教师备注单独保留，不会自动合入学习情况速记或备课 Prompt。",
        }
        for key in ("personality", "execution_ability", "teaching_preferences", "notes"):
            result[key] = draft_text(prefix, key, FIELD_LABELS[key], values.get(key, ""), help_text=help_text.get(key))
    details = []
    for (record_stage, subject), record in records.items():
        field_prefix = f"subject_{record_stage}_{subject}"
        foundation = dict(record.get("learning_foundation", {}))
        for module, _ in foundation_modules(record_stage, subject):
            field = f"{field_prefix}_basis_{module}"
            if field in draft and (module in foundation or draft[field].strip()):
                foundation[module] = draft[field]
        details.append(SubjectProfile(record_stage, subject,
                       draft.get(f"{field_prefix}_scores", record.get("current_scores", "")), foundation,
                       draft.get(f"{field_prefix}_notes", record.get("notes", ""))))
    draft["_current_sources"] = {**result, "subject_profiles": [vars(item) for item in details]}
    # 未改动自动合并文字时继续动态读取源分项，避免保存后重复合并或掩盖分项更新。
    saved_summary = summary if summary != draft["_initial_summary"] or values.get("quick_summary") is not None else None
    return StudentProfile(**result), details, saved_summary


def show_error(exc: Exception) -> None:
    if isinstance(exc, (ValueError, StudentNotFoundError)):
        st.error(str(exc))
    else:
        # 不把姓名或档案内容写入日志。
        LOGGER.error("Database operation failed: %s", type(exc).__name__)
        st.error("数据库暂时无法读写。请检查 data 目录权限、磁盘空间，或稍后重试。")


def notify_and_refresh(message: str) -> None:
    st.session_state["notice"] = message
    st.rerun()


def select_student(student_id: int) -> None:
    st.session_state["selected_student"] = student_id
    st.session_state["student_mobile_detail"] = True


def start_edit(student: dict) -> None:
    nonce = st.session_state.get("edit_nonce", 0) + 1
    st.session_state["edit_nonce"] = nonce
    st.session_state["active_edit_prefix"] = f"edit_{student['id']}_{student['updated_at']}_{nonce}"
    st.session_state["active_edit_student"] = student
    st.session_state["editing"] = True


def finish_edit() -> None:
    prefix = st.session_state.pop("active_edit_prefix", None)
    st.session_state.pop("active_edit_student", None)
    if prefix:
        st.session_state.pop(f"{prefix}_draft", None)
    st.session_state["editing"] = False


def show_description(label: str, value: str) -> None:
    if value:
        st.markdown(f"**{label}**")
        st.text(value)


def show_subject_summary(record: dict) -> None:
    show_description("当前成绩", record["current_scores"])
    foundation = record["learning_foundation"]
    items = [(label, foundation[key])
             for key, label in foundation_modules(record["school_stage"], record["subject"])
             if foundation.get(key)]
    if items:
        columns = st.columns(2)
        for position, (label, description) in enumerate(items):
            with columns[position % 2]:
                show_description(label, description)
    elif not record["current_scores"]:
        st.caption("尚未填写本科成绩和学习基础。")
    old_items = [(label, foundation[key])
                 for key, label in legacy_foundation_modules(record["school_stage"], record["subject"])
                 if foundation.get(key)]
    if old_items:
        with st.expander("旧版社会分项"):
            for label, description in old_items:
                show_description(label, description)
    show_description("补充说明", record["notes"])


def show_profile_summary(student: dict) -> None:
    active = st.session_state.get("active_subject_name")
    subjects = student["subjects"].split("、")
    with st.container(border=True, key="tutor_card_student_identity"):
        identity, actions = st.columns([3, 2], vertical_alignment="center")
        identity.subheader(student["name"])
        identity.caption(" · ".join(filter(None, (student["school_stage"], student["grade"], student["subjects"]))))
        with actions.container(horizontal=True, horizontal_alignment="right"):
            if active in subjects:
                if active == "英语":
                    st.button("安排下次课", type="primary", key="profile_schedule", on_click=open_course_workspace,
                              args=(student["id"],))
                else:
                    st.button("安排下次课", type="primary", key="profile_schedule", on_click=st.session_state.update,
                              args=({"page": "课堂记录", "selected_student": student["id"]},))
            st.button("编辑档案", key="edit_start", on_click=start_edit, args=(student,))
    summary = student_summary(student, subject=active) if active is None or len(subjects) == 1 else ""
    if summary:
        st.subheader("学习情况速记")
        st.text(summary)
    records = {(row["school_stage"], row["subject"]): row for row in student["subject_profiles"]
               if active is None or row["subject"] == active}
    current = [(student["school_stage"], subject) for subject in subjects if subject and active in (None, subject)]
    for key in current:
        if record := records.get(key):
            st.subheader(key[1])
            show_subject_summary(record)
    overall_fields = ("personality", "execution_ability", "teaching_preferences", "notes")
    with st.expander("详细资料"):
        for key in overall_fields:
            show_description(FIELD_LABELS[key], student[key])
        if active is None or len(subjects) == 1:
            show_description("教材版本", student["textbook"])
            show_description("原有成绩描述", student["current_scores"])
            show_description("原有学习基础", student["learning_foundation"])
        for key, record in records.items():
            if key not in current:
                st.markdown(f"**{record['school_stage']} · {record['subject']}**")
                show_subject_summary(record)
        st.caption(f"档案 #{student['id']}")


def show_profile_editor(student: dict) -> None:
    student_id = student["id"]
    st.subheader(f"编辑档案 · {student['name']}")
    prefix = st.session_state["active_edit_prefix"]
    # 小组件重跑不能以正在变化的数据库行替换编辑开始时的底稿。
    base = st.session_state["active_edit_student"]
    revision = base["revision"]
    edited, subject_profiles, summary = profile_form(prefix, base)
    if student["revision"] != revision:
        st.warning("档案已在别处更新。当前表单已保留，请先核对最新档案。")
        with st.expander("对照最新档案"):
            for field, label in FIELD_LABELS.items():
                show_description(label, student[field])
            show_description("学习情况速记", student_summary(student))
            for record in student["subject_profiles"]:
                st.markdown(f"**{record['school_stage']} · {record['subject']}**")
                show_subject_summary(record)
        if st.checkbox("已核对最新档案，以当前表单为准",
                       key=f"{prefix}_accept_revision_{student['revision']}"):
            revision = student["revision"]
    save_col, cancel_col = st.columns(2)
    with save_col:
        submitted = st.button("保存修改", key="edit_submit", type="primary")
    with cancel_col:
        st.button("取消修改", key="edit_cancel", on_click=finish_edit)
    if submitted:
        try:
            update_student(DB_PATH, student_id, edited, subject_profiles, quick_summary=summary,
                           expected_revision=revision)
        except (ValueError, StudentNotFoundError, sqlite3.Error, OSError) as exc:
            show_error(exc)
        else:
            finish_edit()
            notify_and_refresh(f"学生 #{student_id} 的档案已更新。")
    with st.expander("删除学生档案"):
        st.warning(f"将永久删除 #{student_id}：{student['name']}（{student['grade']}）。删除后无法在界面恢复。")
        with st.form(f"delete_form_{student_id}"):
            acknowledged = st.checkbox("我确认删除这位学生的档案", key=f"delete_ack_{student_id}")
            confirmation = st.text_input("输入该学生姓名或称呼以确认", key=f"delete_name_{student_id}")
            delete_submitted = st.form_submit_button("确认永久删除", key="delete_submit")
        if delete_submitted:
            if not acknowledged or confirmation.strip() != student["name"]:
                st.error("未删除：请勾选确认，并准确输入当前学生的姓名或称呼。")
            else:
                try:
                    delete_student(DB_PATH, student_id)
                except (ValueError, StudentNotFoundError, sqlite3.Error, OSError) as exc:
                    show_error(exc)
                else:
                    finish_edit()
                    notify_and_refresh(f"学生 #{student_id} 的档案已删除。")


def main() -> None:
    global DB_PATH
    st.set_page_config(page_title="TutorOS · 教师工作台", page_icon="📘", layout="wide")
    st.html(ROOT / "assets" / "tutoros-ui.css")
    try:
        DB_PATH = isolated_database()
        initialize_database(DB_PATH)
        all_students = list_students(DB_PATH)
        subjects = {row["id"]: row for row in list_subjects(DB_PATH)}
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        if isinstance(exc, RuntimeError):
            st.error(str(exc))
        else:
            show_error(exc)
        st.stop()

    def open_pack(scope, notice):
        select_subject(scope, reset_page_view)
        st.session_state.pop("welcome_step", None)
        st.session_state.update(notice=notice, page="教师工作台" if not subjects else "设置")
        st.rerun()

    if not subjects and not all_students and st.session_state.get("page", "教师工作台") == "教师工作台":
        cold_start(DB_PATH, open_pack, preset=release_preset())
        return

    st.session_state["registered_subject_names"] = tuple(row["name"] for row in subjects.values())
    active_id = st.session_state.get("active_subject")
    if active_id not in subjects:
        active_id = next(iter(subjects), None)
        st.session_state["active_subject"] = active_id
    active_subject = subjects.get(active_id)
    st.session_state["active_subject_name"] = active_subject["name"] if active_subject else None
    generic = active_id not in (None, ENGLISH)
    scoped_students = students_for_subject(DB_PATH, all_students, active_id) if active_id else all_students

    if notice := st.session_state.pop("notice", None):
        st.success(notice)
    # 详情与列表互相替换时，保留老师已经选好的筛选条件。
    for key in ("search", "grade_filter", "prep_filter_student", "prep_start", "prep_end", "prep_archived"):
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]
    if st.session_state.pop("open_created_student", False):
        st.session_state["student_mobile_detail"] = True
        st.session_state["page"] = "学生档案"
        st.session_state.pop("creating_student", None)
        st.session_state["search"] = ""
        st.session_state["grade_filter"] = "全部年级"
    if next_page := st.session_state.pop("page_requested", None):
        st.session_state["page"] = next_page
    if student_id := st.session_state.pop("free_student_requested", None):
        st.session_state["student_mobile_detail"] = True
        st.session_state["selected_student"] = student_id
        st.session_state[f"student_section_{student_id}"] = "计划"
        st.session_state["search"] = ""
        st.session_state["grade_filter"] = "全部年级"
    requested = st.session_state.get("page")
    if requested == "新增学生":
        st.session_state["page"] = "学生档案"
        st.session_state["creating_student"] = True
    elif requested == "知识库":
        st.session_state["page"] = "智能备课"
        st.session_state["prep_knowledge_open"] = True
        st.session_state["kb_section"] = "学科讲解卡"
    elif requested == "备份与检查":
        st.session_state["page"] = "设置"
    profile_editing = st.session_state.get("editing", False)
    if profile_editing and st.session_state.get("selected_student") not in {row["id"] for row in all_students}:
        finish_edit()
        profile_editing = False
    prep_editor = st.session_state.get("prep_editor")
    free_editor = bool(prep_editor and st.session_state.get(prep_editor["prefix"] + "_mode") == "free")
    editing = profile_editing or bool(st.session_state.get("teaching_editor")) or bool(prep_editor) or bool(st.session_state.get("kb_editing"))
    page = st.session_state.setdefault("page", "教师工作台")
    with st.sidebar:
        st.title("TutorOS")
        if subjects:
            def switch_subject():
                selected = st.session_state["subject_picker"]
                if selected is not None:
                    select_subject(selected, reset_page_view)

            if st.session_state.get("subject_picker") != active_id:
                st.session_state["subject_picker"] = active_id
            st.segmented_control("当前学科", list(subjects), format_func=lambda sid: subjects[sid]["name"],
                                 key="subject_picker", disabled=editing, on_change=switch_subject,
                                 label_visibility="collapsed")
        for group, links in NAVIGATION.items():
            st.caption(group)
            for target, label in links.items():
                st.button(label, key=f"nav_{target}",
                          type="primary" if page == target or (target == "学生档案" and page == "课堂记录") else "tertiary",
                          width="stretch", disabled=editing, on_click=switch_page, args=(target,))
        creating = page == "学生档案" and st.session_state.get("creating_student", False)
        render_jobs(DB_PATH, editing=editing and not free_editor, subject_id=active_id)

    if (job_id := st.session_state.get("free_result_id")) and not editing:
        from tutoros.free_prep_ui import render_free_result
        back_label = {"教师工作台":"返回工作台", "学生档案":"返回学生计划"}.get(page, "返回备课列表")
        if st.button(back_label, key="leave_free_result", type="tertiary"):
            st.session_state.pop("free_result_id", None)
            student_id = st.session_state.pop("free_result_student", None)
            if page == "学生档案" and student_id:
                st.session_state["selected_student"] = student_id
                st.session_state[f"student_section_{student_id}"] = "计划"
            st.rerun()
        try:
            names = [student["name"] for student in all_students
                     if student["id"] == st.session_state.get("free_result_student")]
            prep_context(DB_PATH, page, names, job_id=job_id)
            render_free_result(DB_PATH, job_id, f"opened_free_{job_id}", show_budget=False)
        except (ValueError, LookupError, sqlite3.Error, OSError) as exc:
            show_error(exc)
        return

    if page == "学生档案":
        title, action = st.columns([3, 1], vertical_alignment="center")
        title.header("新增学生档案" if creating else "学生")
        action.button("返回学生" if creating else "新增学生", key="student_create_toggle",
                      type="secondary" if creating else "primary", disabled=editing,
                      on_click=set_view, args=("creating_student", not creating))
        if not creating:
            st.button("打开课堂记录", key="nav_课堂记录", type="tertiary", disabled=editing,
                      on_click=switch_page, args=("课堂记录",))
    elif page == "智能备课" and not st.session_state.get("prep_editor"):
        knowledge_open = st.session_state.get("prep_knowledge_open", False)
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            st.header("知识库" if knowledge_open else "备课", width="content")
            if knowledge_open and st.session_state.get("qb_card_origin"):
                from tutoros.questions_ui import return_to_questions
                st.button("返回题库", key="prep_knowledge_toggle", type="tertiary", disabled=editing,
                          on_click=return_to_questions)
            else:
                st.button("返回备课" if knowledge_open else "知识库", key="prep_knowledge_toggle", type="tertiary",
                          disabled=editing, on_click=set_view, args=("prep_knowledge_open", not knowledge_open))
    elif page == "学科知识库":
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            st.header("学科知识库")
            st.button("返回题库", type="tertiary", on_click=switch_page, args=("题库",))
    else:
        st.header(PAGE_LABELS[page])

    if page != "学生档案":
        try:
            if generic and page in {"教师工作台", "课堂记录", "智能备课", "题库"}:
                generic_page(DB_PATH, active_subject, page, scoped_students)
            elif page == "教师工作台":
                render_workbench(DB_PATH, scoped_students, subject_id=active_id)
                st.button("打开课堂记录", key="nav_课堂记录", type="tertiary", disabled=editing,
                          on_click=switch_page, args=("课堂记录",))
            elif page == "课堂记录":
                render_classroom(scoped_students)
            elif page == "智能备课":
                knowledge_open = st.session_state.get("prep_knowledge_open", False)
                if knowledge_open:
                    render_knowledge(DB_PATH)
                else:
                    render_prep(DB_PATH, scoped_students)
            elif page == "题库":
                if active_subject:
                    st.button("打开学科知识库", key="open_subject_library", disabled=editing,
                              on_click=switch_page, args=("学科知识库",))
                render_questions(DB_PATH)
            elif page == "学科知识库":
                if active_id == ENGLISH:
                    render_knowledge(DB_PATH)
                elif active_subject:
                    from tutoros.subject_library_ui import render_subject_library
                    render_subject_library(DB_PATH, active_subject)
                else:
                    st.caption("先在工作台选择学科。")
            elif page == "设置":
                packs, api, backup = st.tabs(("学科包", "API 连接", "备份"))
                with packs:
                    manage_packs(DB_PATH, open_pack)
                with api:
                    connection_form(DB_PATH, key_prefix="settings")
                    render_settings(DB_PATH)
                with backup:
                    render_backup(DB_PATH, ROOT)
                    render_about()
        except (ValueError, LookupError, sqlite3.Error, OSError) as exc:
            show_error(exc)
        return

    if creating:
        mode = st.radio("建档方式", ("详细填写", "一段话建档"), horizontal=True, key="intake_mode")
        if mode == "一段话建档":
            from tutoros.student_intake_ui import render_student_intake
            render_student_intake(DB_PATH)
            return
        nonce = st.session_state.get("create_nonce", 0)
        profile, subject_profiles, summary = profile_form(f"create_{nonce}")
        create_submitted = st.button("保存新学生", key="create_submit", type="primary")
        if create_submitted:
            try:
                student_id = create_student(DB_PATH, profile, subject_profiles, quick_summary=summary)
            except (ValueError, sqlite3.Error, OSError) as exc:
                show_error(exc)
            else:
                st.session_state["create_nonce"] = nonce + 1
                st.session_state["selected_student"] = student_id
                # 页面控件本轮已创建，通过下次运行读取的跳转标记改变导航。
                st.session_state["open_created_student"] = True
                notify_and_refresh(f"学生档案已保存，编号 #{student_id}。")
        return
    else:
        if not all_students:
            st.caption("暂无学生")
            return
        list_col, detail_col = st.columns([1.4, 2.5], gap="large")
        mobile_detail = st.session_state.get("student_mobile_detail", False)
        with list_col.container(key="profile_list_hidden" if mobile_detail else "profile_list"):
            keyword = st.text_input("搜索学生", placeholder="姓名、学科或教材", key="search", disabled=editing)
            grades = ["全部年级", *sorted({s["grade"] for s in all_students})]
            if st.session_state.get("grade_filter") not in grades:
                st.session_state["grade_filter"] = "全部年级"
            selected_grade = st.selectbox("按年级筛选", grades, key="grade_filter", disabled=editing)
        try:
            students = list_students(DB_PATH, keyword, "" if selected_grade == "全部年级" else selected_grade)
        except (sqlite3.Error, OSError) as exc:
            show_error(exc)
            st.stop()
        students.sort(key=lambda row: row["id"])
        if not students:
            list_col.caption("没有匹配的学生")
            list_col.button("清除筛选", on_click=st.session_state.update,
                            args=({"search":"", "grade_filter":"全部年级", "student_mobile_detail":False},))
            return
        by_id = {row["id"]: row for row in students}
        if st.session_state.get("selected_student") not in by_id:
            st.session_state["selected_student"] = students[0]["id"]
        student_id = st.session_state["selected_student"]
        with list_col:
            st.subheader(f"学生列表 · {len(students)} 人")
            names = [row["name"] for row in students]
            for row in students:
                label = f"{row['name']} · {row['grade']} · {row['subjects'] or '学科待补充'}"
                if names.count(row["name"]) > 1:
                    label += f" · #{row['id']}"
                st.button(label, key=f"student_open_{row['id']}", width="stretch",
                          type="primary" if row["id"] == student_id else "secondary", disabled=editing,
                          on_click=select_student, args=(row["id"],))
        try:
            student = get_student(DB_PATH, student_id)
        except (StudentNotFoundError, sqlite3.Error, OSError) as exc:
            show_error(exc)
            return
        with detail_col.container(key="profile_detail" if mobile_detail else "profile_detail_hidden"):
            with st.container(key="profile_back"):
                st.button("返回学生列表", key="student_back_to_list", disabled=editing, on_click=set_view, args=("student_mobile_detail", False))
            if profile_editing:
                show_profile_editor(student)
            else:
                try:
                    if generic:
                        if student_id in {row["id"] for row in scoped_students}:
                            generic_student(DB_PATH, student, active_id, show_profile_summary)
                        else:
                            show_profile_summary(student)
                            st.caption("在档案中添加这门学科后，这里会显示该科课堂与反馈。")
                    else:
                        render_student_teaching(DB_PATH, student, all_students, show_profile_summary,
                                                subject_id=active_id)
                except (ValueError, LookupError, sqlite3.Error, OSError) as exc:
                    show_error(exc)


if __name__ == "__main__":
    main()
