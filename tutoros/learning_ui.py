"""学生档案里的学情建议和证据。"""
import streamlit as st

from tutoros.classroom import OUTCOMES, pending_points
from tutoros.exam_review import list_reviews as list_exam_reviews
from tutoros.knowledge import get_module, point_names
from tutoros.learning import EVIDENCE_LABELS, STATUS_LABELS, list_evidence, overview, set_status
from tutoros.sessions import ROLES


def _save(db_path, student_id, module_id, status, by, expected):
    try:
        set_status(db_path, student_id, module_id, status, by=by, expected_updated_at=expected)
    except ValueError as exc:
        st.session_state["learning_error"] = str(exc)
    else:
        st.session_state["learning_notice"] = "学情已保存。"


def _evidence_label(item):
    result = item["result"]
    if isinstance(result, dict):
        if "status" in result:
            result = "采纳建议" if result.get("confirmed_suggestion") else "手动设置"
            result += f"为{STATUS_LABELS[item['result']['status']]}"
        elif "role" in result:
            result = ROLES.get(result["role"], result["role"])
        elif "correct" in result:
            result = "答对" if result["correct"] else "答错"
        elif result.get("outcome") in OUTCOMES:
            result = OUTCOMES[result["outcome"]]
        else:
            result = result.get("text", "")
    parts = [item["happened_on"], EVIDENCE_LABELS[item["kind"]]]
    if item["ref_id"] is not None:
        parts.append(f"记录 #{item['ref_id']}")
    if item["point_id"]:
        parts.append(item["point_id"])
    if result:
        parts.append(str(result))
    return " · ".join(parts)


def render_learning(db_path, student_id):
    if error := st.session_state.pop("learning_error", None):
        st.error(error)
    if notice := st.session_state.pop("learning_notice", None):
        st.success(notice)
    if points := pending_points(db_path, student_id):
        labels = point_names()
        st.caption("待巩固 · " + "、".join(labels.get(p) or get_module(p.split(".")[0])["name"] for p in points))
    for item in overview(db_path, student_id):
        module = item["module"]
        status, stats = item["status"], item["stats"]
        suggestion = item["suggestion"]
        title = f"{module['name']} · {STATUS_LABELS[status]}"
        if suggestion:
            title += f" · 建议{STATUS_LABELS[suggestion]}"
        prefix = f"learning_{student_id}_{module['id']}"
        expected = item["updated_at"] or ""
        with st.expander(title, key=prefix):
            st.caption(f"课堂 {stats['lessons']} 次 · 最近作答 {stats['attempts']} 次，对 {stats['correct']} 次"
                       + (f" · 最近证据 {stats['latest']}" if stats["latest"] else ""))
            if suggestion:
                st.button(f"采纳建议：{STATUS_LABELS[suggestion]}", key=prefix + "_adopt", on_click=_save,
                          args=(db_path, student_id, module["id"], suggestion, "suggestion", expected))
            picked = st.selectbox("手动设置状态", list(STATUS_LABELS), index=list(STATUS_LABELS).index(status),
                                  format_func=STATUS_LABELS.get, key=prefix + "_status_" + expected)
            st.button("保存状态", key=prefix + "_save", disabled=picked == status, on_click=_save,
                      args=(db_path, student_id, module["id"], picked, "teacher", expected))
            if stats["evidence"]:
                for fact in list_evidence(db_path, student_id, module["id"]):
                    st.text(_evidence_label(fact))
            else:
                st.caption("暂无证据。")


def render_learning_summary(db_path, student_id):
    progress, retests = st.columns(2)
    with progress.container(border=True, key=f"tutor_card_learning_{student_id}"):
        st.markdown("**学情**")
        saved = [item for item in overview(db_path, student_id) if item["status"] not in ("new", "skipped")]
        counts = [f"{sum(item['status'] == status for item in saved)} 项{STATUS_LABELS[status]}"
                  for status in ("mastered", "learned", "weak") if any(item["status"] == status for item in saved)]
        st.write(" · ".join(counts) if counts else "暂无已确认学情")
    with retests.container(border=True, key=f"tutor_card_retests_{student_id}"):
        st.markdown("**最近错题与待巩固**")
        recent = next((review for review in list_exam_reviews(db_path, student_id) if review["facts"].get("wrong")), None)
        if recent:
            wrong = recent["facts"]["wrong"]
            numbers = "、".join(map(str, wrong[:8]))
            st.write(f"{recent['title']} · {recent['exam_date']} · 第 {numbers} 题")
            if len(wrong) > 8:
                st.caption(f"共 {len(wrong)} 道已登记错题")
        points = pending_points(db_path, student_id)
        if points:
            labels = point_names()
            st.write("、".join(labels.get(point) or get_module(point.split(".")[0])["name"] for point in points[:5]))
            if len(points) > 5:
                st.caption(f"共 {len(points)} 个考点")
        elif not recent:
            st.write("暂无错题或待复测考点")
