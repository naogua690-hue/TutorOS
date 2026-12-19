"""Presentation shared by independent and scheduled preparation."""
from html import escape

import streamlit as st

from tutoros.jobs import ExamBudget


def prep_columns(key):
    with st.container(key=f"prep_split_{key}"):
        return st.columns((38, 62), gap="medium")


def prep_context(db_path, origin, people=(), *, job_id=None):
    labels = {"教师工作台": "工作台", "学生档案": "学生", "课堂记录": "课堂"}
    path = f"{labels[origin]} / 备课" if origin in labels else "备课"
    if people:
        path += " · " + "、".join(people)
    badge = ""
    if job_id is not None:
        try:
            budget = ExamBudget(db_path, job_id)
        except ValueError:
            pass
        else:
            caption = f"AI 剩余 {budget.remaining()} / {budget.limit} 次" if budget.used is not None else "AI 额度暂无记录"
            badge = f'<span class="prep-budget">{caption}</span>'
    st.html(f'<div class="prep-context-bar"><span class="prep-context-label">{escape(path)}</span>{badge}</div>')


def prep_result_empty():
    with st.container(key="prep_result_empty"):
        st.markdown("**备课结果**")
        st.caption("生成后可在这里预览题目和下载 Word。")
