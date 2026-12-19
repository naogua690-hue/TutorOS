"""Math workspace: start an exam, review drafts, export and replace a numbered slot."""
from hashlib import sha256
import json

import streamlit as st

from tutoros.database import connection
from tutoros.free_documents import standalone_files
from tutoros.free_prep import free_prep_version
from tutoros.free_slot_swap import queue_swap
from tutoros.jobs import ExamBudget, enqueue, worker_alive
from tutoros.jobs_ui import STATUS
from tutoros.math_documents import EDITIONS
from tutoros.math_exam import SOURCES
from tutoros.math_pack import STANDARD
from tutoros.math_sources import can_lock
from tutoros.subject_packs import active_pack
from tutoros.students import timestamp
from tutoros.subjects import MATH


def _confirm(db_path, job, raw):
    with connection(db_path) as conn:
        changed = conn.execute("""UPDATE jobs SET result=json_set(result,'$.confirmed_at',?)
                                  WHERE id=? AND subject_id=? AND status='done' AND result=?
                                  AND json_extract(params,'$.archived_at') IS NULL""",
                               (timestamp(), job, MATH, raw)).rowcount
    if not changed:
        raise ValueError("数学稿件已变化，请重新打开。")


def _download(db_path, job, audience):
    with connection(db_path) as conn:
        row = free_prep_version(conn, job, subject_id=MATH)
    if not row or row["status"] != "done":
        raise ValueError("这份数学稿已变更，请重新打开。")
    material = json.loads(row["result"])["material"]
    if material.get("release_errors"):
        raise ValueError("数学稿有阻断问题，请先修正。")
    return standalone_files(db_path, material, audiences=(audience,))[audience]


def _download_packet(db_path, job, raw, material):
    key = (str(db_path), job, sha256(raw.encode()).hexdigest())
    cached = st.session_state.get("math_download_packet")
    if cached is None or cached[0] != key:
        files = {}
        for audience in EDITIONS:
            try:
                files[audience] = standalone_files(db_path, material, audiences=(audience,))[audience]
            except (ValueError, OSError) as exc:
                files[audience] = str(exc)
        cached = (key, files)
        st.session_state["math_download_packet"] = cached
    return cached[1]


def _versions(db_path, student_id=None):
    with connection(db_path) as conn:
        return conn.execute("""SELECT j.id,j.status,j.error,j.progress,
                                  json_extract(nullif(j.result,''),'$.summary') AS summary
                             FROM jobs j WHERE j.subject_id=? AND j.kind='free_prep'
                               AND json_extract(j.params,'$.archived_at') IS NULL
                               AND (? IS NULL OR EXISTS(
                                   SELECT 1 FROM json_each(j.params,'$.students') WHERE value=?))
                             ORDER BY j.id DESC LIMIT 15""", (MATH, student_id, student_id)).fetchall()


def render_math_prep(db_path, students, *, student_id=None):
    pack = active_pack(db_path, MATH)
    if not pack or STANDARD not in pack.section("assessments", {}):
        return
    st.subheader("数学出卷")
    names = {row["id"]: row["name"] for row in students}
    mode = st.segmented_control("卷型", ("full", "short"), default="full",
                                format_func={"full": "120 分整卷", "short": "专项练习"}.__getitem__,
                                key=f"math_format_{student_id or 0}", required=True)
    with st.form(f"math_paper_form_{student_id or 0}"):
        if student_id is not None:
            selected = student_id
        else:
            selected = st.selectbox("关联学生（可选）", (None, *names),
                                    format_func=lambda sid: names.get(sid, "通用试卷"))
        default = f"{STANDARD}整卷，九年级模拟练习。" if mode == "full" else ""
        brief = st.text_area("组卷要求", value=default, key=f"math_brief_{mode}_{student_id or 0}",
                             placeholder="例如八年级一次函数与特殊三角形", max_chars=1000)
        st.markdown("**题目来源**")
        sources = [source for column, (source, label) in zip(st.columns(3), SOURCES.items())
                   if column.toggle(label, value=True, key=f"math_source_{student_id or 0}_{source}")]
        submitted = st.form_submit_button("生成数学 120 分整卷" if mode == "full" else "生成数学专项卷", type="primary")
    if submitted:
        try:
            if not worker_alive(db_path):
                raise ValueError("后台任务未启动，请打开 TutorOS 后台后重试。")
            scope = sha256(f"{selected}:{mode}:{sources}:{brief}".encode()).hexdigest()
            job = enqueue(db_path, "free_prep", {"subject_id": MATH, "brief": brief, "students": [selected] if selected else [],
                                                 "math_format": mode, "math_sources": sources},
                          dedupe_key="math-paper:" + scope)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state[f"math_open_job_{student_id or 0}"] = job
    _render_versions(db_path, student_id)


@st.fragment(run_every=2)
def _render_versions(db_path, student_id):
    selection = f"math_open_job_{student_id or 0}"
    swap_key = f"math_swap_job_{student_id or 0}"
    if swap_id := st.session_state.get(swap_key):
        with connection(db_path) as conn:
            item = conn.execute("""SELECT status,result,error,kind FROM jobs WHERE id=? AND subject_id=?
                                   AND kind IN ('free_slot_swap','math_fill_missing')""",
                                (swap_id, MATH)).fetchone()
        if item and item["status"] in ("queued", "running"):
            st.info("正在补齐缺题，原卷可回看。" if item["kind"] == "math_fill_missing" else "正在独立换题，原卷可继续回看。")
        else:
            st.session_state.pop(swap_key, None)
            if item and item["status"] == "done":
                st.session_state[selection] = json.loads(item["result"])["child_id"]
                st.success(f"已生成修订稿 #{st.session_state[selection]}")
            elif item:
                st.warning(item["error"] or "换题未完成，原稿已保留。")
    rows = _versions(db_path, student_id)
    if not rows:
        return
    st.subheader("数学备课历史")
    for row in rows:
        with st.container(horizontal=True):
            st.button(f"打开稿件 (#{row['id']})", key=f"{selection}_{row['id']}",
                      on_click=st.session_state.update, args=({selection: row["id"]},))
            st.text(f"{STATUS[row['status']]} · {row['summary'] or row['progress'] or '数学卷'}")
    job = st.session_state.get(selection)
    if not job or (student_id is not None and job not in {row["id"] for row in rows}):
        return
    with connection(db_path) as conn:
        row = free_prep_version(conn, job, subject_id=MATH)
    if not row:
        return
    if row["status"] != "done":
        st.info(row["progress"] or STATUS[row["status"]])
        if row["error"]:
            st.error(row["error"])
        return
    result = json.loads(row["result"])
    material = result["material"]
    st.subheader(f"{material['title']} · 稿件 #{job}")
    st.caption(f"{len(material['math_items'])} 题 · {material['total_score']} 分 · 根卷剩 {ExamBudget(db_path, job).remaining()} 次")
    problems = material.get("release_errors", [])
    for problem in problems:
        st.error(problem)
    if (problems and not row["replacement_id"] and material.get("math_slots")
            and "original" in material.get("sources", []) and ExamBudget(db_path, job).remaining()):
        if st.button("补齐缺失题目", key=f"math_repair_{job}", disabled=bool(st.session_state.get(swap_key)), type="primary"):
            from tutoros.math_swap import queue_math_repair
            try:
                if not worker_alive(db_path):
                    raise ValueError("后台任务未启动，原稿已保留。")
                st.session_state[swap_key] = queue_math_repair(db_path, job, row["result"])
                st.info("补题已排队。")
            except ValueError as exc:
                st.error(str(exc))
    if row["parent_id"]:
        st.caption(f"来自稿件 #{row['parent_id']}")
    if row["replacement_id"]:
        child = row["replacement_id"]
        st.button(f"打开修订稿 (#{child})", key=f"{selection}_revision_{job}",
                  on_click=st.session_state.update, args=({selection: child},))
    if not result.get("confirmed_at") and not problems:
        if st.button("确认这份数学稿", key=f"math_confirm_{job}"):
            try:
                _confirm(db_path, job, row["result"])
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.success("数学稿已确认。")
    else:
        st.caption("已确认")
    if not problems:
        files = _download_packet(db_path, job, row["result"], material)
        for column, (audience, label) in zip(st.columns(3), zip(EDITIONS, ("学生卷", "教师版", "教师速讲版"))):
            if isinstance(files[audience], str):
                column.error(f"{label}生成失败。{files[audience]}")
            else:
                column.download_button(f"下载{label} (#{job})", files[audience],
                                       f"数学卷-稿{job}-{label}.docx", key=f"{selection}_{job}_{audience}",
                                       on_click="ignore", mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    items = {row["no"]: row for row in material["math_items"]}
    if not items:
        return
    with st.container():
        number = st.selectbox("选择题号", list(items), key=f"{selection}_{job}_number")
        question = items[number]
        st.badge(SOURCES.get(question["payload"].get("source_tier"), question["payload"].get("origin", "历史题目")),
                 color="blue")
        st.text(question["stem"])
        for block in question["payload"].get("content", []):
            if block["type"] == "text":
                st.text(block["text"])
            elif block["type"] == "math":
                st.latex(block["source"])
            else:
                from tutoros.math_documents import _figure
                st.image(_figure(db_path, question["payload"], block, subject_id=MATH), caption=block["alt"], width=200)
        for letter, value in zip("ABCD", question["options"]):
            st.text(f"{letter}. {value}")
        for i, part in enumerate(question["payload"].get("subparts", []), 1):
            st.text(f"（{i}）{part['text']}（{part['points']} 分）")
        if check := question.get("payload", {}).get("local_check"):
            st.caption(check["message"])
        for finding in question.get("blind", {}).get("findings", []):
            st.warning(finding)
        if row["replacement_id"] or problems:
            return
        buttons = st.columns(2)
        fresh = buttons[0].button("换同考点新题", disabled=bool(st.session_state.get(swap_key)),
                                  key=f"{selection}_{job}_swap")
        locked = buttons[1].button("锁定原图只改数字", disabled=bool(st.session_state.get(swap_key)) or not can_lock(question),
                                   key=f"{selection}_{job}_locked",
                                   help="适用于有锁图且可用 SymPy 验算的客观题。")
        if fresh or locked:
            try:
                if not worker_alive(db_path):
                    raise ValueError("后台任务未启动，原题已保留。")
                st.session_state[swap_key] = queue_swap(db_path, job, str(number), row["result"],
                                                        reason_hint="locked" if locked else "new")
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.info("换题已排队。")
