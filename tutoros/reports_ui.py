"""核对课堂事实，确认可复制的家长反馈。"""
from collections import Counter
from datetime import date, timedelta
from html import escape
import sqlite3
from uuid import uuid4

import streamlit as st

from tutoros.ai_task import AITaskError
from tutoros.llm import LLMError
from tutoros.parent_feedback import (
    FEEDBACK_MODES, QUICK_NOTE_LIMIT, QuickFeedbackPending, capture_parent_feedback, expand_parent_feedback,
    pending_quick_note, recent_feedback_records,
)
from tutoros.reports import (
    add_voice_sample, available_feedback_sessions, delete_voice_sample, draft_from_facts, generate_report, list_reports,
    list_voice_samples, save_report,
)
from tutoros.students import StudentNotFoundError
from tutoros.subjects import ENGLISH
from tutoros.stage_reports import (
    HEADINGS, generate_stage_report, get_stage_report, list_stage_reports, save_stage_report, stage_report_text,
    stage_report_word,
)


def render_stage_reports(db_path, student, *, subject_id=None):
    student_id = student["id"]
    today = date.today()
    recent = (today - timedelta(days=27), today)
    scope = subject_id or ENGLISH
    suffix = str(student_id) if scope == ENGLISH else f"{student_id}_{scope}"
    selection_key = f"stage_selection_{suffix}"
    edit_key = f"stage_edit_{suffix}"
    selection, revision = st.session_state.get(selection_key, (recent, 0))

    def select_period(period):
        st.session_state[selection_key] = (period, revision + 1)
        st.session_state.pop(edit_key, None)

    window = st.date_input("报告范围", selection, max_value=today, key=f"stage_dates_{suffix}_{revision}",
                           on_change=lambda: st.session_state.pop(edit_key, None))
    st.button("最近四周", key=f"stage_recent_{suffix}", on_click=select_period, args=(recent,))
    period = tuple(day.isoformat() for day in window)
    row = get_stage_report(db_path, student_id, *period, subject_id=scope) if len(period) == 2 else None
    if row:
        _render_stage_report(db_path, student, row, edit_key)
    elif st.button("生成阶段报告", disabled=len(period) != 2, type="primary", key=f"stage_generate_{suffix}"):
        try:
            generate_stage_report(db_path, student_id, *period, subject_id=subject_id)
        except (ValueError, sqlite3.Error) as exc:
            st.error(str(exc))
        else:
            st.rerun()

    other = {r["id"]: (r["period_start"], r["period_end"]) for r in list_stage_reports(db_path, student_id, subject_id=scope)
             if (r["period_start"], r["period_end"]) != period}
    if other:
        with st.expander("历史报告"):
            chosen = st.selectbox("报告日期", list(other), format_func=lambda i: " 至 ".join(other[i]),
                                  key=f"stage_history_{suffix}")
            st.button("打开这份报告", key=f"stage_history_open_{suffix}", on_click=select_period,
                      args=(tuple(date.fromisoformat(day) for day in other[chosen]),))


def _render_stage_report(db_path, student, row, edit_key):
    student_id = student["id"]
    rid, confirmed = row["id"], row["confirmed"]
    st.badge("已确认" if confirmed else "草稿", color="green" if confirmed else "gray")
    body = stage_report_text(row["draft"])
    if not row.get("source_active", True):
        st.info("阶段报告所用课次或课堂记录已作废或变更。当前只保留历史正文。")
        st.text(body)
        return

    def save(text, confirm):
        try:
            save_stage_report(db_path, student_id, rid, text, expected_revision=row["revision"], confirm=confirm,
                              subject_id=row["subject_id"] or ENGLISH)
        except (ValueError, sqlite3.Error) as exc:
            st.error(str(exc))
        else:
            st.session_state.pop(edit_key, None)
            st.rerun()

    if confirmed:
        st.download_button("下载阶段报告 Word", stage_report_word(row, student["name"]),
                           f"阶段学习报告-{row['period_end']}.docx", key=f"stage_word_{rid}", type="primary",
                           on_click="ignore", mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    if st.session_state.get(edit_key) == rid:
        with st.form(f"stage_form_{rid}_{row['revision']}"):
            text = st.text_area("阶段报告正文", body, height=300)
            cancel = st.form_submit_button("取消编辑")
            draft = not confirmed and st.form_submit_button("保存草稿")
            confirm = st.form_submit_button("保存修订" if confirmed else "确认阶段报告", type="primary")
            if cancel:
                st.session_state.pop(edit_key, None)
                st.rerun()
            if draft or confirm:
                save(text, confirm)
    else:
        lines = []
        for line in body.splitlines():
            if line.strip():
                tag = "h4" if line in HEADINGS else "p"
                lines.append(f"<{tag}>{escape(line)}</{tag}>")
        st.html('<div style="overflow-wrap:anywhere">' + "".join(lines) + "</div>")
        st.button("编辑报告", key=f"stage_edit_button_{rid}", on_click=lambda: st.session_state.update({edit_key: rid}))
        if not confirmed and st.button("确认阶段报告", key=f"stage_confirm_{rid}", type="primary"):
            save(body, True)

    with st.expander("查看阶段依据"):
        for item in row["facts"]["lessons"]:
            source = f"课次 #{item['session_id']}" if item["session_id"] else f"课堂记录 #{item['lesson_id']}"
            duration = f"{item['duration_minutes']} 分钟" if item["duration_minutes"] is not None else "课时未记"
            st.write(f"{item['date']} · {source} · {duration}")
        for item in row["facts"]["exams"]:
            st.write(f"{item['date']} · {item['title']} · 考后复盘 #{item['id']}")


VOICE_TYPES = {"lesson": "单次课", "stage": "阶段总结"}

def render_voice_samples(db_path, prefix, *, subject_id=None):
    samples = list_voice_samples(db_path, subject_id=subject_id or ENGLISH)
    if not samples:
        st.info("先粘贴 1–2 条你平时发给家长的微信原文，AI 就能学会你的说话语气。")
        st.caption("也可以直接生成。录入你的风格范本后效果更佳。")
    elif not any(not row["contains_real_names"] for row in samples):
        st.caption("现有范本仅在本机保留。勾选自动脱敏后保存的范本可用于 AI。")

    with st.expander("老师个人风格范本库", key=f"{prefix}_voice_library"):
        text_key = f"{prefix}_voice_text"
        names_key = f"{prefix}_voice_names"
        kind_key = f"{prefix}_voice_kind"
        use_key = f"{prefix}_voice_use"

        def add():
            try:
                add_voice_sample(db_path, st.session_state[text_key], not st.session_state[use_key],
                                 kind=st.session_state[kind_key], extra_names=st.session_state[names_key],
                                 subject_id=subject_id)
            except (ValueError, sqlite3.Error) as exc:
                st.session_state[f"{prefix}_voice_error"] = str(exc)
            else:
                st.session_state[text_key] = ""
                st.session_state[names_key] = ""
                st.session_state[f"{prefix}_voice_notice"] = "已保存范本"

        with st.form(f"{prefix}_voice_form"):
            st.text_area("粘贴一段微信反馈范本", max_chars=1500, key=text_key)
            st.selectbox("范本类型", ("lesson", "stage"), format_func=VOICE_TYPES.get, key=kind_key)
            st.text_input("未建档姓名或昵称（可选，用逗号分隔）", key=names_key)
            st.checkbox("自动脱敏姓名（将学生名替换为 {学生}）并用于 AI 风格模仿", value=True, key=use_key)
            st.form_submit_button("保存范本", on_click=add)
        if error := st.session_state.pop(f"{prefix}_voice_error", None):
            st.error(error)
    if notice := st.session_state.pop(f"{prefix}_voice_notice", None):
        st.toast(notice)

    def remove(sample_id):
        delete_voice_sample(db_path, sample_id, subject_id=subject_id or ENGLISH)
        st.session_state[f"{prefix}_voice_notice"] = "已删除范本"

    if samples:
        with st.expander(f"已保存的范本（{len(samples)}）", expanded=True, key=f"{prefix}_voice_list"):
            for sample in samples:
                preview, action = st.columns([5, 1], vertical_alignment="center")
                label = VOICE_TYPES[sample["kind"]]
                if sample["contains_real_names"]:
                    label += " · 仅本机"
                preview.caption(label)
                preview.text(sample["text"][:40] + ("…" if len(sample["text"]) > 40 else ""))
                action.button("删除", key=f"{prefix}_voice_delete_{sample['id']}",
                              on_click=remove, args=(sample["id"],), help="删除这条范本")


_COPY_HTML = '<button type="button"></button><span role="status" aria-live="polite"></span>'
_COPY_CSS = """
      button { font: inherit; color: var(--st-text-color); background: var(--st-background-color);
               border: 1px solid var(--st-border-color, #888); border-radius: .5rem;
               padding: .4rem .75rem; cursor: pointer; }
      button:hover { color: var(--st-primary-color); border-color: var(--st-primary-color); }
      span { margin-inline-start: .6rem; font-size: .85rem; }
    """
_COPY_JS = """
    export default function({parentElement, data, setTriggerValue}) {
      const button = parentElement.querySelector("button");
      const status = parentElement.querySelector("span");
      button.textContent = data.label;
      button.onclick = async () => {
        const editor = document.querySelector(data.editor);
        const text = editor?.value;
        if (!text?.trim()) {
          status.textContent = "请先填写反馈文案";
          return;
        }
        try {
          await navigator.clipboard.writeText(text);
          status.textContent = "已复制，可直接去微信粘贴";
          if (data.toast) setTriggerValue("copied", true);
        } catch {
          status.textContent = "浏览器未允许复制，请选中文字后手动复制";
        }
      };
    }
    """


def _feedback_editor(prefix, key, label="反馈文字", *, height=165, copy_label="一键复制", copy_toast=False):
    copy_button = st.components.v2.component("tutoros_copy_parent_feedback", html=_COPY_HTML,
                                             css=_COPY_CSS, js=_COPY_JS)
    with st.container(key=f"{prefix}_editor"):
        text = st.text_area(label, height=height, key=key)
        callbacks = {"on_copied_change": lambda: st.toast("已复制，可直接去微信粘贴")} if copy_toast else {}
        copy_button(data={"editor": f".st-key-{prefix}_editor textarea", "label": copy_label, "toast": copy_toast},
                    key=f"{prefix}_copy", **callbacks)
    return text


def _quick_timeline(db_path, student_id, scope):
    import json
    from tutoros.database import connection
    from tutoros.lessons import ACTIVE_LESSON_SQL
    from tutoros.teaching import RecordConflictError, set_archived

    with connection(db_path) as conn:
        records = conn.execute(f"""SELECT l.id,l.lesson_date,l.revision,l.archived,p.body,
           (SELECT count(*) FROM lesson_students peers WHERE peers.lesson_id=l.id) AS participants,
           ({ACTIVE_LESSON_SQL}) AS source_active
           FROM lessons l JOIN lesson_students p ON p.lesson_id=l.id
           WHERE p.student_id=? AND (l.subject_id=? OR
               (l.subject_id IS NULL AND l.subject=(SELECT name FROM subjects WHERE id=?)))
             AND json_extract(p.body,'$.quick_note') IS NOT NULL
           ORDER BY l.lesson_date DESC,l.id DESC LIMIT 20""", (student_id, scope, scope)).fetchall()
    st.subheader("课堂速记时间轴")
    if not records:
        st.caption("这位学生还没有本学科的课堂速记。")
    for row in records:
        personal = json.loads(row["body"])
        title = row["lesson_date"] + (" · 已作废" if not row["source_active"] else "")
        with st.expander(title + " · #" + str(row["id"]), expanded=bool(row["source_active"] and row == records[0])):
            st.text(personal["quick_note"])
            if row["source_active"] and personal.get("weaknesses"):
                st.write("待巩固　" + personal["weaknesses"])
            if not row["archived"] and not row["source_active"]:
                st.caption("关联课次已作废，可在课堂记录中恢复。")
                continue
            action = "恢复速记" if row["archived"] else "作废速记"
            if row["participants"] > 1:
                action = "恢复共同课堂记录" if row["archived"] else "作废共同课堂记录"
                st.caption(f"这条课堂记录包含 {row['participants']} 位学生。")
            if st.button(action, key=f"quick_timeline_{scope}_{student_id}_{row['id']}_{row['revision']}"):
                try:
                    set_archived(db_path, "lesson", row["id"], not row["archived"], row["revision"])
                except RecordConflictError as exc:
                    st.warning(str(exc))
                else:
                    st.rerun()


def render_quick_feedback(db_path, students, *, subject_id=None):
    scope = subject_id or ENGLISH
    suffix = "" if scope == ENGLISH else "_" + scope
    with st.container(border=True):
        st.subheader("一句话速记 / 补录")
        if notice := st.session_state.pop("home_report_notice", None):
            st.toast(notice)
        render_voice_samples(db_path, "home_feedback" + suffix, subject_id=subject_id)
        if not students:
            st.caption("建好学生档案后就可以记课堂速记。")
            return
        names = {s["id"]: f"{s['name']} · {s['grade']}" for s in students}
        repeated = {label for label, count in Counter(names.values()).items() if count > 1}
        labels = {sid: f"{label} · #{sid}" if label in repeated else label for sid, label in names.items()}
        with st.form("home_quick_feedback" + suffix):
            ids = list(names)
            selected = st.session_state.get("selected_student")
            student_id = st.selectbox("学生", ids, format_func=labels.get,
                                      index=ids.index(selected) if selected in ids else 0)
            raw = st.text_area("课堂速记", height=90, max_chars=QUICK_NOTE_LIMIT,
                               placeholder="直接口述或粘贴：今天上了什么、错在哪、留了什么作业；也可直接粘贴以前发给家长的微信总结")
            submitted = st.form_submit_button("记一笔并生成反馈", type="primary")
        pending = pending_quick_note(db_path, student_id, subject_id=scope)
        recover = pending is not None and st.button("打开保存的速记原话", key="home_quick_recover" + suffix,
                                                    help="恢复中断的填写。可手动编辑，或主动点 AI 扩写。")
        if submitted or recover:
            if recover:
                raw, token = pending["note"], pending["request_token"].removeprefix("parent-feedback:")
            else:
                signature = (student_id, date.today(), raw.strip())
                previous, token = st.session_state.get("home_quick_attempt" + suffix, (None, None))
                if previous != signature:
                    token = uuid4().hex
                    st.session_state["home_quick_attempt" + suffix] = (signature, token)
            try:
                with st.spinner("正在记录并生成反馈…"):
                    row, warning = capture_parent_feedback(db_path, student_id, raw, request_token=token,
                                                           recover_saved_note=recover, subject_id=subject_id)
            except QuickFeedbackPending as exc:
                st.warning(str(exc))
            except (ValueError, StudentNotFoundError, sqlite3.Error) as exc:
                st.error(str(exc))
            else:
                st.session_state["home_quick_result" + suffix] = (student_id, row["id"], warning)
                if recover:
                    st.rerun()
        if result := st.session_state.get("home_quick_result" + suffix):
            sid, rid, warning = result
            row = next((r for r in list_reports(db_path, sid, subject_id=scope) if r["id"] == rid), None)
            if row and sid in names:
                st.success(f"{names[sid]} · 已保存课堂速记")
                if warning:
                    st.warning(warning)
                if sid == student_id:
                    _render_draft(db_path, sid, row, prefix="home_quick", copy_label="一键复制微信文案")
    _quick_timeline(db_path, student_id, scope)


def _render_stage_feedback(db_path, student_id, prefix, *, subject_id=None):
    scope = subject_id or ENGLISH
    records = recent_feedback_records(db_path, student_id, subject_id=scope)
    st.caption(f"已带入最近 {len(records)} 条课堂记录。可补充考前重点或直接扩写（150–260 字）。")
    text_key = f"{prefix}_stage_text"
    state_key = f"stage_feedback_value_{student_id}" + ("" if scope == ENGLISH else "_" + scope)
    st.session_state.setdefault(text_key, st.session_state.get(state_key, ""))

    def expand():
        try:
            with st.spinner("正在综合近期课堂记录…"):
                text = expand_parent_feedback(db_path, student_id, "stage", st.session_state[text_key],
                                              records=records, subject_id=subject_id)
        except (ValueError, AITaskError, LLMError) as exc:
            st.session_state[f"{prefix}_stage_error"] = str(exc)
        else:
            st.session_state[text_key] = st.session_state[state_key] = text

    if error := st.session_state.pop(f"{prefix}_stage_error", None):
        st.warning(error)
    text = _feedback_editor(f"{prefix}_stage", text_key, "阶段/考前总结", height=210)
    st.session_state[state_key] = text
    st.button("AI 扩写阶段总结", key=f"{prefix}_stage_expand", on_click=expand)


def _feedback_mode(db_path, student_id, prefix, *, subject_id=None):
    mode = st.radio("反馈模式", list(FEEDBACK_MODES), format_func=FEEDBACK_MODES.get, horizontal=True,
                    key=f"{prefix}_mode")
    if mode == "stage":
        _render_stage_feedback(db_path, student_id, prefix, subject_id=subject_id)
    return mode


def render_lesson_feedback(db_path, session, names):
    """从速记打开当前课次的反馈，复用已有草稿。"""
    st.subheader("本课反馈")
    subject_id = session.get("subject_id")
    suffix = "" if subject_id in (None, ENGLISH) else "_" + subject_id
    render_voice_samples(db_path, "classroom_feedback" + suffix, subject_id=subject_id)
    if notice := st.session_state.pop("report_notice", None):
        st.success(notice)
    def show(student_id):
        if _feedback_mode(db_path, student_id, f"classroom_{student_id}{suffix}", subject_id=subject_id) != "lesson":
            return
        try:
            report = generate_report(db_path, student_id, "lesson", session_id=session["id"], subject_id=subject_id)
        except (ValueError, sqlite3.Error, OSError) as exc:
            st.warning(str(exc))
        else:
            _render_draft(db_path, student_id, report, prefix="classroom")

    ids = session["student_ids"]
    if len(ids) == 1:
        show(ids[0])
    else:
        labels = [names[sid] for sid in ids]
        if len(set(labels)) != len(labels):
            labels = [f"{name} · #{sid}" for name, sid in zip(labels, ids)]
        for tab, student_id in zip(st.tabs(labels), ids):
            with tab:
                show(student_id)


def render_reports(db_path, student_id, *, subject_id=None):
    if notice := st.session_state.pop("report_notice", None):
        st.success(notice)
    scope = subject_id or ENGLISH
    suffix = str(student_id) if scope == ENGLISH else f"{student_id}_{scope}"
    render_voice_samples(db_path, f"feedback_{suffix}", subject_id=subject_id)
    if _feedback_mode(db_path, student_id, f"feedback_{suffix}", subject_id=subject_id) == "stage":
        return
    sessions = {row["id"]: row for row in available_feedback_sessions(db_path, student_id, subject_id=scope)}
    reports_key = f"report_pick_{suffix}"
    requested = st.session_state.pop("report_session_requested", None)
    if sessions:
        if requested in sessions:
            st.session_state[f"report_session_{suffix}"] = requested
        sid = st.selectbox("反馈课次", list(sessions), format_func=lambda key: sessions[key]["session_date"] + f" · #{key}",
                           key=f"report_session_{suffix}")
        if requested in sessions or st.button("生成反馈草稿", type="primary", key=f"report_generate_{suffix}"):
            try:
                report = generate_report(db_path, student_id, "lesson", session_id=sid, subject_id=subject_id)
            except ValueError as exc:
                st.warning(str(exc))
            else:
                st.session_state[reports_key] = report["id"]
    else:
        st.caption("从工作台记一句课堂速记，就能开始写单次课反馈。")
    reports = {row["id"]: row for row in list_reports(db_path, student_id, subject_id=scope)}
    if reports:
        rid = st.selectbox("已保存的反馈", list(reports),
                           format_func=lambda key: f"#{key} · {reports[key]['period_end']} · "
                           + ("已确认" if reports[key]["status"] == "confirmed" else "草稿"), key=reports_key)
        _render_draft(db_path, student_id, reports[rid], prefix="student")


def _render_draft(db_path, student_id, row, *, prefix, copy_label="一键复制"):
    st.markdown("**家长反馈**")
    if not row.get("source_active", True):
        st.caption("这份反馈所用的课次或课堂记录已作废，仅供回查。恢复原记录后可继续编辑。")
        st.text(row.get("final") or row["draft"])
        return
    rid, revision = row["id"], row["revision"]
    key = f"{prefix}_report_{rid}_{revision}"
    text_key = key + "_text"
    state_key = key + "_value"
    st.session_state.setdefault(text_key, st.session_state.get(state_key, row["draft"]))
    text = _feedback_editor(key, text_key, copy_label=copy_label, copy_toast=prefix == "home_quick")
    st.session_state[state_key] = text

    def expand():
        try:
            with st.spinner("正在扩写反馈…"):
                expanded = expand_parent_feedback(db_path, student_id, "lesson", st.session_state[text_key],
                                                  session_id=row["session_id"], subject_id=row.get("subject_id"))
        except (ValueError, AITaskError, LLMError) as exc:
            st.session_state[key + "_error"] = str(exc)
        else:
            st.session_state[text_key] = st.session_state[state_key] = expanded

    if error := st.session_state.pop(key + "_error", None):
        st.warning(f"AI 扩写暂不可用，已保留当前文字。{error}")
    with st.container(horizontal=True):
        if row["kind"] == "lesson":
            st.button("AI 扩写", key=key + "_expand", on_click=expand, help="单次课反馈约 80–130 字")
        keep = row["status"] == "draft" and st.button("保存草稿", key=key + "_keep")
        confirm = st.button("保存反馈", key=key + "_save")
    if keep or confirm:
        try:
            save_report(db_path, student_id, rid, text, expected_revision=revision, confirm=confirm,
                        subject_id=row.get("subject_id"))
        except (ValueError, sqlite3.Error) as exc:
            st.error(str(exc))
        else:
            st.session_state.pop(state_key, None)
            notice_key = "home_report_notice" if prefix == "home_quick" else "report_notice"
            st.session_state[notice_key] = "反馈已保存。" if confirm else "草稿已保存。"
            st.rerun()
    if prefix != "home_quick":
        with st.expander("查看课堂依据"):
            st.text(draft_from_facts(row["facts"]))
