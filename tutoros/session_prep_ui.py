"""课次备课、预览和下载。"""
import streamlit as st
from tutoros.classroom_ui import show_prep_retests
from tutoros.course_prep_ui import render_archive_course, render_plan_menu, render_scheduled_config
from tutoros.prep_layout import prep_columns, prep_context, prep_result_empty
from tutoros.database import connection
from tutoros.free_prep_ui import preview as preview_free, word_picker
from tutoros.free_prep_ui import render_document_preview, render_free_result
from tutoros.free_prep import free_export_blocked

from tutoros.knowledge import get_module
from tutoros.module_export import _student_overview, clean_stem
from tutoros.session_prep import get_prep, has_preparation, lesson_timing, prepare_word, preview_practice, save_prep
from tutoros.sessions import COURSE_KINDS, ROLES


def render_session_prep(db_path, row, names, *, origin="课堂记录", context_people=None):
    sid = row["id"]
    prep = get_prep(db_path, sid)
    can_edit = row["status"] in ("planned", "prepared")
    has_content = has_preparation(prep)
    if not has_content and not can_edit and not row.get("plan_id"):
        return

    revision = prep["revision"] if prep else 0
    key = f"session_prep_{sid}_{revision}"
    slot = f"course_job_{sid}"
    course_plan = row.get("course_plan") or {}
    kinds = course_plan.get("kinds", [])
    planned = [f"{get_module(item['module_id'])['name']}（{ROLES[item['role']]}）"
               for item in row["modules"] if item["phase"] == "planned"]
    people = "、".join(names[student_id] for student_id in row["student_ids"])
    exact = f"{row['session_date']} · 课次 #{sid} · {people}"
    editing_plan = can_edit and (st.session_state.get(f"edit_course_{sid}") or not has_content)
    adopted = prep["blocks"].get("job_id") if prep else None
    job = current_course_job(db_path, row, revision, adopted, slot) if can_edit else None
    prep_context(db_path, origin, context_people or [names[student_id] for student_id in row["student_ids"]],
                 job_id=job or adopted)
    configuration, results = prep_columns(f"session_{sid}")
    with configuration:
        st.subheader("本课备课与 Word")
        st.caption(f"课次 #{sid} · {people}" if editing_plan else exact + f" · {row['duration_minutes']} 分钟")
        plan_labels = [COURSE_KINDS[kind] for kind in kinds]
        if unit := course_plan.get("unit"):
            plan_labels.append(unit["title"])
        plan_labels.extend(planned)
        if plan_labels:
            st.write("当前计划 · " + " / ".join(plan_labels))
        elif has_content and adopted:
            st.write(f"当前备课 · 稿件 #{adopted}")
        else:
            st.write("当前计划 · 尚未设置")
        if error := st.session_state.pop(f"course_error_{sid}", None):
            st.error(error)
        if can_edit:
            def after_archive():
                workspace = st.session_state.get("course_workspace")
                if workspace:
                    st.session_state["page_requested"] = workspace["origin"] or "智能备课"
                    st.session_state.pop("course_workspace", None)

            with st.container(horizontal=True, gap="xsmall"):
                render_plan_menu(row)
                render_archive_course(db_path, row, exact, key=f"course_archive_{sid}", on_archived=after_archive)
            if editing_plan:
                render_scheduled_config(db_path, row=row, prep=prep)
    with results:
        render_session_results(db_path, row, names, prep, revision, key, slot, job, can_edit, has_content)


def render_session_results(db_path, row, names, prep, revision, key, slot, job, can_edit, has_content):
    course_plan = row.get("course_plan") or {}
    kinds = course_plan.get("kinds", [])
    retest_candidates = show_prep_retests(db_path, row, names) if can_edit else 0
    if job:
        with st.container(border=True, key=f"prep_result_{job}"):
            render_free_result(db_path, job, f"{key}_job_{job}", row=row, prep_revision=revision, result_slot=slot,
                               show_budget=False)

    if prep and (history := prep["blocks"].get("previous_preparations")):
        with st.expander("历史备课"):
            for item in reversed(history):
                previous = item["blocks"]
                if previous.get("free"):
                    st.write(f"{previous['free']['title']} · 第 {item['revision']} 版")
                else:
                    papers = previous.get("exports", {}).get("papers", {})
                    st.write(f"模块备课 · 第 {item['revision']} 版" +
                             (" · " + "、".join(f"P{paper}" for paper in papers.values()) if papers else ""))
                if previous_job := previous.get("job_id"):
                    with st.popover(f"查看历史稿 #{previous_job}", key=f"{key}_history_{previous_job}_{item['revision']}",
                                    type="tertiary"):
                        render_free_result(db_path, previous_job, f"{key}_history_detail_{item['revision']}",
                                           row=row, historical=True)

    if not has_content:
        if can_edit and not kinds and retest_candidates:
            if st.button("生成复测练习", key=key + "_make"):
                _build(db_path, row, revision)
        elif not job:
            prep_result_empty()
        return
    blocks = prep["blocks"]
    if "free" in blocks:
        if blocks.get("job_id"):
            ready = render_free_result(db_path, blocks["job_id"], key + "_adopted", row=row,
                                       prep_revision=revision, adopted=True, result_slot=slot, show_budget=False)
        else:
            preview_free(blocks["free"], db_path, key + "_chapter")
            ready = not free_export_blocked(blocks["free"])
        if ready:
            _render_downloads(db_path, row, names, revision, key, has_questions=True,
                              job_id=blocks.get("job_id"), include_quick=True)
        if can_edit and not course_plan and any(m["phase"] == "planned" for m in row["modules"]):
            with st.popover("调整备课", key=key + "_adjust_legacy", type="tertiary"):
                if st.button("改用模块备课", key=key + "_preset"):
                    _build(db_path, row, revision)
        return
    exports = blocks.get("exports") or {}
    retest_count = sum(map(len, exports.get("retests", {}).values())) if exports.get("papers") else retest_candidates
    counts = (("讲解", len(blocks["guides"]), "项"), ("共同练习", len(blocks["practice"]), "题"),
              ("个人回练", sum(map(len, blocks["personal"].values())), "题"), ("复测", retest_count, "题"))
    if labels := [f"{label} {n} {unit}" for label, n, unit in counts if n]:
        st.write(" · ".join(labels))
    notes = blocks.get("notes", {})
    if notes.get("word_quiz"):
        st.write("词汇检测 · " + "、".join(w["en"] for w in notes["word_quiz"]))
    timing = lesson_timing(row["duration_minutes"], blocks)
    if notes.get("timing"):
        st.text(notes["timing"])
    elif timing:
        st.caption("建议课时 · " + " / ".join(f"{label} {minutes} 分钟" for label, minutes in timing))
    for block in ("guides", "practice"):
        for warning in blocks["warnings"].get(block, []):
            st.warning(warning)
    for student_id in blocks.get("personal_shortage", []):
        if int(student_id) in names:
            st.warning(f"{names[int(student_id)]} 有待回练的知识点，目前没有可用新题。")

    try:
        practice, personal = preview_practice(db_path, blocks)
    except ValueError as exc:
        st.warning(str(exc))
    else:
        with st.expander("预览备课"):
            for guide in blocks["guides"]:
                st.markdown(f"**{get_module(guide['module_id'])['name']}**")
                if overview := _student_overview(guide["body"].get("overview", "")):
                    st.text(overview)
                for section in guide["body"]["sections"]:
                    st.write(section["title"])
                    for rule in section["rules"]:
                        st.text(rule)
                    for example in section["examples"]:
                        st.text(f"{example['en']}　{example['cn']}")
            if practice:
                st.markdown("**共同练习**")
                _preview_questions(practice)
            for student_id in row["student_ids"]:
                if questions := personal.get(str(student_id)):
                    st.markdown(f"**{names[student_id]} · 个人回练**")
                    _preview_questions(questions, start=len(practice) + 1)
            for field, label in (("vocabulary", "词汇"), ("homework", "作业")):
                if notes.get(field):
                    st.text(f"{label} · {notes[field]}")
        _render_downloads(db_path, row, names, revision, key,
                          has_questions=bool(practice or any(personal.values()) or notes.get("word_quiz") or retest_count))

    if can_edit:
        with st.popover("调整备课", key=key + "_adjust", type="tertiary"):
            columns = st.columns(4)
            for column, (block, title) in zip(columns, (
                (None, "重做全部"), ("guides", "重做讲解"), ("practice", "重做共同练习"), ("personal", "重做个人回练")
            )):
                if column.button(title, key=key + "_" + (block or "make")):
                    _build(db_path, row, revision, block)
            words = word_picker(key + "_quiz", default=notes.get("word_quiz", []))
            with st.form(key + "_notes"):
                vocabulary = st.text_area("词汇", notes.get("vocabulary", ""))
                homework = st.text_area("作业", notes.get("homework", ""))
                schedule = st.text_area("课时安排", notes.get("timing", ""), placeholder="留空时采用建议课时")
                if st.form_submit_button("保存调整"):
                    _build(db_path, row, revision, "notes",
                           {"vocabulary": vocabulary, "homework": homework, "timing": schedule, "word_quiz": words})



def current_course_job(db_path, row, revision, adopted, slot):
    with connection(db_path) as conn:
        jobs = [item["id"] for item in conn.execute("""
            SELECT id FROM jobs WHERE kind='free_prep'
            AND json_extract(params,'$.archived_at') IS NULL
            AND json_extract(params,'$.session_id')=?
            AND json_extract(params,'$.session_revision')=?
            AND json_extract(params,'$.prep_revision')=?
            AND id<>? ORDER BY id DESC
        """, (row["id"], row["revision"], revision, adopted or 0))]
    selected = st.session_state.get(slot)
    return selected if selected in jobs else next(iter(jobs), None)


def _preview_questions(questions, *, start=1):
    passage_id = None
    for index, question in enumerate(questions, start):
        if question["passage_id"] and question["passage_id"] != passage_id:
            st.text(question["passage_body"])
        passage_id = question["passage_id"]
        original = f"（原题 {question['no']}）" if passage_id and question["no"] is not None else ""
        st.text(f"{index}. {original}{clean_stem(question['stem'])}")
        for letter, option in zip("ABCDE", question["options"]):
            st.text(f"{letter}. {option}")


def _render_downloads(db_path, row, names, revision, key, *, has_questions, job_id=None, include_quick=False):
    if not has_questions:
        st.write("请先加入可用练习。")
        return
    sid = row["id"]
    def preview():
        ids = row["student_ids"]
        student_id = (st.selectbox("预览对象", ids, format_func=names.get, key=key + "_person")
                      if len(ids) > 1 else ids[0])
        files = prepare_word(db_path, sid, prep_revision=revision, student_ids=[student_id], preview=True)
        if student_id not in files:
            raise ValueError("这位学生暂无可预览的练习。")
        return files[student_id][1]
    render_document_preview(preview, key + "_pages")
    key += f"_{row['session_date']}_{row['duration_minutes']}"
    cache_key = key + "_files"
    planned = row["status"] == "planned"
    downloads = st.session_state.get(cache_key)
    audiences = ("student", "teacher", "teacher_quick") if include_quick else ("student", "teacher")
    if planned or not downloads:
        label = "确认备课并生成 Word" if planned else "生成 Word"
        if st.button(label, type="primary", key=key + ("_confirm" if planned else "_export")):
            try:
                downloads = prepare_word(db_path, sid, prep_revision=revision,
                                         confirm_revision=row["revision"] if planned else None, audiences=audiences)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state[cache_key] = downloads
                if st.session_state.get("page") == "课堂记录":
                    st.session_state["session_open_requested"] = sid
                st.rerun()
    for student_id, (paper_id, files) in (downloads or {}).items():
        label = f"{names[student_id]} · 卷号 P{paper_id}" if len(row["student_ids"]) > 1 else f"卷号 P{paper_id}"
        st.write(label)
        labels = {"student": "下载学生卷", "teacher": "下载教师答案", "teacher_quick": "下载教师速讲版"}
        ref = f"#{job_id}" if job_id else f"P{paper_id}"
        for column, audience in zip(st.columns(len(files)), files):
            column.download_button(f"{labels[audience]} ({ref})", files[audience], f"TutorOS-P{paper_id}-{audience}.docx",
                                   mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                   key=f"{cache_key}_{student_id}_{audience}", on_click="ignore")
    if downloads:
        for student_id in row["student_ids"]:
            if student_id not in downloads:
                st.warning(f"{names[student_id]} 暂无可导出的练习。")


def _build(db_path, row, revision, block=None, notes=None):
    try:
        save_prep(db_path, row["id"], session_revision=row["revision"], prep_revision=revision, redo=block, notes=notes)
    except ValueError as exc:
        st.error(str(exc))
    else:
        if st.session_state.get("page") == "课堂记录":
            st.session_state["session_open_requested"] = row["id"]
        st.rerun()
