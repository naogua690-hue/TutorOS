"""老师在题库中查看并处理方法审题。"""
import streamlit as st

from tutoros.jobs import worker_alive
from tutoros.llm import LLMError
from tutoros.prep_ui import get_client
from tutoros.question_quality import ACTIONS, DIMENSIONS, VERDICTS, decide, enqueue_review, replacement_candidates, reviews_for
from tutoros.teaching_methods import STATUSES, list_methods, packaged_methods, relevant, stage_context, task_refs


def _question(q):
    st.text(f"#{q['id']} · v{q['revision']}\n{q['stem']}")
    if q["options"]:
        st.text("\n".join(f"{chr(65 + i)}. {option}" for i, option in enumerate(q["options"])))
    st.text("答案 · " + " / ".join(q["answers"]))
    if q.get("passage_body"):
        with st.expander(f"语篇 #{q['id']}"):
            st.text(q["passage_body"])


@st.fragment
def render_quality(db_path, q, *, key):
    # 其他题目页面控件不会在操作单道题时重新计算。
    from tutoros.questions import get_question
    q = get_question(db_path, q["id"])
    cards = list_methods(db_path)
    reviews = reviews_for(db_path, q["id"])
    with st.expander("教学质量审题", key=key + "_quality"):
        if not q["archived"]:
            possible = [c for c in cards if c["status"] == "draft"]
            names = {c["id"]: c["title"] for c in possible}
            trial = st.multiselect("本次试用待审方法", list(names), format_func=names.get, max_selections=1,
                                   key=key + "_trial")
            archived = {card["id"]: card["title"] for card in packaged_methods().values()
                        if card["layer"] == "kb_archive"}
            archive_method = st.selectbox("本次引用研修卡（可选）", list(archived), index=None,
                                          format_func=archived.get, key=key + "_archive",
                                          disabled=bool(trial))
            selected = relevant(db_path, "review", qtype=q["qtype"], drafts=trial, cards=cards)
            for card in selected:
                st.caption(f"{card['title']} · {card['id']} v{card['revision']} · {STATUSES[card['status']]}")
            if selected or stage_context(db_path, "verify"):
                st.caption("每次审核 1 道题，最多调用模型 1 次。审核含题干、语篇和参考答案。")
                if st.button("排队审核这道题", key=key + "_run"):
                    try:
                        if not worker_alive(db_path):
                            raise ValueError("后台未运行，请从桌面图标重新打开 TutorOS。")
                        if get_client(db_path) is None:
                            raise ValueError("请先配置 DeepSeek。")
                        jid = enqueue_review(db_path, q, task_refs(selected),
                                             explicit_method=None if trial else archive_method)
                    except (ValueError, LLMError) as exc:
                        st.error(str(exc))
                    else:
                        st.success(f"已安排任务 #{jid}。可在侧栏看进度，完成后刷新本页。")
            else:
                st.caption("请先在知识库确认适用方法，或选择待审方法试用。")
        st.button("刷新质量意见", key=key + "_refresh")
        for review in reviews[:10]:
            review_key = f"{key}_{review['id']}"
            current = q["revision"] == review["question_revision"] and not q["archived"]
            with st.expander(f"审核 #{review['id']} · 题目 v{review['question_revision']}" + ("" if current else " · 历史版本"),
                             key=review_key):
                for method in review["methods"]:
                    st.caption(f"{method['title']} · {method['id']} v{method['revision']} · {STATUSES[method['status']]}")
                for method in review["result"].get("teaching_skills", []):
                    st.caption(f"{method.get('title', method.get('package', '方法卡'))} · {method['id']}@{method['version']}")
                for dim, label in DIMENSIONS.items():
                    item = review["result"]["dimensions"][dim]
                    st.text(f"{label} · {VERDICTS[item['verdict']]}\n" +
                            "\n".join(item[field] for field in ("location", "reason", "suggestion") if item[field]))
                if unknown := review["result"]["unverified"]:
                    st.text("未核实项\n" + "\n".join(unknown))
                if review["action"]:
                    replacement = f" · #{review['replacement_id']}" if review["replacement_id"] else ""
                    st.text(f"已{ACTIONS[review['action']]}{replacement} · {review['reason']}")
                elif current:
                    _decision(db_path, q, review, review_key)


def _decision(db_path, q, review, key):
    action = st.radio("处理方式", list(ACTIONS), format_func=ACTIONS.get, horizontal=True, key=key + "_action")
    candidate = None
    if action == "replace":
        choices = {c["id"]: c for c in replacement_candidates(db_path, q)}
        if not choices:
            st.caption("目前没有同题型、考点重合的可用候选题。")
            return
        target = st.selectbox("替换候选", list(choices), format_func=lambda qid: f"#{qid} · {choices[qid]['stem'][:60]}",
                              key=key + "_candidate")
        candidate = choices[target]
        old, new = st.columns(2)
        with old:
            st.caption("原题")
            _question(q)
        with new:
            st.caption("替换题")
            _question(candidate)
    candidate_version = f"{candidate['id']}_{candidate['revision']}" if candidate else ""
    with st.form(f"{key}_{action}_{candidate_version}_form"):
        fields = None
        if action == "edit":
            fields = {
                "stem": st.text_area("题干", q["stem"]),
                "options": st.text_area("选项（每行一个）", "\n".join(q["options"])).splitlines(),
                "answers": [a.strip() for a in st.text_input("答案（用 | 分隔）", " | ".join(q["answers"])).split("|") if a.strip()],
                "explanation": st.text_area("解析", q["explanation"]),
            }
            st.caption("改动题干、选项或答案后，题目会回到未验证。")
        reason = st.text_input("处理理由")
        confirmed = action not in ("archive", "replace") or st.checkbox("确认作废原题并保留历史")
        if st.form_submit_button("保存处理决定"):
            try:
                if not confirmed:
                    raise ValueError("请先确认作废原题。")
                decide(db_path, review["id"], action, reason, fields=fields,
                       replacement_id=candidate["id"] if candidate else None,
                       replacement_revision=candidate["revision"] if candidate else None)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["notice"] = "已保存题目处理决定。"
                st.rerun()
