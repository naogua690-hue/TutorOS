"""本课试卷、待复测题号与复测候选。"""
from datetime import date
import sqlite3

import streamlit as st

from tutoros.classroom import (OPEN, followups_for, record_retest, save_retest_selection, selection_version,
                               teaching_view, variant_build_state)
from tutoros.knowledge import get_module, point_names
from tutoros.sessions import get_session, list_sessions


def open_teaching(session_id):
    st.session_state["teach_session_requested"] = session_id


def _open_capture(session_id):
    st.session_state["capture_open_session"] = session_id


def _question(question):
    if question["passage_body"]:
        with st.expander("查看语篇"):
            st.text(question["passage_body"])
    st.text(question["stem"])
    for letter, option in zip("ABCDE", question["options"]):
        st.text(f"{letter}. {option}")
    with st.expander("教师答案与解析"):
        st.text(" / ".join(question["answers"]))
        if question["explanation"]:
            st.text(question["explanation"])


def _set_selection(db_path, sid, student_id, paper_id, key):
    version_key = key + "_version"
    try:
        st.session_state[version_key] = save_retest_selection(
            db_path, sid, student_id, paper_id, st.session_state.get(key) or [],
            expected_version=st.session_state[version_key],
        )
    except (ValueError, sqlite3.Error, OSError) as exc:
        st.session_state["teach_error"] = str(exc)
        st.session_state.pop(key, None)
        st.session_state.pop(version_key, None)


def _point_title(followup):
    point = followup["source"]["point"]
    return point_names().get(point) or get_module(point.split(".")[0])["name"]


def show_prep_retests(db_path, row, names):
    question_count = 0
    for student_id in row["student_ids"]:
        reviews = followups_for(db_path, row, student_id)
        if not reviews:
            continue
        name = names[student_id].split("（#")[0]
        with st.expander(f"{name} · 待复测 {len(reviews)} 项"):
            for review in reviews:
                st.text(_point_title(review))
                if question := review["question"]:
                    question_count += 1
                    st.text(question["stem"])
                else:
                    st.caption(variant_build_state(db_path, review["source"]))
    return question_count


def _show_retests(db_path, row, student_id, key):
    reviews = followups_for(db_path, row, student_id)
    if not reviews:
        return
    with st.expander(f"本课复测 · {len(reviews)} 项"):
        for review in reviews:
            source, saved = review["source"], review["record"] or {}
            st.write(_point_title(review))
            if not (question := review["question"]):
                st.caption("暂无同考点变题。")
                continue
            _question(question)
            passed = saved.get("outcome") == "independent"
            label = "撤回复测通过" if passed else "复测通过"
            if st.button(label, key=f"{key}_retest_{source['id']}_{saved.get('version', 0)}"):
                try:
                    record_retest(db_path, row["id"], student_id, source["id"], passed=not passed,
                                  question_id=question["id"], expected_version=saved.get("version", 0))
                except (ValueError, sqlite3.Error, OSError) as exc:
                    st.error(str(exc))
                else:
                    st.rerun()


def render_teaching(db_path, students):
    today = date.today().isoformat()
    requested = st.session_state.pop("teach_session_requested", None)
    rows = {r["id"]: r for r in list_sessions(db_path, limit=100, subject_id=st.session_state.get("active_subject"))
            if not r["lesson_archived"] and r["status"] in OPEN and r["session_date"] <= today}
    if requested and requested not in rows:
        try:
            target = get_session(db_path, requested)
        except ValueError as exc:
            st.warning(str(exc))
            return
        if (target["archived"] or target["lesson_archived"]
                or target["status"] not in OPEN or target["session_date"] > today):
            st.warning("这节课当前不能讲题，请返回课堂查看。")
            return
        rows[requested] = target
    if not rows:
        st.caption("今天还没有可打开的课次。")
        return
    names = {s["id"]: s["name"] for s in students}
    if requested in rows:
        st.session_state["teach_session"] = requested
    if error := st.session_state.pop("teach_error", None):
        st.error(error)
    labels = {i: f"{r['session_date']} · {'、'.join(names[s] for s in r['student_ids'])} · {r['duration_minutes']} 分钟"
              for i, r in rows.items()}
    sid = st.selectbox("本课", list(rows), key="teach_session",
                       format_func=lambda i: f"{labels[i]} · 课次 {i}" if list(labels.values()).count(labels[i]) > 1 else labels[i])
    row = rows[sid]
    ids = row["student_ids"]
    if len(ids) > 1:
        student_id = st.radio("学生", ids, horizontal=True, key=f"teach_student_{sid}",
                              format_func=lambda i: names[i] if len({names[s] for s in ids}) == len(ids)
                              else f"{names[i]}（学生 {ids.index(i) + 1}）")
    else:
        student_id = ids[0]
    key = f"teach_{sid}_{student_id}"
    _show_retests(db_path, row, student_id, key)
    view = teaching_view(db_path, row, student_id)
    if view["papers"]:
        if len(view["papers"]) > 1:
            paper = st.selectbox("本课试卷", list(view["papers"]), key=key + "_paper",
                                 format_func=lambda i: f"P{i} · {view['papers'][i]}")
            if paper != view["paper_id"]:
                view = teaching_view(db_path, row, student_id, paper)
        paper_id = view["paper_id"]
        numbers = list(view["questions"])
        selected = sorted(r["no"] for r in view["observations"] if r["paper_id"] == paper_id and r["outcome"] == "retest")
        version = selection_version(view["observations"], paper_id)
        control = f"{key}_{paper_id}_pending"
        version_key = control + "_version"
        if version_key in st.session_state and st.session_state[version_key] != version:
            st.session_state[control] = selected
        st.session_state[version_key] = version
        options = dict(default=selected, key=control, on_change=_set_selection,
                       args=(db_path, sid, student_id, paper_id, control))
        if len(numbers) <= 36:
            st.pills("待复测题号", numbers, selection_mode="multi", **options)
        else:
            st.multiselect("待复测题号", numbers, placeholder="输入题号查找", **options)
        if selected:
            st.caption(f"已保存 {len(selected)} 题 · " + "、".join(map(str, selected)))
        with st.expander(f"查看试卷 · P{paper_id}"):
            no = st.selectbox("查看题号", numbers, key=f"{key}_{paper_id}_question")
            item = view["questions"][no]
            if not item["snapshot"]:
                st.caption("旧卷未保存题面，以下为题库现版。请与手上的试卷核对。")
            _question(item["question"])
    else:
        st.caption("本课还没有试卷。")
    st.button("去课后速记", key=key + "_finish", on_click=_open_capture, args=(sid,))
