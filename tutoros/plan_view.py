"""把备课 JSON 显示成老师能直接阅读的讲义，替代折叠的原始 JSON。只读，不改数据。"""
import streamlit as st

SEVERITY_ICON = {"错误": "🔴", "存疑": "🟠", "建议": "🔵"}


def _answer(show, text):
    return f"　**答案：{text}**" if show else ""


def render_readable(body: dict, *, show_answers: bool = True) -> None:
    handout = body["student_handout"]
    st.markdown(f"### {handout['handout_title']}")
    for index, section in enumerate(handout.get("knowledge_guide", [])):
        with st.container(border=True, key=f"tutor_card_handout_{index}"):
            st.markdown(f"**📘 {section['title']}**")
            st.markdown("\n".join("- " + p for p in section["key_points"]))
            st.markdown("**步骤：** " + " → ".join(section["steps"]))
            for ex in section["worked_examples"]:
                st.markdown(f"- 例：{ex['example']}  \n  {ex['explanation']}")
            st.markdown("**易错：** " + "；".join(section["pitfalls"]))
    part1 = handout["part1_review_dictation"]
    st.markdown("#### Part 1 复习默写")
    st.markdown("、".join(f"{w['en']}（{w['pos']} {w['cn']}）" for w in part1["common_words"]))
    for name, words in part1["personal_error_words"].items():
        st.markdown(f"- **{name}**：" + "；".join(w["cn_prompt"] + _answer(show_answers, w["answer"]) for w in words))
    part2 = handout["part2_new_vocab_and_sentences"]
    st.markdown("#### Part 2 本课词汇与句型")
    st.table({"单词": [c["word"] for c in part2["phonics_drill_cards"]],
              "音节": [c["syllables"] for c in part2["phonics_drill_cards"]],
              "释义": [c["meaning"] for c in part2["phonics_drill_cards"]],
              "搭配": [c["collocation"] for c in part2["phonics_drill_cards"]]})
    for item in part2["key_sentences_fill"]:
        st.markdown(f"- {item['cn']}　{item['en_blank']}" + _answer(show_answers, item["answer"]))
    drills = handout["part3_wenzhou_drills"]
    st.markdown("#### Part 3 练习")
    a = drills["vocab_usage_a"]
    st.markdown("**词汇运用 A**　词库：" + " / ".join(a["word_bank"]))
    for q in a["questions"]:
        st.markdown(f"{q['no']}. {q['sentence']}" + _answer(show_answers, q["answer"]))
    st.markdown("**词汇运用 B**")
    for q in drills["vocab_usage_b"]:
        st.markdown(f"{q['no']}. {q['sentence']}（{q['hint']}）" + _answer(show_answers, q["answer"]))
    st.markdown("**语法填空**")
    st.text(drills["grammar_fill"]["passage_with_blanks"])
    if show_answers:
        st.markdown("　".join(f"({x['no']}) **{x['answer']}**" for x in drills["grammar_fill"]["answers"]))
    micro = drills["reading_or_cloze_micro"]
    st.markdown(f"**{micro['type']}**")
    st.text(micro["content"])
    for q in micro["questions"]:
        options = "　".join(f"{'ABCD'[i]}. {o}" for i, o in enumerate(q["options"]))
        st.markdown(f"{q['no']}. {q['q']}  \n{options}" + _answer(show_answers, q["answer"]))
    st.markdown("#### Part 4 作业")
    st.markdown("\n".join("- " + h for h in handout["part4_homework"]))


def render_review(review: dict) -> None:
    verdict = review["verdict"]
    issues = review.get("issues", [])
    if verdict == "通过":
        st.success("AI 审题：未发现错误或存疑项。" + (review.get("note") or "") + " 仍请老师终审。")
    elif verdict == "审题失败":
        st.warning(review.get("note") or "审题未完成，请人工逐题核对。")
    else:
        counts = {s: sum(1 for i in issues if i["severity"] == s) for s in SEVERITY_ICON}
        st.warning(f"AI 审题：错误 {counts['错误']} 项、存疑 {counts['存疑']} 项、建议 {counts['建议']} 项。"
                   + (review.get("note") or ""))
    for item in issues:
        line = f"{SEVERITY_ICON[item['severity']]} **{item['severity']}** · {item['location']}：{item['problem']}"
        if item.get("fix"):
            line += f"  \n　建议：{item['fix']}"
        st.markdown(line)
    st.caption("审题结论由模型给出，可能误报或漏报，不代表已证明正确。")
