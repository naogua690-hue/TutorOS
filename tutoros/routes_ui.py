"""学生档案的学习路线与下一课计划。"""
from datetime import date

import streamlit as st

from tutoros.course_prep_ui import open_course_workspace
from tutoros.knowledge import list_modules
from tutoros.routes import list_exams, recommend, remove_exam, save_exam, save_route
from tutoros.sessions import STATUS_LABELS, list_pending_sessions


def _write(action, *args, **kwargs):
    try:
        result = action(*args, **kwargs)
    except ValueError as exc:
        st.error(str(exc))
        return None
    return result if result is not None else True


def render_route(db_path, student_id):
    today = date.today()
    model = recommend(db_path, student_id, today=today)
    route = model["route"]
    modules = {m["id"]: m["name"] for m in list_modules()}
    st.subheader("下次课建议")
    entries = model["recommendations"]
    for entry in entries:
        role = "新讲" if entry["role"] == "teach" else "复习"
        st.text(f"{role} · {modules[entry['module_id']]}\n{entry['reason']}")
    if not entries:
        st.caption("路线上的模块已掌握或跳过。可以自行安排下次课。")
    st.button("安排下次课", key=f"route_schedule_{student_id}", type="primary", on_click=open_course_workspace,
              args=(student_id,))
    for row in list_pending_sessions(db_path, student_id):
        left, right = st.columns([3, 1], vertical_alignment="center")
        left.caption(f"{row['session_date']} · 课次 #{row['id']} · {STATUS_LABELS[row['status']]}")
        right.button("去备课", key=f"route_open_{student_id}_{row['id']}", on_click=open_course_workspace,
                     args=(student_id, row["id"]))
    with st.expander("调整学习路线"):
        st.caption("按先后顺序保留模块。要把某个模块移到后面，可以先移除再重新加入。")
        with st.form(f"route_edit_{student_id}_{route['revision']}"):
            order = st.multiselect("模块顺序", list(modules), default=route["modules"], format_func=modules.get)
            if st.form_submit_button("保存个人路线") and _write(
                save_route, db_path, student_id, order, expected_revision=route["revision"],
            ):
                st.rerun()
    with st.expander("考试日期"):
        for exam in list_exams(db_path, student_id, since=today.isoformat()):
            left, right = st.columns([3, 1])
            left.text(f"{exam['exam_date']} · {exam['title']}")
            if right.button("移除", key=f"route_exam_remove_{exam['id']}"):
                remove_exam(db_path, student_id, exam["id"])
                st.rerun()
        with st.form(f"route_exam_{student_id}", clear_on_submit=True):
            title = st.text_input("考试名称")
            exam_date = st.date_input("日期", min_value=today)
            if st.form_submit_button("添加考试") and _write(save_exam, db_path, student_id, title, exam_date.isoformat()):
                st.rerun()
