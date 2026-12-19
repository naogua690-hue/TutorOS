"""Subject selection, empty-state setup and the generic teaching workspace."""
from datetime import date

import streamlit as st

from tutoros.lessons import list_lessons
from tutoros.reports_ui import render_quick_feedback, render_reports, render_stage_reports
from tutoros.sessions import STATUS_LABELS, list_sessions
from tutoros.sessions_ui import render_sessions
from tutoros.subject_packs import import_pack
from tutoros.subjects import ENGLISH, MATH, add_subject
from tutoros.workbench_ui import next_actions


def select_subject(subject_id, reset):
    reset()
    for key in ("session_selected", "session_open_requested", "capture_open_session", "report_session_requested",
                "prep_editor", "student_detail_tab", "classroom_view", "teaching_open_session"):
        st.session_state.pop(key, None)
    st.session_state.update(active_subject=subject_id, subject_menu=False)


def subject_setup(db_path, reset):
    with st.container(border=True):
        st.subheader("设置授课学科")
        choose, upload = st.tabs(("选择或新建学科", "导入学科包 .zip"))
        with choose:
            with st.form("subject_create"):
                label = st.text_input("学科名称", max_chars=40, placeholder="如英语、数学或自定义学科")
                if st.form_submit_button("选择或新建学科", type="primary"):
                    try:
                        sid = add_subject(db_path, label)
                    except ValueError as exc:
                        st.error(str(exc))
                    else:
                        select_subject(sid, reset)
                        st.rerun()
        with upload:
            with st.form("subject_import"):
                package = st.file_uploader("选择学科包 .zip", type=["zip"])
                if st.form_submit_button("导入学科包 .zip", type="primary"):
                    try:
                        if package is None:
                            raise ValueError("请先选择学科包 .zip。")
                        sid, added = import_pack(db_path, package.getvalue())
                    except ValueError as exc:
                        st.error(str(exc))
                    else:
                        select_subject(sid, reset)
                        st.session_state["notice"] = "学科包已导入。" if added else "该学科包版本已存在。"
                        st.rerun()


def _open_session(student_id, session_id=None):
    st.session_state.update(page="课堂记录", selected_student=student_id)
    if session_id is not None:
        st.session_state["session_open_requested"] = session_id


def generic_page(db_path, subject, page, students):
    scope = subject["id"]
    if page == "教师工作台":
        render_quick_feedback(db_path, students, subject_id=scope)
        if rows := next_actions(db_path, students, date.today().isoformat(), subject_id=scope):
            st.subheader("下一步")
            for row in rows:
                student, session = row["student"], row["session"]
                label = row["action"] if row["action"] not in {"去备课", "查看已备课", "讲题"} else "查看课次"
                st.button(f"{student['name']} · {label}", key=f"subject_action_{scope}_{student['id']}",
                          on_click=_open_session, args=(student["id"], session["id"] if session else None))
    elif page == "课堂记录":
        render_sessions(db_path, students, subject_id=scope)
    elif page in {"智能备课", "题库"}:
        if page == "智能备课":
            if scope == MATH:
                from tutoros.math_prep_ui import render_math_prep
                render_math_prep(db_path, students)
            st.caption("在课次中填写并回查本学科的手工备课。")
            st.button("打开课堂", on_click=_open_session, args=(st.session_state.get("selected_student"),))
        else:
            from tutoros.subject_library_ui import render_subject_library
            render_subject_library(db_path, subject)



def generic_student(db_path, student, scope, show_profile):
    show_profile(student)
    with st.expander("本学科课堂"):
        for lesson in list_lessons(db_path, student["id"], subject_id=scope, with_personal=True):
            st.caption(lesson["lesson_date"])
            st.text(lesson["personal_body"].get("quick_note") or lesson["body"]["content"])
    with st.expander("本学科课次"):
        for session in list_sessions(db_path, student["id"], subject_id=scope, include_archived=True):
            st.caption(f"#{session['id']} · {session['session_date']} · "
                       + ("已作废" if session["archived"] else STATUS_LABELS[session["status"]]))
    with st.expander("微信短反馈（直接复制）"):
        render_reports(db_path, student["id"], subject_id=scope)
    with st.expander("阶段学习报告（归档）"):
        render_stage_reports(db_path, student, subject_id=scope)
    if scope == MATH:
        from tutoros.math_prep_ui import render_math_prep
        with st.expander("数学备课与历史稿"):
            render_math_prep(db_path, [student], student_id=student["id"])
