"""侧栏后台任务状态。"""
import sqlite3
from pathlib import Path
import json

import streamlit as st

from tutoros.jobs import worker_alive
from tutoros.database import connection

STATUS = {"queued": "排队中", "running": "运行中", "done": "已完成", "failed": "失败", "cancelled": "已取消"}


@st.fragment(run_every=5)
def render_library_progress(db_path, kind):
    from tutoros.knowledge import get_module, point_names
    with connection(db_path) as conn:
        rows = conn.execute("""SELECT status,params,error FROM jobs WHERE kind=?
            ORDER BY (status IN ('queued','running')) DESC, id DESC LIMIT 8""", (kind,)).fetchall()
    if not rows:
        return
    title = {"import_pdf":"资料导入进度","fill_point":"补题进度","draft_card":"讲解卡起草进度"}[kind]
    with st.expander(title):
        for row in rows:
            params = json.loads(row["params"])
            if kind == "import_pdf":
                name = Path(params.get("path", "")).name
            elif kind == "fill_point":
                point = params.get("point_id")
                name = point_names().get(point, point)
            else:
                name = get_module(params["module_id"])["name"]
            st.text(f"{name} · {STATUS[row['status']]}")
            if row["error"]:
                st.caption(row["error"])


@st.fragment(run_every=2)
def render_jobs(db_path, *, editing=False, subject_id=None):
    from tutoros.workbench_ui import navigate

    try:
        with connection(db_path) as conn:
            active = conn.execute("""SELECT COUNT(*) FROM jobs j
                LEFT JOIN sessions s ON s.id=json_extract(j.params,'$.session_id')
                WHERE j.kind='free_prep' AND j.status IN ('queued','running')
                AND coalesce(j.subject_id,'english')=coalesce(?,'english')
                AND json_extract(j.params,'$.archived_at') IS NULL AND coalesce(s.archived,0)=0""",
                                  (subject_id,)).fetchone()[0]
        if active:
            if st.button(f"备课进行中 · {active}", key="sidebar_active_prep", disabled=editing):
                navigate("智能备课")
                st.rerun()
            if not worker_alive(db_path):
                st.warning("备课后台未运行。")
    except (OSError, sqlite3.Error):
        st.warning("暂时读不到备课进度。")
