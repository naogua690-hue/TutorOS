"""学生的考后复盘入口。"""
from datetime import date
import sqlite3

import streamlit as st

from tutoros.exam_actions import SECTIONS
from tutoros.exam_review import list_reviews, review_papers, save_exam_review, save_feedback
from tutoros.exam_scan import (MARKS, MAX_PAGES, exam_jobs, prepare_page, queue_practice, queue_scan, queue_study,
                              review_key)
from tutoros.jobs import worker_alive
from tutoros.knowledge import point_names
from tutoros.library_jobs import _client
from tutoros.llm import LLMError

ERRORS = (ValueError, sqlite3.Error, OSError, LLMError)


def _require_background(db_path):
    _client(db_path)
    if not worker_alive(db_path):
        raise ValueError("请从桌面图标启动 TutorOS 后台，再发起任务。")


@st.fragment(run_every=2)
def _wait(db_path, kind, student_id, review_id, signature):
    jobs = exam_jobs(db_path, kind, student_id, review_id, signature, current=kind != "exam_scan")
    if not jobs or jobs[0]["status"] not in ("queued", "running"):
        st.rerun()
    if worker_alive(db_path):
        st.caption("后台处理中，可以先做其他事。")
    else:
        st.warning("后台已停，重新打开 TutorOS 后可查看任务状态。")


def _recognition(db_path, student_id, review_id, key):
    consumed = {r["facts"].get("scan_id") for r in list_reviews(db_path, student_id)}
    jobs = [job for job in exam_jobs(db_path, "exam_scan", student_id, review_id) if job["id"] not in consumed]
    latest = jobs[0] if jobs else None
    with st.expander("上传答卷识图", expanded=bool(latest)):
        photos = st.file_uploader("答卷照片", type=["png", "jpg", "jpeg", "webp"], accept_multiple_files=True,
                                  key=key + "_photos")
        if photos and len(photos) <= MAX_PAGES:
            crop = st.slider("识别范围（从上到下）", 0, 100, (0, 100), step=1, key=key + "_crop", format="%d%%")
            try:
                pages = [prepare_page(photo.getvalue(), crop) for photo in photos]
            except ValueError as exc:
                st.warning(str(exc))
            else:
                with st.expander("核对即将发送的图片", expanded=True):
                    for i, page in enumerate(pages, 1):
                        st.image(page, caption=f"第 {i} 页", width=340)
                st.caption("发送给 DeepSeek 前，请确认图片上已遮住姓名、学校、班级和考号。")
                running = latest and latest["status"] in ("queued", "running")
                if st.button("识别已遮挡的答卷", key=key + "_scan", disabled=bool(running)):
                    try:
                        _require_background(db_path)
                        queue_scan(db_path, student_id, review_id, pages)
                    except ERRORS as exc:
                        st.error(str(exc))
                    else:
                        st.rerun()
        elif photos:
            st.warning(f"每次最多识别 {MAX_PAGES} 张图片。")
        if latest and latest["status"] in ("queued", "running"):
            _wait(db_path, "exam_scan", student_id, review_id, None)
        elif latest and latest["status"] == "failed":
            st.error(latest["error"])
    if latest and latest["status"] == "done":
        for warning in latest["result"].get("warnings", []):
            st.warning(warning)
        return latest
    return None


def _edit(db_path, student_id, row=None):
    facts = row["facts"] if row else {}
    base = f"exam_{student_id}_{row['id']}_{row['revision']}" if row else f"exam_{student_id}_new"
    papers = review_papers(db_path, student_id)
    source = facts.get("paper_id")
    if source is not None and source not in papers:
        papers[source] = f"P{source} · 原试卷不可用"
    labels = point_names()
    review_id = row["id"] if row else None
    scan = _recognition(db_path, student_id, review_id, base)
    scan_data = scan["result"] if scan else {}
    scan_id = scan["id"] if scan else facts.get("scan_id")
    rows = scan_data.get("items", []) if scan else facts.get("recognized", [])
    old_identified_wrong = {r["no"] for r in facts.get("recognized", []) if r["mark"] == "错题"}
    other_wrong = [no for no in facts.get("wrong", []) if no not in old_identified_wrong]
    with st.form(f"{base}_review_{scan['id'] if scan else 0}"):
        recognized = None
        if rows:
            st.caption("核对可见作答和判卷标记，再保存。只有明确核对为「错题」的识别行会进入错题记录。")
            editable_rows = [{"section": "", "correction": "", "slot": "", "reference": "", **row} for row in rows]
            recognized = st.data_editor(editable_rows, hide_index=True, disabled=["page"],
                                        width="stretch", column_order=["no", "section", "answer", "mark", "correction",
                                                                       "slot", "reference", "stem", "evidence", "page"],
                                        column_config={"page": "页", "no": st.column_config.NumberColumn("题号", min_value=1, max_value=999, step=1),
                                                       "stem": "题面片段", "answer": "学生作答",
                                                       "mark": st.column_config.SelectboxColumn("判卷", options=MARKS, required=True),
                                                       "section": st.column_config.SelectboxColumn("板块", options=SECTIONS),
                                                       "correction": "红笔更正", "slot": "已核词性或句法位置",
                                                       "reference": "同卷得分参考",
                                                       "evidence": "可见依据"})
        elif scan:
            recognized = []
        title = st.text_input("考试名称", row["title"] if row else "", placeholder="例如 八年级期中英语")
        left, right = st.columns(2)
        day = left.date_input("考试日期", date.fromisoformat(row["exam_date"]) if row else date.today(), max_value=date.today())
        score = right.text_input("成绩（选填）", scan_data.get("score") or facts.get("score") or "", placeholder="例如 82 或 82/100")
        wrong = st.text_input("其他错题号（选填）" if rows else "错题号（选填）",
                              "、".join(map(str, other_wrong)), placeholder="例如 2、5、15 或 8-10")
        points = st.multiselect("已核对的考点", list(labels), default=facts.get("selected_points", []),
                                format_func=labels.get, placeholder="外部试卷可直接选考点")
        paper = st.selectbox("关联 TutorOS 试卷（选填）", [None, *papers], index=[None, *papers].index(source),
                             format_func=lambda i: papers[i] if i is not None else "外部考试或暂不关联") if papers else None
        if st.form_submit_button("核对后保存复盘" if scan else "保存复盘", type="primary"):
            try:
                rid = save_exam_review(db_path, student_id, title, day.isoformat(), score=score, wrong=wrong,
                                       points=points, paper_id=paper, review_id=review_id,
                                       expected_revision=row["revision"] if row else None, recognized=recognized,
                                       scan_id=scan_id)
            except ERRORS as exc:
                st.error(str(exc))
            else:
                st.session_state.pop(f"exam_edit_{student_id}", None)
                st.session_state[f"exam_open_{student_id}"] = rid
                st.rerun()


def _show_analysis(db_path, row):
    student_id, rid = row["student_id"], row["id"]
    signature = review_key(row)
    analysis = next(iter(exam_jobs(db_path, "exam_study", student_id, rid, signature, current=True)), None)
    if not analysis or analysis["status"] != "done":
        if analysis and analysis["status"] in ("queued", "running"):
            _wait(db_path, "exam_study", student_id, rid, signature)
            return
        if analysis and analysis["status"] == "failed":
            st.error(analysis["error"])
        if st.button("分析学情并做下次课建议", key=f"exam_study_{rid}", type="primary"):
            try:
                _require_background(db_path)
                queue_study(db_path, row)
            except ERRORS as exc:
                st.error(str(exc))
            else:
                st.rerun()
        return
    result = analysis["result"]
    st.markdown("**学情分析**")
    if count := result.get("objective_wrong"):
        st.caption(f"客观题至少有 {count} 道判错。缺题干时只看整体情况。")
    st.write(result["summary"])
    if incomplete := result.get("incomplete"):
        st.caption("缺少可归因证据的题号 " + "、".join(map(str, incomplete)))
    if writing := result.get("writing"):
        st.write("作文简评　" + writing)
    targets = {t["point"]: t for t in result["targets"]}
    if not targets:
        st.caption("当前证据还不足以安排专项练习。可修改考试记录，补上题面或已核考点。")
        return
    labels = point_names()
    st.markdown("**下次课建议**")
    for point, target in targets.items():
        st.write(labels[point])
        st.write(target["reason"])
        st.write(target["action"])
        st.caption(" · ".join(f"{d['title']} {d['count']} 题" for d in target["drills"]))
        if target["refs"]:
            st.caption("依据题号 " + "、".join(map(str, target["refs"])))
    previous = next(iter(exam_jobs(db_path, "free_prep", student_id, rid, signature, current=True)), None)
    if previous and previous["status"] in ("queued", "running"):
        _wait(db_path, "free_prep", student_id, rid, signature)
        return
    if previous and previous["status"] == "done":
        from tutoros.free_prep import free_export_blocked
        from tutoros.free_prep_ui import open_free_result
        blocked = free_export_blocked(previous["result"]["material"])
        st.button("查看缺题与审阅" if blocked else "查看练习与 Word", key=f"exam_practice_open_{rid}",
                  on_click=open_free_result, args=(previous["id"], student_id))
        if not blocked:
            return
    if previous and previous["status"] == "failed":
        st.error(previous["error"])
    selected = st.pills("选入练习", list(targets), default=list(targets), selection_mode="multi",
                        format_func=labels.get, key=f"exam_practice_points_{analysis['id']}")
    if st.button("重新生成练习" if previous and previous["status"] == "done" else "生成对应练习",
                 key=f"exam_practice_{rid}", type="primary", disabled=not selected):
        try:
            _require_background(db_path)
            queue_practice(db_path, row, analysis, selected)
        except ERRORS as exc:
            st.error(str(exc))
        else:
            st.rerun()


def render_exam_review(db_path, student_id):
    rows = {row["id"]: row for row in list_reviews(db_path, student_id)}
    if not rows:
        _edit(db_path, student_id)
        return
    key = f"exam_selected_{student_id}"
    if (opened := st.session_state.pop(f"exam_open_{student_id}", None)) in rows:
        st.session_state[key] = opened
    chosen = st.selectbox("考试记录", [*rows, None], key=key, format_func=lambda i:
                         f"{rows[i]['exam_date']} · {rows[i]['title']}" if i is not None else "录入另一场考试")
    if chosen is None:
        _edit(db_path, student_id)
        return
    row = rows[chosen]
    facts = row["facts"]
    edit_key = f"exam_edit_{student_id}"
    if st.session_state.get(edit_key) == chosen:
        st.button("返回反馈", key=f"exam_back_{student_id}", on_click=lambda: st.session_state.pop(edit_key, None))
        _edit(db_path, student_id, row)
        return
    if facts["wrong"] and not facts["points"] and not facts.get("recognized"):
        st.caption("错题已保存。补上已核对的考点后才会加入下次课建议。")
    _show_analysis(db_path, row)
    if row["confirmed"]:
        st.code(row["feedback"], language=None)
    with st.form(f"exam_feedback_{student_id}_{chosen}_{row['revision']}"):
        text = st.text_area("考后反馈" if row["confirmed"] else "考后反馈草稿", row["feedback"], height=160)
        if st.form_submit_button("确认反馈"):
            try:
                save_feedback(db_path, student_id, chosen, text, expected_revision=row["revision"])
            except ERRORS as exc:
                st.error(str(exc))
            else:
                st.rerun()
    if facts["points"]:
        st.button("打开常规课次计划", key=f"exam_route_{student_id}", on_click=lambda:
                  st.session_state.update({f"student_section_{student_id}": "计划"}))
    st.button("修改考试记录", key=f"exam_edit_button_{student_id}",
              on_click=lambda: st.session_state.update({edit_key: chosen}))
