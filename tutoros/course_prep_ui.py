"""Shared course scope and the editor for a scheduled lesson."""
from datetime import date, timedelta

import streamlit as st

from tutoros import free_prep_ui
from tutoros.free_prep_ui import word_picker
from tutoros.knowledge import list_modules
from tutoros.llm import LLMError
from tutoros.session_prep import get_prep, save_prep
from tutoros.sessions import (
    COURSE_KINDS, ROLES, archive_session, course_anchor, create_session, get_session, update_session_plan,
)
from tutoros.syllabus import list_grade_books, list_units


def english_students(students):
    return [student for student in students if "英语" in student["subjects"].split("、")]


def student_options(students):
    return {student["id"]: f"{student['name']} · {student['grade']} · #{student['id']}" for student in students}


def open_course_workspace(student_id=None, session_id=None, *, edit=False, origin=None):
    from tutoros.workbench_ui import navigate

    origin = origin or st.session_state.get("page")
    navigate("智能备课")
    st.session_state["course_workspace"] = {"student_id": student_id, "session_id": session_id, "origin": origin}
    if edit and session_id:
        st.session_state[f"edit_course_{session_id}"] = True


def return_from_workspace(workspace):
    from tutoros.workbench_ui import navigate

    origin = workspace["origin"] or "智能备课"
    navigate(origin, workspace["student_id"] if origin == "学生档案" else None)


def scope_fields(key, plan=None, modules=()):
    plan = plan or {}
    kinds = st.pills("课型（可多选）", list(COURSE_KINDS), selection_mode="multi", default=plan.get("kinds", []),
                     format_func=COURSE_KINDS.get, key=key + "_kinds")
    draft, selected = {"kinds": kinds}, []
    if "module" in kinds:
        names = {item["id"]: item["name"] for item in list_modules()}
        for role, label in ROLES.items():
            default = [module for module, purpose in modules if purpose == role]
            chosen = st.multiselect(label + "模块", list(names), default=default, format_func=names.get,
                                    placeholder="选择" + label + "模块", key=key + "_" + role)
            selected.extend((module, role) for module in chosen)
    if "unit" in kinds:
        saved = plan.get("unit") or {}
        books = list(list_grade_books())
        selected_book = saved.get("book")
        book = st.selectbox("教材册别", books, index=books.index(selected_book) if selected_book in books else None,
                            placeholder="选择教材册别", key=key + "_book")
        if book:
            units = {item["unit_code"]: item["title"] for item in list_units(book) if not item["unit_code"].endswith("-CUSTOM")}
            saved_unit = saved.get("code")
            unit = st.selectbox("教材单元", list(units), index=list(units).index(saved_unit) if saved_unit in units else None,
                                format_func=units.get, placeholder="选择教材单元", key=key + "_unit_" + book)
            draft["unit"] = {"book": book, "code": unit}
    return draft, selected


@st.dialog("作废课次")
def confirm_archive_course(db_path, row, label, on_archived):
    st.write(label)
    if st.button("确认作废这节课", type="primary"):
        try:
            archive_session(db_path, row["id"], expected_revision=row["revision"])
        except ValueError as exc:
            st.error(str(exc))
        else:
            if on_archived:
                on_archived()
            st.session_state["notice"] = "课次已作废。"
            st.rerun()


def render_archive_course(db_path, row, label, *, key, on_archived=None):
    if st.button("作废课次", key=key, type="tertiary"):
        confirm_archive_course(db_path, row, label, on_archived)


def render_plan_menu(row):
    sid = row["id"]
    edit_key = f"edit_course_{sid}"
    key = f"course_{sid}_{row['revision']}"
    reset_key = key + "_reset"
    menu_key = f"course_modify_{sid}"
    with st.popover("修改/清空计划", key=menu_key, type="tertiary", on_change="rerun"):
        st.button("修改计划", key=key + "_edit", type="tertiary",
                  on_click=st.session_state.update, args=({edit_key: True, menu_key: False},))
        st.button("清空计划", key=key + "_clear", type="tertiary", on_click=st.session_state.update,
                  args=({edit_key: True, menu_key: False, reset_key: st.session_state.get(reset_key, 0) + 1},))


def render_scheduled_config(db_path, *, row=None, prep=None, students=(), student_id=None):
    sid = row["id"] if row else None
    prep_revision = prep["revision"] if prep else 0
    key = f"course_{sid}_{row['revision']}" if row else "course_new"
    reset_key = key + "_reset"
    plan = (row.get("course_plan") or {}) if row else {}
    modules = [(item["module_id"], item["role"]) for item in row["modules"] if item["phase"] == "planned"] if row else []
    if modules and not plan:
        plan = {"kinds": ["module"]}
    reset = st.session_state.get(reset_key, 0)
    if reset:
        plan, modules = {}, []

    if row:
        ids = row["student_ids"]
    else:
        names = student_options(english_students(students))
        ids = st.multiselect("关联学生", list(names), default=[student_id] if student_id in names else [],
                             max_selections=2, format_func=names.get, key=f"{key}_{student_id}_students")
    fields_key = f"{key}_fields_{reset}"
    draft, selected = scope_fields(fields_key, plan, modules)
    kinds = draft["kinds"]
    if "free" in kinds:
        draft["free_brief"] = st.text_area("这次想怎么上、怎么练？", value=plan.get("free_brief", ""),
                                          max_chars=6000, key=fields_key + "_brief")
    words_key = f"course_words_{sid}"
    words = []
    default_date = date.fromisoformat(row["session_date"]) if row else date.today() + timedelta(days=7)
    default_minutes = row["duration_minutes"] if row else 120
    visible_date = st.session_state.get(key + "_day", default_date)
    visible_minutes = st.session_state.get(key + "_minutes", default_minutes)
    date_label = f"日期 {visible_date:%m/%d}" if visible_date else "授课日期"
    minutes_label = f"{visible_minutes} 分钟" if visible_minutes else "课时"
    with st.container(horizontal=True, gap="xsmall", key=f"prep_props_{key}"):
        with st.popover(date_label, key=key + "_property_date", help="修改授课日期"):
            scheduled = st.date_input("授课日期", default_date, key=key + "_day")
        with st.popover(minutes_label, key=key + "_property_minutes", help="修改课时"):
            minutes = st.number_input("课时（分钟）", min_value=1, max_value=720,
                                      value=default_minutes, key=key + "_minutes")
        if kinds and ("free" in kinds or kinds == ["module"]):
            with st.popover("指定词汇" if "free" in kinds else "加测单词", key=key + "_property_words"):
                words = word_picker(fields_key + "_words", default=() if reset else st.session_state.get(words_key, ()))
    with st.container(horizontal=True):
        generate = st.button("确认并立即备课", type="primary", disabled=not kinds or not ids, key=key + "_generate")
        schedule = st.button("仅保存计划" if row else "仅安排课次", disabled=not ids, key=key + "_save")
    if not (generate or schedule):
        return
    if generate and "free" in kinds and not draft.get("free_brief", "").strip():
        st.info("请填写这节自由课的要求。")
        return
    plan_to_save = draft if kinds else None
    try:
        if row:
            update_session_plan(db_path, sid, scheduled.isoformat(), minutes, selected, plan_to_save,
                                expected_revision=row["revision"], prep_revision=prep_revision)
        else:
            sid = create_session(db_path, scheduled.isoformat(), ids, duration_minutes=minutes, modules=selected,
                                 reuse_same_plan=True, course_plan=plan_to_save, subject_id=st.session_state.get("active_subject"))
    except ValueError as exc:
        st.error(str(exc))
        return

    if workspace := st.session_state.get("course_workspace"):
        st.session_state["course_workspace"] = {**workspace, "session_id": sid}
    else:
        st.session_state["session_open_requested"] = sid

    slot = f"course_job_{sid}"
    if generate:
        st.session_state[f"course_words_{sid}"] = words
        current = get_session(db_path, sid)
        saved_prep = get_prep(db_path, sid)
        revision = saved_prep["revision"] if saved_prep else 0
        st.session_state.pop(slot, None)
        try:
            if kinds == ["module"]:
                save_prep(db_path, sid, session_revision=current["revision"], prep_revision=revision,
                          notes={"word_quiz": words} if words else None)
            else:
                brief = (current["course_plan"].get("free_brief") if "free" in kinds else "按本课已选的教学范围备课。")
                params = {"entry": f"session_{sid}", "brief": brief, "anchor": course_anchor(current), "words": words,
                          "students": current["student_ids"], "session_id": sid, "session_revision": current["revision"],
                          "prep_revision": revision}
                if "free" not in kinds:
                    params["scope_only"] = True
                st.session_state[slot] = free_prep_ui._submit_free(db_path, params)
        except (ValueError, LLMError) as exc:
            st.session_state[f"course_error_{sid}"] = str(exc)
            st.session_state[f"edit_course_{sid}"] = True
        else:
            st.session_state.pop(f"edit_course_{sid}", None)
    else:
        st.session_state.pop(slot, None)
        st.session_state.pop(f"course_words_{sid}", None)
        st.session_state.pop(f"edit_course_{sid}", None)
        st.session_state["notice"] = f"课次 #{sid} 的计划已保存。"
    st.session_state.pop(reset_key, None)
    st.rerun()
