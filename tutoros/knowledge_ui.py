"""知识库页面：浏览课程模块、起草/编辑/确认讲解卡。"""
import streamlit as st

from tutoros.autoprep import AutoPrepError
from tutoros.jobs import enqueue
from tutoros.knowledge import (SOURCE_LABELS, STATUS_ICONS, STATUS_LABELS, card_history, card_statuses, confirm_card,
                               draft_card, get_card, get_module, list_modules, load_tree, save_card, validate_card)
from tutoros.llm import LLMError
from tutoros.module_export import export_module_docs, join_items
from tutoros.plan_view import render_review
from tutoros.prep_ui import get_client
from tutoros.questions import TRUST_LABELS, notes_for_module
from tutoros.sessions import list_sessions
from tutoros.sessions_ui import session_label
from tutoros.students import list_students
from tutoros.teaching import RecordConflictError

ERRORS = (ValueError, LLMError, AutoPrepError, RecordConflictError)


def select_module(module_id):
    st.session_state["kb_module"] = module_id
    st.session_state.pop("kb_editing", None)


def render_card(body: dict) -> None:
    if body.get("overview"):
        st.write(body["overview"])
    for index, section in enumerate(body["sections"]):
        with st.container(border=True, key=f"tutor_card_knowledge_{index}"):
            st.markdown(f"**{section['title']}**　`{section['point_id']}`")
            st.markdown("\n".join("- " + r for r in section["rules"]))
            if section.get("mnemonic"):
                st.markdown(f"💡 **记忆**：{section['mnemonic']}")
            if section.get("table"):
                table = section["table"]
                st.table({h: [row[i] for row in table["rows"]] for i, h in enumerate(table["headers"])})
            for e in section["examples"]:
                st.markdown(f"- {e['en']}　{e['cn']}" + (f"  \n　　*{e['note']}*" if e.get("note") else ""))
            for c in section.get("contrasts", []):
                st.markdown(f"- ❌ ~~{c['wrong']}~~　✅ {c['right']}　— {c['why']}")
            if section.get("pitfalls"):
                st.markdown("**易错**：" + join_items(section["pitfalls"]))
            if section.get("diffs"):
                st.markdown("**与原讲义的差异**\n" + "\n".join("- " + d for d in section["diffs"]))
            if section.get("uncertain"):
                st.warning("待老师核实：" + "；".join(section["uncertain"]))


# 编辑表单：每个列表一行一条，复杂项用 | 分隔，零基础也能直接改。
def _lines(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def _split(line, n, label):
    parts = [p.strip() for p in line.split("|")]
    if len(parts) < n - 1 or len(parts) > n:
        raise ValueError(f"{label}这一行格式不对：{line}（用 | 分隔）")
    return parts + [""] * (n - len(parts))


def form_to_body(module, values) -> dict:
    sections = []
    for point in module["points"]:
        pid = point["id"]
        get = lambda field: values.get(f"{pid}_{field}", "")
        if not any(get(f).strip() for f in ("rules", "examples")):
            continue  # 规则和例句都空表示这一细分点暂不写
        table_lines = _lines(get("table"))
        table = None
        if table_lines:
            headers = _split(table_lines[0], len(table_lines[0].split("|")), "表头")
            table = {"headers": headers, "rows": [_split(l, len(headers), "表格") for l in table_lines[1:]]}
        sections.append({
            "point_id": pid, "title": get("title") or point["name"], "rules": _lines(get("rules")),
            "mnemonic": get("mnemonic").strip(), "table": table,
            "examples": [dict(zip(("en", "cn", "note"), _split(l, 3, "例句"))) for l in _lines(get("examples"))],
            "contrasts": [dict(zip(("wrong", "right", "why"), _split(l, 3, "对比"))) for l in _lines(get("contrasts"))],
            "pitfalls": _lines(get("pitfalls")), "uncertain": _lines(get("uncertain")), "diffs": _lines(get("diffs"))})
    return validate_card({"overview": values.get("overview", ""), "sections": sections}, module)


def render_editor(db_path, module, card) -> None:
    body = card["body"] if card else {"overview": "", "sections": []}
    by_point = {s["point_id"]: s for s in body["sections"]}
    st.caption("每行写一条。例句写成“英文 | 中文 | 说明”，对比写成“错句 | 正确 | 原因”，表格第一行是表头、每格用 | 分开。"
               "规则和例句都留空的细分点不保存。离开本页前请先保存。")
    with st.form("kb_edit_form"):
        values = {"overview": st.text_area("全景概述", body.get("overview", ""), height=80)}
        for point in module["points"]:
            pid, s = point["id"], by_point.get(point["id"], {})
            with st.expander(f"{pid} {point['name']}", expanded=pid in by_point):
                values[f"{pid}_title"] = st.text_input("标题", s.get("title", point["name"]), key=f"kb_{pid}_title")
                values[f"{pid}_rules"] = st.text_area("核心规则", "\n".join(s.get("rules", [])), key=f"kb_{pid}_rules")
                values[f"{pid}_mnemonic"] = st.text_input("口诀 / 记忆点", s.get("mnemonic", ""), key=f"kb_{pid}_mnemonic")
                table = s.get("table")
                values[f"{pid}_table"] = st.text_area("表格（可空）", "\n".join(" | ".join(r) for r in [table["headers"], *table["rows"]]) if table else "",
                                                     key=f"kb_{pid}_table")
                values[f"{pid}_examples"] = st.text_area("例句", "\n".join(f"{e['en']} | {e['cn']} | {e.get('note', '')}" for e in s.get("examples", [])),
                                                        key=f"kb_{pid}_examples")
                values[f"{pid}_contrasts"] = st.text_area("错误示范对比", "\n".join(f"{c['wrong']} | {c['right']} | {c['why']}" for c in s.get("contrasts", [])),
                                                         key=f"kb_{pid}_contrasts")
                values[f"{pid}_pitfalls"] = st.text_area("易错点", "\n".join(s.get("pitfalls", [])), key=f"kb_{pid}_pitfalls")
                values[f"{pid}_diffs"] = st.text_area("与你讲义的出入（采纳或否决后删掉）", "\n".join(s.get("diffs", [])), key=f"kb_{pid}_diffs")
                values[f"{pid}_uncertain"] = st.text_area("待核实（核实后删掉）", "\n".join(s.get("uncertain", [])), key=f"kb_{pid}_uncertain")
        confirm = st.checkbox("我已核对，保存并确认为定稿", key="kb_edit_confirm")
        submitted = st.form_submit_button("保存讲解卡", type="primary")
    if st.button("取消编辑", key="kb_edit_cancel"):
        st.session_state.pop("kb_editing", None)
        st.rerun()
    if submitted:
        try:
            new_body = form_to_body(module, values)
            source = "teacher" if not card or card["source"] == "teacher" else "ai_edited"
            save_card(db_path, module["id"], new_body, status="confirmed" if confirm else "draft", source=source,
                      review=card["review"] if card else None, expected_revision=card["revision"] if card else None)
        except ERRORS as exc:
            st.error(str(exc))
        else:
            st.session_state.pop("kb_editing", None)
            st.session_state["notice"] = "讲解卡已保存" + ("并确认。" if confirm else "（草稿）。")
            st.rerun()


def run_draft(db_path, module, card) -> None:
    try:
        client = get_client(db_path)
    except LLMError as exc:
        st.error(str(exc))
        return
    if client is None:
        st.error("还没有配置 DeepSeek 密钥，请到“设置”页配置。")
        return
    with st.status("AI 起草中…", expanded=True) as status:
        try:
            body, review = draft_card(client, module["id"], on_progress=status.write, notes=notes_for_module(db_path, module["id"]))
            save_card(db_path, module["id"], body, status="draft", source="ai_draft", review=review,
                      expected_revision=card["revision"] if card else None)
        except ERRORS as exc:
            status.update(label="起草未完成", state="error")
            st.error(str(exc))
            return
        status.update(label="起草完成", state="complete")
    st.session_state["notice"] = "讲解卡草稿已生成，请核对后确认。"
    st.rerun()


def render_export(db_path, module, card) -> None:
    """单模块训练卷：知识点讲解 + 练习。学生卷不含答案，教师版另附答案解析。"""
    with st.expander("导出训练卷"):
        per_point = st.slider("每个细分点抽几道题", 1, 12, 6, key="kb_export_n")
        sessions = {row["id"]: row for row in list_sessions(db_path)}
        session_id = None
        if sessions:
            names = {student["id"]: student["name"] for student in list_students(db_path)}
            session_id = st.selectbox("关联课次（可选）", [None, *sessions],
                                      format_func=lambda key: session_label(sessions[key], names) if key is not None else "独立练习",
                                      key="kb_export_session")
        draft = card["status"] != "confirmed"
        allow = st.checkbox("讲解卡还是草稿，仍然导出（仅自己检查用，文件里会标注）", key="kb_export_draft") if draft else False
        if st.button("生成 Word", key="kb_export_go"):
            try:
                files, report = export_module_docs(db_path, module["id"], per_point=per_point,
                                                    include_unconfirmed_card=allow, session_id=session_id)
            except (ValueError, OSError) as exc:
                st.session_state.pop("kb_export", None)
                st.error(str(exc))
            else:
                st.session_state["kb_export"] = {"module": module["id"], "session": session_id, "files": files, "report": report}
        result = st.session_state.get("kb_export")
        if result and result["module"] == module["id"] and result.get("session") == session_id and "paper_id" in result["report"]:
            report = result["report"]
            st.success(f"卷号 P{report['paper_id']} · {report['questions']} 道题 · "
                       + "、".join(f"{TRUST_LABELS[t]} {n}" for t, n in report["by_trust"].items()))
            names = {p["id"]: p["name"] for p in module["points"]}
            for pid, have in report["shortage"].items():
                st.warning(f"{pid} {names[pid]} 只有 {have} 道可用题（要 {per_point} 道）。可以到“题库”页导入资料或用 AI 出题补充。")
            labels = (("student", "下载学生卷（讲解 + 练习，无答案）"), ("teacher", "下载教师版（答案 + 解析）"), ("combined", "下载合订版"))
            for audience, label in labels:
                st.download_button(label, result["files"][audience], f"TutorOS-{module['id']}-{module['name']}-{audience}.docx",
                                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document", key=f"kb_dl_{audience}")
            st.caption("只用“印刷答案 / 老师确认 / AI盲解一致”的单句题；语篇题（完形、阅读）暂不进训练卷。")


def render_module(db_path, module_id: str) -> None:
    module = get_module(module_id)
    card = get_card(db_path, module_id)
    status = card["status"] if card else None
    st.subheader(f"{STATUS_ICONS[status]} {module['name']}")
    from tutoros.free_prep_ui import render_free
    with st.expander("模块自由课"):
        render_free(db_path, "module_" + module_id, anchor={"模块": module_id, "名称": module["name"]})
    st.caption(f"{module['id']} · 建议 {module['lessons']} 节课 · {module['grade']} · 讲解卡：{STATUS_LABELS[status]}"
               + (f"（{SOURCE_LABELS[card['source']]}，第 {card['revision']} 版）" if card else ""))
    if module.get("note"):
        st.caption(module["note"])
    with st.expander(f"细分点（{len(module['points'])} 个）"):
        st.markdown("\n".join(f"- `{p['id']}` {p['name']}" for p in module["points"]))
    if module.get("teacher_reference"):
        with st.expander("老师讲义要点（起草参考，已改正笔误）"):
            st.write(module["teacher_reference"])
    if st.session_state.get("kb_editing") == module_id:
        render_editor(db_path, module, card)
        return
    if card is None:
        st.caption("还没有讲解卡。可以让 AI 按你的讲法起草，再修改确认；也可以自己写。")
        left, right = st.columns(2)
        if left.button("✨ AI 起草讲解卡", key="kb_draft", type="primary"):
            run_draft(db_path, module, None)
        if right.button("自己写", key="kb_manual"):
            st.session_state["kb_editing"] = module_id
            st.rerun()
        return
    if card["review"]:
        with st.expander("AI 审核结果", expanded=card["status"] == "draft"):
            render_review(card["review"])
    render_card(card["body"])
    cols = st.columns(3)
    if card["status"] == "draft" and cols[0].button("✅ 确认为定稿", key="kb_confirm", type="primary"):
        try:
            confirm_card(db_path, module_id, card["revision"])
        except ERRORS as exc:
            st.error(str(exc))
        else:
            st.session_state["notice"] = "讲解卡已确认。"
            st.rerun()
    if cols[1].button("编辑", key="kb_edit"):
        st.session_state["kb_editing"] = module_id
        st.rerun()
    redo = cols[2].checkbox("重新起草（旧版本保留在历史里）", key="kb_redo_ack")
    if redo and cols[2].button("✨ AI 重新起草", key="kb_redraft"):
        run_draft(db_path, module, card)
    render_export(db_path, module, card)
    history = card_history(db_path, module_id)
    if len(history) > 1:
        with st.expander(f"历史版本（{len(history)}）"):
            for h in history:
                st.caption(f"第 {h['revision']} 版 · {STATUS_LABELS[h['status']]} · {SOURCE_LABELS[h['source']]} · {h['saved_at'][:16].replace('T', ' ')}")


def render_knowledge(db_path) -> None:
    from tutoros.teaching_methods_ui import render_methods
    from tutoros.jobs_ui import render_library_progress

    section = st.radio("知识库内容", ("学科讲解卡", "教学方法"), horizontal=True, key="kb_section",
                       disabled=bool(st.session_state.get("kb_editing")))
    if section == "教学方法":
        render_methods(db_path)
        return
    tree = load_tree()
    st.caption("课程模块用于备课和学情；讲解卡由 AI 按你的讲法起草，你确认后才算定稿。" + tree["notice"])
    statuses = card_statuses(db_path)
    confirmed = sum(1 for s in statuses.values() if s == "confirmed")
    st.caption(f"讲解卡：已确认 {confirmed} / 共 {len(tree['modules'])} 个模块　✅ 已确认　🟡 草稿　⚪ 未起草")
    modules = list_modules()
    missing = [m["id"] for m in modules if m["id"] not in statuses]
    if missing and st.button(f"起草全部未起草的讲解卡（{len(missing)} 张）", key="kb_draft_all",
                             disabled=bool(st.session_state.get("kb_editing"))):
        try:
            if get_client(db_path) is None:
                st.error("还没有配置 DeepSeek 密钥，请先到“设置”页配置。")
            else:
                for module_id in missing:
                    enqueue(db_path, "draft_card", {"module_id": module_id}, dedupe_key=f"draft:{module_id}")
                st.success(f"已安排 {len(missing)} 张讲解卡，可在本页查看起草进度。")
        except LLMError as exc:
            st.error(str(exc))
    render_library_progress(db_path, "draft_card")
    if st.session_state.get("kb_module") not in {m["id"] for m in modules}:
        st.session_state["kb_module"] = modules[0]["id"]
    left, right = st.columns([1.2, 2.8], gap="large")
    with left:
        for group, label in tree["groups"].items():
            st.markdown(f"**{label}**")
            for m in (m for m in modules if m["group"] == group):
                st.button(f"{STATUS_ICONS[statuses.get(m['id'])]} {m['order']}. {m['name']}", key="kb_open_" + m["id"],
                          width="stretch", on_click=select_module, args=(m["id"],),
                          disabled=bool(st.session_state.get("kb_editing")),
                          type="primary" if m["id"] == st.session_state["kb_module"] else "secondary")
    with right:
        render_module(db_path, st.session_state["kb_module"])
