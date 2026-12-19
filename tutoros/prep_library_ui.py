"""工作台和备课页共享的材料列表。Word 在点击时按当前稿件重新取数。"""
from datetime import date
from functools import partial
import json
import sqlite3

import streamlit as st

from tutoros.database import connection
from tutoros.docx_export import export_docx
from tutoros.free_documents import DOWNLOAD_EDITIONS, standalone_files
from tutoros.free_prep import free_prep_version, require_free_export_ready, set_free_prep_archived
from tutoros.free_prep_ui import checked_material, open_free_result
from tutoros.prep import get_lesson_plan, set_plan_archived
from tutoros.prep_trash import clear_selected_preps
from tutoros.session_prep import get_prep, prepare_word
from tutoros.sessions import get_session


from tutoros.saved_material import saved_prep_download


def job_downloads(db_path, item, key, names):
    if item["state"] != "待授课":
        return
    ids = json.loads(item["people_ids"] or "[]")
    for person in ids or [None]:
        suffix = f" · {names.get(person, person)}" if len(ids) > 1 else ""
        for audience, label in DOWNLOAD_EDITIONS:
            st.download_button(f"下载{label} (#{item['id']}){suffix}",
                               partial(saved_prep_download, db_path, "job", item["id"], audience,
                                       revision=item["prep_revision"], person=person),
                               f"{item['title'] or '备课'}-稿{item['id']}-{label}.docx", on_click="ignore",
                               key=f"{key}_{person}_{audience}", type="primary" if audience == "student" else "secondary")


def job_row(db_path, item, prefix, names, student_id=None, *, history=False):
    title = item["title"] or item["brief"] or "备课"
    key = f"{prefix}_{item['id']}"
    st.text(title)
    labels = {"待审查": "待确认", "待修订": "缺口待补", "待授课": "可下载", "备课失败": "生成失败"}
    state = "排队中" if item["status"] == "queued" and item["state"] != "已作废" else labels.get(item["state"], item["state"])
    st.caption(" · ".join(filter(None, (item["students"] or "通用材料", item["material_date"], state, item["version"]))))
    with st.container(horizontal=True, key=f"prep_actions_{key}"):
        if item["state"] == "已作废":
            if st.button("恢复", key=key+"_restore"):
                set_free_prep_archived(db_path, item["id"], False)
                st.rerun()
            return
        if not history:
            job_downloads(db_path, item, key, names)
        label = {"待审查":"审阅", "待修订":"查看缺口", "生成中":"查看进度", "备课失败":"查看并重试", "已取消":"查看并重试"}.get(item["state"], "打开备课")
        st.button(label, key=key, on_click=open_free_result, args=(item["id"], student_id or item["student_id"]),
                  kwargs={"stay_on_page": True})
        if not item["adopted"] and item["status"] != "running":
            with st.popover("管理", key=key + "_manage", type="tertiary"):
                if st.button("作废备课", key=key + "_archive", type="tertiary"):
                    try:
                        set_free_prep_archived(db_path, item["id"], True)
                    except ValueError as exc:
                        st.error(str(exc))
                    else:
                        if st.session_state.get("independent_prep_job") == item["id"]:
                            st.session_state.pop("independent_prep_job", None)
                        st.session_state["notice"] = "备课已作废，可在「已作废」中恢复。"
                        st.rerun()
    if versions := item.get("versions"):
        with st.expander(f"版本历史 · {len(versions)} 份"):
            for version in versions:
                job_row(db_path, version, prefix + "_history", names, student_id, history=True)


def plan_downloads(db_path, plan, *, home):
    pid = plan["id"]
    for audience, label in (("student","学生卷"), ("teacher","教师版"), ("combined","合订版")):
        if home and audience == "combined":
            continue
        st.download_button(f"下载{label} (备课包 #{pid})", partial(saved_prep_download, db_path, "plan", pid, audience,
                           revision=plan["revision"]), f"{plan['subject']}-{plan['target_date']}-备课包{pid}-{label}.docx",
                           key=f"plan_file_{pid}_{audience}", on_click="ignore")


def plan_row(db_path, plan, *, home, student_id=None):
    from tutoros.prep_ui import STATUS, open_prep
    from tutoros.workbench_ui import open_plan
    pid, status = plan["id"], plan["status"]
    raw = plan["syllabus_unit"]
    title = json.loads(raw).get("unit", {}).get("title") if raw.startswith("{") else raw
    st.text(title or f"{plan['subject']}备课")
    names = "、".join(plan["alias_map"].values())
    state = "已作废" if plan["archived"] else STATUS[status]
    overdue = " · 已过目标日期" if status == "ready" and plan["target_date"] < date.today().isoformat() else ""
    st.caption(f"{names} · {plan['target_date']} · {state}{overdue}")
    if plan["archived"]:
        if st.button("恢复", key=f"prep_archive_{pid}"):
            set_plan_archived(db_path, pid, False, plan["revision"])
            st.rerun()
        return
    with st.container(horizontal=True, key=f"prep_actions_plan_{pid}"):
        if not plan["archived"] and status != "draft":
            plan_downloads(db_path, plan, home=home)
        if home:
            st.button("继续编辑" if status == "draft" else "查看详情", key=f"home_{status}_{pid}",
                      on_click=open_plan, args=(db_path,pid))
        else:
            if not plan["archived"]:
                st.button("编辑备课包", key=f"prep_edit_{pid}", on_click=open_prep, args=(student_id,plan))
            if st.button("查看详情", key=f"plan_details_{pid}"):
                st.session_state["prep_detail_origin"] = st.session_state.get("page")
                st.session_state["prep_detail_student"] = student_id
                st.session_state["prep_view_id"] = pid
                st.session_state["page_requested"] = "智能备课"
                st.rerun()
        with st.popover("管理", key=f"plan_manage_{pid}", type="tertiary"):
            if st.button("作废备课包", key=f"prep_archive_{pid}", type="tertiary"):
                try:
                    set_plan_archived(db_path,pid,not plan["archived"],plan["revision"])
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()


@st.fragment(run_every=3)
def refresh_on_completion(db_path, ids):
    marks = ",".join("?" for _ in ids)
    with connection(db_path) as conn:
        active = conn.execute(f"SELECT COUNT(*) FROM jobs WHERE id IN ({marks}) AND status IN ('queued','running')",
                              ids).fetchone()[0]
    if active != len(ids):
        st.rerun()


def render_library(db_path, jobs, plans, names, *, prefix, home=False, student_id=None, archived=False):
    pending = [item["id"] for item in jobs if item["state"] == "生成中"]
    if pending:
        refresh_on_completion(db_path, pending)
    rows = [(r["material_date"] or "", r["id"], "job", r) for r in jobs]
    rows.extend((r["target_date"], r["id"], "plan", r) for r in plans)
    if archived and (notice := st.session_state.pop(prefix + "_deleted", None)):
        st.success(notice)
    if not rows:
        return
    st.subheader("最近备课")
    rows.sort(key=lambda r: r[:2], reverse=True)
    count_key = prefix + "_count"
    count = st.session_state.get(count_key, 12)
    visible = rows[:count]
    if archived:
        _render_delete_selected(db_path, visible, prefix)
    for _, _, source, row in visible:
        with st.container(border=True, key=f"prep_card_{prefix}_{source}_{row['id']}"):
            if archived:
                title = (row["title"] or row["brief"] or "备课") if source == "job" else "备课包"
                st.checkbox(f"选择{title} #{row['id']}", key=f"{prefix}_select_{source}:{row['id']}")
            if source == "job":
                job_row(db_path, row, prefix, names, student_id)
            else:
                plan_row(db_path, row if "alias_map" in row else get_lesson_plan(db_path, row["id"]),
                         home=home, student_id=student_id)
    if len(rows) > count:
        st.button("查看更多备课", key=prefix+"_more", on_click=st.session_state.update, args=({count_key:count+12},))


def _render_delete_selected(db_path, rows, prefix):
    checked = {(source, row["id"]): f"{prefix}_select_{source}:{row['id']}" for _, _, source, row in rows}
    selected = [item for item, key in checked.items() if st.session_state.get(key)]
    with st.popover("删除所选", key=prefix + "_delete", disabled=not selected, type="tertiary"):
        st.write(f"将清理选中的 {len(selected)} 份已作废备课，操作不可恢复。")
        if st.button("确认删除", key=prefix + "_confirm_delete"):
            try:
                removed, hidden = clear_selected_preps(db_path, selected)
            except (ValueError, sqlite3.Error) as exc:
                st.error(str(exc))
            else:
                notice = f"已移除 {removed + hidden} 份备课。"
                if hidden:
                    notice += f"其中 {hidden} 份仍有引用，已保留追溯。"
                st.session_state[prefix + "_deleted"] = notice
                for item in selected:
                    st.session_state.pop(checked[item], None)
                st.rerun()
