"""课后速记：保存原文、整理、确认。"""
from datetime import date
import sqlite3

import streamlit as st

from tutoros.after_class import (
    ACTIVE, HOMEWORK_OPTIONS, MAX_NOTE, aliases_for, available_papers, blank_note, capture_job_state,
    confirm_capture, paper_numbers, pending_capture, store_capture,
)
from tutoros.classroom import observed_students
from tutoros.jobs import enqueue, worker_alive
from tutoros.knowledge import list_modules, point_names
from tutoros.llm import LLMError
from tutoros.prep_ui import get_client
from tutoros.reports_ui import render_lesson_feedback
from tutoros.sessions import ROLES, create_session, get_session, list_sessions
from tutoros.sessions_ui import session_label

ERRORS = (ValueError, sqlite3.Error, OSError)


def _open_feedback(session_id):
    st.session_state["capture_feedback_session"] = session_id
    st.session_state["capture_notice"] = "课堂记录已保存。"
    st.rerun()


@st.fragment(run_every=2)
def _wait_for_note(db_path, capture_id):
    job = capture_job_state(db_path, capture_id)
    if not job or job["status"] not in ("queued", "running") or not worker_alive(db_path):
        st.rerun()
    st.write("整理中 · 原文已保存")
    if st.button("先手动填写", key=f"capture_manual_{capture_id}"):
        st.session_state["capture_manual"] = capture_id
        st.rerun()


def _confirm_editor(db_path, session, capture, names):
    cid = capture["id"]
    key = f"capture_{cid}"
    aliases = aliases_for(session)
    manual = st.session_state.get("capture_manual") == cid
    draft = capture["parsed"] if capture["parsed"] and not manual else blank_note(aliases)
    job = capture_job_state(db_path, cid)
    if (capture["parsed"] is None and job and job["status"] in ("queued", "running")
            and not manual and worker_alive(db_path)):
        _wait_for_note(db_path, cid)
        return
    if not capture["parsed"]:
        if job and job["status"] == "failed":
            st.warning(job["error"])
        st.caption("原文已保存，可以手动补充课堂内容。")
    with st.expander("查看速记原文"):
        st.text(capture["raw_text"])
        if st.button("修改原文", key=key + "_edit_raw"):
            st.session_state["capture_edit_raw"] = cid
            st.rerun()
    modules = {m["id"]: m["name"] for m in list_modules()}
    points = point_names()
    suggested_roles = {m["id"]: m["role"] for m in draft["modules"]}
    selected = st.multiselect("实际讲到的模块", list(modules), default=list(suggested_roles),
                              format_func=modules.get, key=key + "_modules")
    with st.expander("进阶 · 逐题作答记录"):
        available = available_papers(db_path, session)
        papers = {p["id"]: p for p in available if p["paper_student_id"] is None}
        paper_id = None
        paper_ids = {}
        if papers:
            paper_id = st.selectbox(
                "记录哪份卷子的作答", [None, *papers], key=key + "_paper",
                format_func=lambda pid: f"P{pid} · {papers[pid]['title']}" if pid is not None else "本次不记录作答",
            )
            if paper_id is not None:
                paper_ids = dict.fromkeys(aliases, paper_id)
        if paper_id is None:
            for alias, sid in aliases.items():
                personal = {p["id"]: p for p in available if p["paper_student_id"] == sid}
                if personal:
                    chosen = st.selectbox(f"{names[sid]} 的作答卷", [None, *personal], key=f"{key}_paper_{alias}",
                                          format_func=lambda pid: f"P{pid} · {personal[pid]['title']}" if pid else "本次不记录")
                    if chosen:
                        paper_ids[alias] = chosen
        if paper_ids:
            st.caption("勾选客观题中的错题，其余客观题记为对。开放题可写在课堂表现里。")
    with st.form(key + "_confirm"):
        actual = []
        for mid in selected:
            role = st.selectbox(f"{modules[mid]}的用途", list(ROLES),
                                index=list(ROLES).index(suggested_roles.get(mid, "teach")),
                                format_func=ROLES.get, key=f"{key}_role_{mid}")
            actual.append({"id": mid, "role": role})
        wrong, results = {}, {}
        for alias, sid in aliases.items():
            item = draft["students"][alias]
            st.markdown(f"**{names[sid]}**")
            if paper_ids:
                with st.expander("逐题作答"):
                    if pid := paper_ids.get(alias):
                        numbers = paper_numbers(db_path, pid)
                        wrong[alias] = (st.pills("错题题号", numbers, selection_mode="multi",
                                                 key=f"{key}_wrong_{pid}_{alias}") or []) if numbers else []
            results[alias] = {
                "performance": st.text_area("课堂表现（可空）", item["performance"], key=f"{key}_performance_{alias}"),
                "weak_points": st.multiselect("薄弱细分点（可空）", list(points), default=item["weak_points"],
                                               format_func=points.get, key=f"{key}_weak_{alias}"),
                "homework_status": st.selectbox("上次作业检查", HOMEWORK_OPTIONS,
                                                index=HOMEWORK_OPTIONS.index(item["homework_status"]),
                                                format_func=lambda value: value or "未记录", key=f"{key}_homework_{alias}"),
            }
        homework = st.text_area("本次共同作业（可空）", draft["homework"])
        next_focus = st.text_area("下次重点（可空）", draft["next_focus"])
        unclear = st.text_area("待确认事项（可空）", "\n".join(draft["unclear"]))
        if st.form_submit_button("确认保存", type="primary"):
            try:
                confirm_capture(db_path, cid, {
                    "modules": actual, "students": results, "homework": homework, "next_focus": next_focus,
                    "unclear": [line for line in unclear.splitlines() if line.strip()],
                }, paper_ids=paper_ids, wrong=wrong)
            except ERRORS as exc:
                st.error(str(exc))
            else:
                _open_feedback(session["id"])


def _create(db_path, names):
    with st.form("capture_session_create"):
        ids = st.multiselect("本课学生", list(names), format_func=names.get, max_selections=2)
        day = st.date_input("实际授课日期", value=date.today(), max_value=date.today())
        minutes = st.number_input("实际课时（分钟）", min_value=1, max_value=720, value=120)
        if st.form_submit_button("新建本次课"):
            try:
                sid = create_session(db_path, day.isoformat(), ids, duration_minutes=minutes)
            except ERRORS as exc:
                st.error(str(exc))
            else:
                st.session_state["capture_open_session"] = sid
                st.rerun()


def render_after_class(db_path, students):
    if notice := st.session_state.pop("capture_notice", None):
        st.success(notice)
    if error := st.session_state.pop("capture_error", None):
        st.warning(error)
    if not students:
        st.write("请先在「学生」中建档。")
        return
    opened = st.session_state.pop("capture_open_session", None)
    if opened is not None:
        st.session_state.pop("capture_feedback_session", None)
    if feedback_id := st.session_state.get("capture_feedback_session"):
        if st.button("返回速记", key="capture_feedback_back"):
            st.session_state.pop("capture_feedback_session", None)
            st.rerun()
        try:
            session = get_session(db_path, feedback_id)
        except ERRORS as exc:
            st.error(str(exc))
            return
        if (session["archived"] or session["lesson_archived"] or session["lesson_id"] is None
                or session["status"] not in ("taught", "recorded", "reported")):
            st.warning("这节课没有可用的已确认记录。")
            return
        render_lesson_feedback(db_path, session, {student["id"]: student["name"] for student in students})
        return
    names = {student["id"]: f"{student['name']}（#{student['id']}）" for student in students}
    today = date.today().isoformat()
    sessions = {row["id"]: row for row in list_sessions(db_path, subject_id=st.session_state.get("active_subject"))
                if not row["lesson_archived"] and row["status"] in ACTIVE and row["session_date"] <= today}
    if opened and opened not in sessions:
        try:
            target = get_session(db_path, opened)
        except ERRORS as exc:
            st.warning(str(exc))
            return
        if (target["archived"] or target["lesson_archived"]
                or target["status"] not in ACTIVE or target["session_date"] > today):
            st.warning("这节课当前不能新增速记，请返回课堂查看。")
            return
        sessions[opened] = target
    if not sessions:
        st.caption("没有可记录的课次，可以现在新建。")
        _create(db_path, names)
        return
    if opened in sessions:
        st.session_state["capture_session"] = opened
    selected = st.selectbox("本次课", [*sessions, None], key="capture_session",
                            format_func=lambda sid: session_label(sessions[sid], names) if sid is not None else "新建本次课")
    if selected is None:
        _create(db_path, names)
        return
    session = sessions[selected]
    capture = pending_capture(db_path, selected)
    editing = capture and st.session_state.get("capture_edit_raw") == capture["id"]
    if capture and not editing:
        _confirm_editor(db_path, session, capture, names)
        return
    raw = st.text_area("英语课后速记", value=capture["raw_text"] if editing else "", max_chars=MAX_NOTE,
                       placeholder="写下实际讲了什么、学生表现、作业或下次重点。", key=f"capture_raw_{selected}")
    observed = observed_students(db_path, session) if not capture else []
    if observed:
        label = "确认本课并查看反馈" if len(session["student_ids"]) == 1 else "确认两人出席并查看反馈"
        if st.button(label, type="primary", key=f"capture_finish_observed_{selected}"):
            try:
                cid = store_capture(db_path, selected, raw if raw.strip() else "本课已有讲题观察。",
                                    expected_revision=session["revision"], preserve_pending=True)
                confirm_capture(db_path, cid, blank_note(aliases_for(session)))
            except ERRORS as exc:
                st.error(str(exc))
            else:
                _open_feedback(selected)
    if st.button("整理", type="secondary" if observed else "primary", key=f"capture_parse_{selected}"):
        try:
            cid = store_capture(db_path, selected, raw, expected_revision=session["revision"])
        except ERRORS as exc:
            st.error(str(exc))
            return
        try:
            if worker_alive(db_path) and get_client(db_path) is not None and capture_job_state(db_path, cid) is None:
                enqueue(db_path, "lesson_note_parse", {"capture_id": cid}, dedupe_key=f"lesson-note:{cid}")
        except ERRORS + (LLMError,) as exc:
            st.session_state["capture_error"] = "原文已保存。未能排队整理，可以直接手动填写。" + str(exc)
        st.session_state.pop("capture_edit_raw", None)
        st.rerun()
