"""教师查看、审阅和引用教学方法。"""
import json

import streamlit as st

from tutoros.teaching_methods import (
    ARCHIVE, ROLES, STATUSES, STRATEGIES, TASKS, history, import_archive, list_methods, relevant, save_method,
)


def _show(body):
    st.text(body["principle"])
    for index, step in enumerate(body["steps"], 1):
        st.text(f"{index}. {step}")
    if body["example"]:
        st.text("例子 · " + body["example"])
    if body["cautions"]:
        st.text("适用局限\n" + "\n".join(body["cautions"]))


def render_related_methods(db_path, task):
    cards = relevant(db_path, task)
    if cards:
        with st.expander("教学方法参考"):
            for card in cards:
                st.markdown(f"**{card['title']}** · {card['id']} v{card['revision']}")
                _show(card["body"])


def render_methods(db_path):
    cards = list_methods(db_path)
    st.caption(f"{sum(c['status'] == 'draft' for c in cards)} 张待审。老师确认后，适用方法才会默认用于审题。")
    if ARCHIVE.is_dir() and st.button("导入本机归档（待审）", key="method_import"):
        try:
            count = import_archive(db_path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            st.error(f"未能导入方法归档。请检查索引和文件完整性。{exc}")
        else:
            st.session_state["notice"] = f"新增 {count} 张待审方法卡。"
            st.rerun()
    task_labels = {None: "全部", "review": "题目审查", "prep": "备课", "reflection": "复盘"}
    role = st.selectbox("分类", [None, *ROLES], format_func=lambda key: ROLES.get(key, "全部"))
    task = st.selectbox("适用任务", list(task_labels), format_func=task_labels.get)
    query = st.text_input("搜索标题、编号或正文")
    cards = list_methods(db_path, query=query, role=role)
    if task:
        ids = set(TASKS[task])
        if task == "review":
            ids.update(mid for group in STRATEGIES.values() for mid in group)
        cards = [card for card in cards if card["external_id"] in ids]
    if not cards:
        st.caption("暂无匹配的方法卡。")
        return
    by_id = {card["id"]: card for card in cards}
    mid = st.selectbox("方法卡", list(by_id), format_func=lambda key: f"{by_id[key]['title']} · {STATUSES[by_id[key]['status']]}",
                       key="method_select")
    card = by_id[mid]
    rev = card["revision"]
    body = card["body"]
    st.caption(f"{mid} · v{rev} · {STATUSES[card['status']]}")
    _show(body)
    with st.expander("来源和修订历史"):
        original = json.loads(card["raw_json"])
        st.text(f"{card['source_path']} · 归档指纹 {card['source_package_hash']}")
        st.text(original.get("evidence_level", "") + "\n" + original.get("provenance", ""))
        for url in original.get("sources", []):
            st.text(url)
        revisions = history(db_path, mid)
        for item in revisions:
            with st.expander(f"v{item['revision']} · {STATUSES[item['status']]} · {item['created_at'][:10]}"):
                st.text(item["reason"])
                _show(item["body"])
    with st.form(f"method_decision_{mid}_{rev}"):
        status = st.selectbox("方法状态", list(STATUSES), index=list(STATUSES).index(card["status"]),
                              format_func=STATUSES.get, key=f"method_status_{mid}_{rev}")
        reason = st.text_input("处理理由", key=f"method_reason_{mid}_{rev}")
        if st.form_submit_button("保存审核决定"):
            _save(db_path, mid, rev, status=status, reason=reason)
    with st.expander("编辑方法卡"):
        with st.form(f"method_edit_{mid}_{rev}"):
            updated = {"title": st.text_input("标题", body["title"]),
                       "principle": st.text_area("适用原则", body["principle"]),
                       "steps": st.text_area("步骤（每行一条）", "\n".join(body["steps"])).splitlines(),
                       "example": st.text_area("例子", body["example"]),
                       "cautions": st.text_area("适用局限（每行一条）", "\n".join(body["cautions"])).splitlines()}
            reason = st.text_input("修改理由")
            if st.form_submit_button("保存为待审"):
                _save(db_path, mid, rev, body=updated, reason=reason)


def _save(db_path, mid, rev, **fields):
    try:
        save_method(db_path, mid, rev, **fields)
    except ValueError as exc:
        st.error(str(exc))
    else:
        st.session_state["notice"] = "方法卡已保存。"
        st.rerun()
