"""课堂记录页的课次管理。"""
from datetime import date

import streamlit as st
from tutoros.classroom_ui import open_teaching
from tutoros.course_prep_ui import english_students, open_course_workspace, render_archive_course

from tutoros.knowledge import list_modules
from tutoros.session_prep import adopt_free_prep, confirmed_independent_preps, get_prep
from tutoros.session_prep_ui import render_session_prep
from tutoros.sessions import (
    COURSE_KINDS, ROLES, STATUS_LABELS, advance_session, available_links, create_session, get_session,
    list_archived_sessions, list_sessions, restore_session, save_manual_preparation,
)
from tutoros.subjects import ENGLISH


def session_label(row, names):
    students = "、".join(names.get(sid, f"#{sid}") for sid in row["student_ids"])
    return f"{row['session_date']} · {students} · {STATUS_LABELS[row['status']]} · #{row['id']}"


def _change(action, message, *args, **kwargs):
    try:
        action(*args, **kwargs)
    except ValueError as exc:
        st.session_state["session_error"] = str(exc)
    else:
        st.session_state["session_notice"] = message


def render_sessions(db_path, students, *, subject_id=None):
    names = {s["id"]: s["name"] if sum(p["name"] == s["name"] for p in students) == 1
             else f"{s['name']}（#{s['id']}）" for s in students}
    module_names = {m["id"]: m["name"] for m in list_modules()}
    generic = subject_id not in (None, ENGLISH)
    english = [] if generic else english_students(students)
    english_ids = {student["id"] for student in english}
    if english:
        st.button("安排新课次", key="classroom_schedule", type="primary", on_click=_schedule_selected,
                  args=(db_path, english_ids))
    if generic and names or subject_id is None and names.keys() - english_ids:
        render_other_subject_schedule(db_path, names, subject_id=subject_id)
    elif generic:
        st.caption("先给学生档案添加这门学科，再安排课次。")
    rows = {row["id"]: row for row in list_sessions(db_path, subject_id=subject_id)}
    if requested := st.session_state.pop("session_open_requested", None):
        try:
            target = rows.get(requested) or get_session(db_path, requested, subject_id=subject_id)
            if target["archived"]:
                raise ValueError("该课次已作废。")
        except ValueError as exc:
            st.warning(str(exc))
        else:
            rows[requested] = target
            st.session_state["session_selected"] = requested
    if not rows:
        st.caption("暂无课次。")
        if error := st.session_state.pop("session_error", None):
            st.error(error)
    else:
        _render_selected(db_path, rows, names, english_ids, module_names)
    _render_archive(db_path, names, subject_id=subject_id)


def _schedule_selected(db_path, english_ids):
    student_id = st.session_state.get("selected_student")
    if student_id in english_ids:
        open_course_workspace(student_id)
        return
    selected = st.session_state.get("session_selected")
    student_id = None
    if selected is not None:
        row = get_session(db_path, selected)
        ids = [student for student in row["student_ids"] if student in english_ids]
        if not row["archived"] and len(ids) == 1:
            student_id = ids[0]
    open_course_workspace(student_id)


def _restore(db_path, row):
    _change(restore_session, "课次已恢复。", db_path, row["id"], expected_revision=row["revision"])
    if "session_error" not in st.session_state:
        st.session_state["session_open_requested"] = row["id"]


def _render_archive(db_path, names, *, subject_id=None):
    with st.expander("已作废课次", on_change="rerun") as archive:
        if not archive.open:
            return
        rows = {row["id"]: row for row in list_archived_sessions(db_path, subject_id=subject_id)}
        if not rows:
            st.caption("暂无已作废课次。")
            return
        sid = st.selectbox("选择要恢复的课次", list(rows),
                           format_func=lambda sid: session_label(rows[sid], names), key="session_archive_selected")
        st.button("恢复课次", key="session_restore", on_click=_restore, args=(db_path, rows[sid]))


def render_other_subject_schedule(db_path, names, *, subject_id=None):
    suffix = "_" + subject_id if subject_id else ""
    with st.popover("安排新课次" if subject_id else "安排其他学科课次", key="classroom_other_schedule" + suffix):
        with st.form("session_create" + suffix):
            day = st.date_input("授课日期", value=date.today())
            active = st.session_state.get("selected_student")
            ids = st.multiselect("学生", list(names), default=[active] if active in names else [],
                                 max_selections=2, format_func=names.get)
            minutes = st.number_input("课时（分钟）", min_value=1, max_value=720, value=120)
            if st.form_submit_button("安排这节课"):
                try:
                    sid = create_session(db_path, day.isoformat(), ids, duration_minutes=minutes,
                                         subject_id=subject_id)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["session_notice"] = f"课次 #{sid} 已安排。"
                    st.session_state["session_selected"] = sid
                    st.rerun()


def _render_selected(db_path, rows, names, english_ids, module_names):
    labels = {sid: session_label(row, names) for sid, row in rows.items()}
    ids = list(labels)
    current = st.session_state.get("session_selected")
    key = f"session_picker_{hash(tuple(labels.items()))}"
    if current in labels and st.session_state.get(key) != current:
        st.session_state[key] = current
    sid = st.selectbox("查看课次", ids, format_func=labels.__getitem__, key=key,
                       on_change=lambda: st.session_state.update(session_selected=st.session_state[key]))
    st.session_state["session_selected"] = sid
    row = rows[sid]
    if error := st.session_state.pop("session_error", None):
        st.error(error)
    if notice := st.session_state.pop("session_notice", None):
        st.success(notice)
    course_plan = row.get("course_plan")
    class_info = ["课时未记" if row["note"] == "课时未记" else f"{row['duration_minutes']} 分钟"]
    if course_plan:
        class_info.append("＋".join(COURSE_KINDS[kind] for kind in course_plan["kinds"]))
        if unit := course_plan.get("unit"):
            class_info.append(f"{unit['book']} · {unit['title']}")
    st.caption(" · ".join(class_info))
    for phase, label in (("planned", "计划"), ("actual", "实际")):
        items = [f"{module_names.get(m['module_id'], m['module_id'])}（{ROLES[m['role']]}）"
                 for m in row["modules"] if m["phase"] == phase]
        if phase == "planned" and course_plan and "module" not in course_plan["kinds"]:
            continue
        if items:
            st.text(f"{label}：{'、'.join(items)}")
    english = set(row["student_ids"]) <= english_ids
    generic = row["subject_id"] not in (None, ENGLISH)
    future = row["session_date"] > date.today().isoformat()
    if row["status"] in ("prepared", "taught"):
        with st.container(horizontal=True):
            if row["status"] == "prepared":
                st.button("标为已上课", key=f"session_advance_{sid}_taught", disabled=future,
                          type="primary", on_click=_change,
                          args=(advance_session, "已标为上课。", db_path, sid, "taught"),
                          kwargs={"expected_revision": row["revision"]})
            if english and not future:
                st.button("讲题与待复测题号", key=f"teach_lesson_{sid}", on_click=open_teaching, args=(sid,))
                st.button("写本课速记", key=f"capture_lesson_{sid}", on_click=st.session_state.update,
                          args=({"capture_open_session": sid},), type="primary" if row["status"] == "taught" else "secondary")
        if row["status"] == "prepared" and future:
            st.caption(f"授课日期为 {row['session_date']}，提前上课请先修改课次日期。")
    if english:
        if row["lesson_id"] is not None and not row["lesson_archived"] and row["status"] in ("taught", "recorded", "reported"):
            st.button("查看本课反馈" if row["status"] == "reported" else "写本课反馈", key=f"feedback_lesson_{sid}",
                      on_click=st.session_state.update,
                      args=({"classroom_view":"速记", "capture_feedback_session":sid},))
        if row["status"] == "planned":
            _render_independent_link(db_path, row)
        render_session_prep(db_path, row, names)
    if generic:
        if row["status"] == "planned":
            if row["subject_id"] == "math":
                _render_independent_link(db_path, row)
            with st.form(f"manual_prep_{sid}"):
                notes = st.text_area("备课记录", max_chars=6000)
                if st.form_submit_button("保存备课并标为已备课"):
                    try:
                        save_manual_preparation(db_path, sid, row["subject_id"], notes, expected_revision=row["revision"])
                    except ValueError as exc:
                        st.error(str(exc))
                    else:
                        st.rerun()
        elif (prep := get_prep(db_path, sid)) and prep["blocks"].get("manual_notes"):
            st.text(prep["blocks"]["manual_notes"])
        if row["lesson_id"] is not None and not row["lesson_archived"]:
            from tutoros.reports_ui import render_lesson_feedback
            with st.expander("本课反馈"):
                render_lesson_feedback(db_path, row, names)
    transition = {"planned": ("plan", "prepared", "关联已确认的备课包", "plan_id"),
                  "taught": ("lesson", "recorded", "关联本次课堂记录", "lesson_id")}.get(row["status"])
    if (course_plan or generic) and row["status"] == "planned":
        transition = None
    if transition:
        kind, status, label, field = transition
        options = available_links(db_path, row, kind)
        selected = st.selectbox(label, [None, *options], format_func=lambda value: options.get(value, "请选择"),
                                key=f"session_link_{sid}_{kind}")
        st.button(label, key=f"session_advance_{sid}_{status}", disabled=selected is None, on_click=_change,
                  args=(advance_session, f"课次已更新为{STATUS_LABELS[status]}。", db_path, sid, status),
                  kwargs={"expected_revision": row["revision"], field: selected})
    if not english or row["status"] not in ("planned", "prepared"):
        render_archive_course(db_path, row, session_label(row, names), key=f"session_archive_{sid}")


def _render_independent_link(db_path, row):
    options = confirmed_independent_preps(db_path, row)
    if not options:
        return
    sid = row["id"]
    job = st.selectbox("已确认的独立备课", [None, *options],
                       format_func=lambda key: options.get(key, "请选择"), key=f"independent_prep_{sid}")
    prep = get_prep(db_path, sid)
    st.button("关联这份独立备课", key=f"link_independent_prep_{sid}", disabled=job is None,
              on_click=_change, args=(adopt_free_prep, "独立备课已关联。", db_path, sid, job),
              kwargs={"session_revision": row["revision"], "prep_revision": prep["revision"] if prep else 0,
                      "independent": True})
