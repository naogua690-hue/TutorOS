"""一段话建档和批量确认。"""
from uuid import uuid4

import streamlit as st

from tutoros.student_intake import GRADES, confirm_students, parse_students


def render_student_intake(db_path):
    raw = st.text_area("学生资料（每行一位）", placeholder="小林，七年级，英语，阅读比语法熟悉", key="intake_raw")
    if st.button("整理为档案", type="primary"):
        try:
            rows = parse_students(raw)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state["intake_draft"] = {"raw": raw, "rows": rows, "token": uuid4().hex}
    draft = st.session_state.get("intake_draft")
    if not draft or draft["raw"] != raw:
        return
    rows = []
    with st.form("intake_" + draft["token"]):
        for index, row in enumerate(draft["rows"], 1):
            st.text(f"学生 {index}")
            left, mid, right = st.columns(3)
            name = left.text_input("姓名或称呼", row["name"], key=f"intake_name_{index}")
            grade = mid.selectbox("年级", list(GRADES), index=list(GRADES).index(row["grade"]) if row["grade"] in GRADES else None,
                                  key=f"intake_grade_{index}")
            subjects = right.text_input("授课科目", row["subjects"], key=f"intake_subjects_{index}")
            summary = st.text_area("学习速记（可空）", row["summary"], key=f"intake_summary_{index}")
            rows.append({"name": name, "grade": grade, "subjects": subjects, "summary": summary})
        allow = st.checkbox("如有同名学生，仍确认新建独立档案")
        if st.form_submit_button(f"确认建档（{len(rows)} 位）"):
            try:
                ids = confirm_students(db_path, raw, rows, token=draft["token"], allow_same_name=allow)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state.pop("intake_draft", None)
                st.session_state["selected_student"] = ids[0]
                st.session_state["open_created_student"] = True
                st.session_state["notice"] = f"已建档 {len(ids)} 位学生。"
                st.rerun()
