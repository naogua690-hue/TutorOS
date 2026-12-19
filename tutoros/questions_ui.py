"""题库页面：导入资料、待确认、浏览、AI 出题。"""
from pathlib import Path
import re

import streamlit as st

from tutoros.jobs import enqueue
from tutoros.jobs_ui import render_library_progress
from tutoros.library_jobs import TARGET, usable_counts
from tutoros.knowledge import card_statuses, get_module, list_modules, point_names
from tutoros.llm import LLMError
from tutoros.prep_ui import get_client
from tutoros.qgen import CardNotConfirmedError, generate_for_point, verification_models, verify_questions
from tutoros.qimport import INBOX, PAGES, file_hash, inbox_files
from tutoros.question_quality import confirm_open_recheck, record_finding, reviewed_questions
from tutoros.question_quality_ui import render_quality
from tutoros.questions import (MATERIAL_KINDS, OPEN_TYPES, QTYPES, SOURCE_KINDS, TRUST_LABELS, DuplicateMaterialError,
                               ambiguity_review, blank_count, coverage, find_material_by_hash, get_question, list_materials,
                               list_questions, review_queue, set_archived, set_trust, update_question)
from tutoros.teaching import RecordConflictError

ERRORS = (ValueError, LLMError, RecordConflictError, DuplicateMaterialError, OSError)
TRUST_ICONS = {"printed": "🟢", "teacher": "✅", "ai_verified": "🔵", "unverified": "⚪", "flagged": "🟠"}
STATUS_LABELS = {"pending": "待确认", "incomplete": "不完整", "confirmed": "已确认"}
POINTS = point_names()


def point_label(pid):
    return f"{pid} {POINTS.get(pid, '')}"


def _client(db_path):
    client = get_client(db_path)
    if client is None:
        st.error("还没有配置 DeepSeek 密钥，请先到“设置”页配置。")
    return client


def render_question(db_path, q: dict, *, key: str, show_pages: bool = True) -> None:
    """一道题：内容、答案、验证详情；下面可编辑、确认、作废。"""
    st.markdown(f"{TRUST_ICONS[q['trust']]} **#{q['id']}**　{QTYPES[q['qtype']]} · {TRUST_LABELS[q['trust']]} · "
                f"{SOURCE_KINDS[q['source_kind']]} · 难度{q['difficulty']}　`{'` `'.join(q['points'])}`")
    if q.get("passage_body"):
        with st.expander("共用语篇"):
            st.text(q["passage_body"])
    st.text(q["stem"])
    if q["options"]:
        st.text("\n".join(f"{'ABCDE'[i]}. {o}" for i, o in enumerate(q["options"])))
    answer = "　/　".join(q["answers"]) if q["qtype"] == "fill" and blank_count(q["stem"]) <= 1 else "、".join(q["answers"])
    st.markdown(f"**答案：** {answer or '（开放题，无固定答案）'}")
    if q["explanation"]:
        st.caption("解析：" + q["explanation"])
    if q["error_tags"]:
        st.caption("错因：" + "；".join(f"{k} → {v}" for k, v in q["error_tags"].items()))
    info = q.get("verify_info") or {}
    solve = info.get("blind_solve")
    if solve:
        st.caption("盲解：" + "；".join(f"{m} 答 {a}" for m, a in solve["answers"].items()) + f"（库里答案 {solve['expected']}）"
                   + ("　疑问：" + "；".join(solve["doubts"].values()) if solve["doubts"] else ""))
        if failure := solve.get("recheck_error"):
            st.warning(failure)
    if info.get("disagree"):
        st.warning(f"印刷答案与模型作答不一致：印刷 {q['answers']}，模型 {info.get('model_answers')}。请看原页。")
    elif info.get("origin") == "import" and not info.get("printed"):
        st.caption("资料上没有印答案，答案是 AI 做的，请核对。")
    if show_pages and info.get("pages") and q.get("material_id"):
        material = next((m for m in list_materials(db_path) if m["id"] == q["material_id"]), None)
        first = re.search(r"\d+", str(info["pages"]))
        if material and first and material["file_hash"][:16] and (PAGES / material["file_hash"][:16] / f"p{int(first.group()):02d}.jpg").exists():
            with st.expander(f"查看原页（第 {info['pages']} 页）"):
                st.image(str(PAGES / material["file_hash"][:16] / f"p{int(first.group()):02d}.jpg"))
    render_quality(db_path, q, key=key)
    hold = ambiguity_review(q)
    state = hold.get("state")
    _render_ambiguity(db_path, q, hold, key=key)
    cols = st.columns(3)
    if (q["trust"] != "teacher" and state not in ("needs_revision", "awaiting_recheck")
            and cols[0].button("✅ 核对无误，确认", key=key + "_ok")):
        _guard(lambda: set_trust(db_path, q["id"], "teacher", expected_revision=q["revision"]), "已确认。")
    if cols[2].button("作废这题", key=key + "_del"):
        _guard(lambda: set_archived(db_path, q["id"], True, expected_revision=q["revision"]), "已作废。")
    with cols[1].expander("编辑"):
        with st.form(key + "_form"):
            stem = st.text_area("题干", q["stem"], height=80)
            options = st.text_area("选项（一行一个，不带字母）", "\n".join(q["options"]), height=90)
            answers = st.text_input("答案（选择题写字母；填空题多个都对的写法用 | 分开；多个空按顺序用 | 分开）", " | ".join(q["answers"]))
            points = st.multiselect("知识点", list(POINTS), default=q["points"], format_func=point_label)
            explanation = st.text_area("解析", q["explanation"], height=60)
            difficulty = st.selectbox("难度", [1, 2, 3], index=q["difficulty"] - 1)
            label = "保存修改，等待复验" if hold else "保存修改并确认"
            if st.form_submit_button(label):
                fields = {"stem": stem, "options": [o for o in options.splitlines() if o.strip()],
                          "answers": [a.strip() for a in answers.split("|") if a.strip()], "points": points,
                          "explanation": explanation, "difficulty": difficulty}
                _guard(lambda: update_question(db_path, q["id"], fields, expected_revision=q["revision"]),
                       "已保存修改，请核对下方状态。" if hold else "已保存并确认。")


def _render_ambiguity(db_path, q, hold, *, key):
    state = hold.get("state")
    if state in ("needs_revision", "awaiting_recheck"):
        status = "修改题面、答案或评分规则后可复验。" if state == "needs_revision" else "复验通过后恢复使用。"
        st.warning("已暂停在默认题库使用。" + status)
    if hold:
        with st.expander("歧义处理记录", key=key + "_hold_history"):
            for finding in reversed(hold["findings"]):
                st.text(f"#{finding['question_id']} · v{finding['question_revision']}\n"
                        f"另一种作答　{finding['alternative']}\n题面原句　{finding['evidence']}\n理由　{finding['reason']}")
            if hold.get("recheck"):
                checked = hold["recheck"]
                st.caption(f"v{checked['revision']} 复验通过，已恢复到默认题库。")
                if checked["method"] == "teacher_open":
                    st.text(f"独立作答　{checked['work']}\n评分核对　{checked['reason']}")
            solve = (q.get("verify_info") or {}).get("blind_solve") or {}
            for label, values in (("独立反证", solve.get("counterchecks", {})), ("原上报答案复验", solve.get("reported_checks", {}))):
                for who, proof in values.items():
                    st.text(f"{label} · {who}　{proof['alternative']}\n题面原句　{proof['quote']}\n理由　{proof['reason']}")
    if q["archived"]:
        return
    if state not in ("needs_revision", "awaiting_recheck"):
        with st.expander("登记单题歧义", key=key + "_flag"):
            with st.form(key + "_finding"):
                alternative = st.text_input("可能成立的另一答案")
                evidence = st.text_area("题面原句")
                reason = st.text_area("为什么也能成立")
                if st.form_submit_button("暂停使用并留证"):
                    _guard(lambda: record_finding(db_path, q["id"], expected_revision=q["revision"],
                                                   alternative=alternative, evidence=evidence, reason=reason),
                           "已记录歧义。这道题已从默认选题中暂停。")
    if state != "awaiting_recheck":
        return
    if q["qtype"] in OPEN_TYPES:
        with st.expander("独立复验开放题", key=key + "_open_review"):
            with st.form(key + "_open_recheck"):
                work = st.text_area("独立作答")
                reason = st.text_area("新评分规则如何处理异答")
                if st.form_submit_button("确认复验并恢复"):
                    _guard(lambda: confirm_open_recheck(db_path, q["id"], expected_revision=q["revision"], work=work,
                                                         reason=reason),
                           "已保存独立作答和评分核对，题目恢复使用。")
    elif q["trust"] == "unverified":
        if st.button("重新双模型盲解", key=key + "_dual_recheck") and (client := _client(db_path)):
            try:
                with st.spinner("独立盲解和异答核对中…"):
                    stats = verify_questions(db_path, client, question_ids=[q["id"]])
            except ERRORS as exc:
                st.error(str(exc))
            else:
                st.session_state["notice"] = ("复验通过，题目恢复使用。" if stats["verified"] else
                                              "复验未通过，题目继续暂停。请核对作答证据。")
                st.rerun()
    else:
        st.caption("需要根据本轮作答证据再次修改，然后重做复验。")


def _guard(action, message):
    try:
        action()
    except ERRORS as exc:
        st.error(str(exc))
    else:
        st.session_state["notice"] = message
        st.rerun()


# ---------- 标签页 ----------

def tab_import(db_path):
    render_library_progress(db_path, "import_pdf")
    INBOX.mkdir(parents=True, exist_ok=True)
    uploads = st.file_uploader("导入 PDF", type=["pdf"], accept_multiple_files=True, key="qb_upload",
                               help=f"只上传试卷或讲义。页面会发给 DeepSeek 识别，请勿上传学生资料。也可放入 {INBOX}。")
    for f in uploads or []:
        name = re.sub(r'[\\/:*?"<>|]', "_", Path(f.name).name)[:120]
        target = INBOX / name
        if not target.exists():
            target.write_bytes(f.getvalue())
    files = inbox_files()
    if not files:
        st.caption("收件箱里还没有 PDF。")
        return
    pending = {}
    for path in files:
        if path.resolve().parent != INBOX.resolve():
            continue
        digest = file_hash(path)
        material = find_material_by_hash(db_path, digest)
        with st.container(border=True, key=f"tutor_card_inbox_{path.name}"):
            st.text(f"{path.name}　{path.stat().st_size / 1024 / 1024:.1f} MB")
            if material:
                st.caption(f"✅ 已导入：#{material['id']} {material['title']}（{STATUS_LABELS[material['status']]}）")
                from tutoros.qimport import failed_pages
                pages = failed_pages(material)
                if pages:
                    st.warning("第 " + "、".join(map(str, pages)) + " 页待识别。")
                    if st.button("仅重试失败页", key=f"qb_retry_{path.name}") and _client(db_path):
                        params = {"path": str(path.resolve()), "digest": digest, "kind": material["kind"], "retry_failed": True}
                        enqueue(db_path, "import_pdf", params, dedupe_key=f"import:{digest}")
                        st.success("已排队。")
                continue
            if digest in pending:
                st.caption("与上面一份 PDF 的内容相同。")
                continue
            c1, c2, c3 = st.columns(3)
            kind = c1.selectbox("资料类型", list(MATERIAL_KINDS)[:3], format_func=MATERIAL_KINDS.get, key=f"qb_kind_{digest[:8]}")
            region = c2.text_input("地区（可空，识别后自动补）", key=f"qb_region_{digest[:8]}")
            year = c3.text_input("年份（可空）", key=f"qb_year_{digest[:8]}")
            params = {"path": str(path.resolve()), "digest": digest, "kind": kind, "region": region, "year": year}
            pending[digest] = params
            if st.button("开始导入这份", key=f"qb_go_{digest[:8]}") and _client(db_path):
                enqueue(db_path, "import_pdf", params, dedupe_key=f"import:{digest}")
                st.success("已排队，可在本页查看导入进度。")
    if pending and st.button(f"全部导入（{len(pending)} 份）", key="qb_import_all", type="primary") and _client(db_path):
        for digest, params in pending.items():
            enqueue(db_path, "import_pdf", params, dedupe_key=f"import:{digest}")
        st.success(f"已安排 {len(pending)} 份，进行中的同一份资料会复用原任务。")


def tab_review(db_path):
    materials = [m for m in list_materials(db_path) if m["question_count"]]
    if not materials:
        st.caption("还没有可核对的题目。先导入资料，或用 AI 出题。")
        return
    labels = {m["id"]: f"#{m['id']} {m['title']} · {MATERIAL_KINDS[m['kind']]} · {STATUS_LABELS[m['status']]} · {m['question_count']}题" for m in materials}
    material_id = st.selectbox("选择资料", list(labels), format_func=labels.get, key="qb_review_material")
    material = next(m for m in materials if m["id"] == material_id)
    if material["note"]:
        st.warning("这份资料：" + material["note"])
    attention = list_questions(db_path, material_id=material_id, trusts=("flagged", "unverified"), limit=500)
    attention.sort(key=lambda q: (q["trust"] != "flagged", q["id"]))
    unverified = [q for q in attention if q["trust"] == "unverified" and q["qtype"] in ("choice", "fill", "cloze", "reading")]
    st.markdown(f"需要你过目的题：**{len(attention)}** 道（🟠存疑 {sum(q['trust'] == 'flagged' for q in attention)}，⚪未验证 {sum(q['trust'] == 'unverified' for q in attention)}）")
    if unverified and st.button(f"🤖 让 AI 先盲解验证这 {len(unverified)} 道题（两个模型独立做题）", key="qb_verify"):
        client = _client(db_path)
        if client:
            with st.status("盲解验证中…", expanded=True) as status:
                try:
                    stats = verify_questions(db_path, client, question_ids=[q["id"] for q in unverified], on_progress=status.write)
                except ERRORS as exc:
                    status.update(label="验证未完成", state="error")
                    st.error(str(exc))
                else:
                    status.update(label="验证完成", state="complete")
                    st.session_state["notice"] = f"盲解验证：一致 {stats['verified']} 道，存疑 {stats['flagged']} 道" + (f"，{stats['failed_batches']} 组没拿到结果" if stats["failed_batches"] else "") + "。"
                    st.rerun()
    shown = st.session_state.get("qb_shown", 10)
    for q in attention[:shown]:
        with st.container(border=True, key=f"tutor_card_review_{q['id']}"):
            render_question(db_path, q, key=f"qb_rev_{q['id']}")
    if len(attention) > shown and st.button(f"再显示 10 道（还有 {len(attention) - shown} 道）", key="qb_more"):
        st.session_state["qb_shown"] = shown + 10
        st.rerun()
    if not attention:
        st.success("这份资料的题都已处理。")
    if not attention and material["status"] != "confirmed":
        st.caption("可以把资料标记为已确认。")


def tab_browse(db_path):
    modules = list_modules()
    cover = coverage(db_path)
    rows = {"模块": [], "题数": [], "可直接用": [], "存疑": [], "未验证": []}
    for m in modules:
        stats = [cover.get(p["id"], {}) for p in m["points"]]
        rows["模块"].append(f"{m['id']} {m['name']}")
        rows["题数"].append(sum(s.get("total", 0) for s in stats))
        rows["可直接用"].append(sum(s.get(t, 0) for s in stats for t in ("printed", "teacher", "ai_verified")))
        rows["存疑"].append(sum(s.get("flagged", 0) for s in stats))
        rows["未验证"].append(sum(s.get("unverified", 0) for s in stats))
    with st.expander("各模块题量（一道题挂多个知识点时会重复计数）", expanded=False):
        st.dataframe(rows, hide_index=True, width="stretch")
    render_fill_plan(db_path, card_statuses(db_path))
    render_library_progress(db_path, "fill_point")
    c1, c2, c3, c4 = st.columns(4)
    module_id = c1.selectbox("模块", [None] + [m["id"] for m in modules], format_func=lambda x: "全部" if x is None else f"{x} {get_module(x)['name']}", key="qb_f_module")
    point_id = c2.selectbox("细分点", [None] + ([p["id"] for p in get_module(module_id)["points"]] if module_id else []),
                            format_func=lambda x: "全部" if x is None else point_label(x), key="qb_f_point")
    qtype = c3.selectbox("题型", [None, *QTYPES], format_func=lambda x: "全部" if x is None else QTYPES[x], key="qb_f_type")
    trust = c4.selectbox("可信等级", [None, *TRUST_LABELS], format_func=lambda x: "全部" if x is None else TRUST_LABELS[x], key="qb_f_trust")
    filters = (module_id, point_id, qtype, trust)
    if st.session_state.get("qb_browse_filters") != filters:
        st.session_state.update(qb_browse_filters=filters, qb_browse_offset=0)
    offset = st.session_state.get("qb_browse_offset", 0)
    questions = list_questions(db_path, module_id=module_id, point_id=point_id, qtype=qtype,
                               trusts=(trust,) if trust else None, limit=41, offset=offset)
    if not questions and offset:
        st.session_state["qb_browse_offset"] = max(0, offset - 40)
        st.rerun()
    if not questions:
        st.caption("没有符合条件的题目。")
        return
    prev, label, nxt = st.columns(3)
    prev.button("上一页", key="qb_browse_prev", disabled=not offset,
                on_click=st.session_state.update, kwargs={"qb_browse_offset": max(0, offset - 40)})
    label.caption(f"第 {offset + 1}–{offset + min(len(questions), 40)} 道")
    nxt.button("下一页", key="qb_browse_next", disabled=len(questions) <= 40,
               on_click=st.session_state.update, kwargs={"qb_browse_offset": offset + 40})
    for q in questions[:40]:
        with st.container(border=True, key=f"tutor_card_browse_{q['id']}"):
            render_question(db_path, q, key=f"qb_br_{q['id']}", show_pages=False)


def _open_card(module_id, origin):
    st.session_state["qb_card_origin"] = origin
    st.session_state["qb_return_module"] = module_id
    st.session_state["kb_module"] = module_id
    st.session_state["page"] = "知识库"


def return_to_questions():
    st.session_state["page"] = "题库"
    st.session_state["qb_section"] = st.session_state.pop("qb_card_origin")
    module = st.session_state.pop("qb_return_module")
    if st.session_state["qb_section"] == "出题":
        st.session_state["qb_g_module"] = module
    st.session_state.pop("prep_knowledge_open", None)


def tab_attention(db_path):
    shown = st.session_state.get("qb_attention_shown", 5)
    flagged_count, flagged = review_queue(db_path, limit=shown)
    sample_count, samples = review_queue(db_path, sample=True, limit=shown)
    statuses = card_statuses(db_path)
    drafts = [m for m in list_modules() if statuses.get(m["id"]) == "draft"]
    st.caption(f"待处理题 {flagged_count} 道　·　讲解卡草稿 {len(drafts)} 张　·　抽查样本 {sample_count} 道")
    for title, key, questions in (("待处理题", "flagged", flagged), ("讲解卡草稿", "drafts", drafts),
                                  ("抽查样本", "samples", samples)):
        if not questions:
            continue
        st.subheader(title)
        for item in questions:
            if key == "drafts":
                st.button(f"核对讲解卡 · {item['name']}", key=f"qb_card_{item['id']}",
                          on_click=_open_card, args=(item["id"], "收件箱"))
            else:
                with st.container(border=True, key=f"tutor_card_inbox_{key}_{item['id']}"):
                    render_question(db_path, item, key=f"qb_attention_{item['id']}")
    if max(flagged_count, sample_count) > shown and st.button("查看更多题", key="qb_attention_more"):
        st.session_state["qb_attention_shown"] = shown + 10
        st.rerun()
    if not (flagged_count or drafts or sample_count):
        st.caption("暂无待处理内容。")
    if reviewed := reviewed_questions(db_path):
        with st.expander("最近的教学质量意见"):
            for q in reviewed:
                st.text(f"#{q['id']} · {q['stem'][:100]}")
                render_quality(db_path, q, key=f"quality_inbox_{q['id']}")


def render_fill_plan(db_path, statuses):
    modules = {m["id"]: m for m in list_modules() if statuses.get(m["id"]) == "confirmed"}
    with st.expander("一键补足"):
        if not modules:
            st.caption("请先确认至少一张讲解卡。")
            return
        all_modules = st.checkbox("全部已确认讲解卡的模块", key="qb_fill_all")
        selected = list(modules) if all_modules else st.multiselect(
            "选择要补题的模块", list(modules), format_func=lambda key: modules[key]["name"], key="qb_fill_modules",
        )
        usable = usable_counts(db_path)
        gaps = {p["id"]: TARGET - usable.get(p["id"], 0) for key in selected for p in modules[key]["points"]
                if usable.get(p["id"], 0) < TARGET}
        if not gaps:
            if selected:
                st.caption(f"所选细分点都已有 {TARGET} 道可用题。")
            return
        first_round = sum(min(gap + 2, 20) for gap in gaps.values())
        st.caption(f"{len(gaps)} 个细分点缺 {sum(gaps.values())} 道可用题。首轮预计出 {first_round} 道，仍不足时最多补一轮。")
        st.caption(f"估算用量约 {sum(gaps.values()) * 500:,} tokens（按每道合格题约 500 tokens，实际用量可能不同）。")
        with st.form("qb_fill_confirmation"):
            confirmed = st.form_submit_button("确认并排队补题", type="primary")
        if confirmed and (client := _client(db_path)):
            verification_models(client)
            for point in gaps:
                enqueue(db_path, "fill_point", {"point_id": point, "target": TARGET}, dedupe_key=f"fill:{point}")
            st.success(f"已安排 {len(gaps)} 个细分点，可在本页查看补题进度。")


def tab_generate(db_path):
    statuses = card_statuses(db_path)
    modules = [m for m in list_modules() if m["group"] == "grammar"]
    options = [m["id"] for m in modules]
    module_id = st.selectbox("模块", options, format_func=lambda x: f"{x} {get_module(x)['name']}", key="qb_g_module")
    if statuses.get(module_id) != "confirmed":
        st.caption("本次按所选考点出题。")
    point_id = st.selectbox("细分点", [p["id"] for p in get_module(module_id)["points"]], format_func=point_label, key="qb_g_point")
    c1, c2 = st.columns(2)
    count = c1.slider("出几道", 1, 20, 10, key="qb_g_count")
    kinds = c2.multiselect("题型", ["choice", "fill"], default=["choice", "fill"], format_func=QTYPES.get, key="qb_g_kinds")
    deep = st.checkbox("双模型深度质检",key="qb_g_deep")
    if st.button("生成题目", key="qb_g_go", type="primary", disabled=not kinds):
        client = _client(db_path)
        if client:
            with st.status("出题中…", expanded=True) as status:
                try:
                    if deep:
                        verification_models(client)
                    made = generate_for_point(db_path, client, point_id, count=count, qtypes=tuple(kinds), on_progress=status.write)
                    stats = verify_questions(db_path, client, question_ids=made["ids"], on_progress=status.write) if deep and made["ids"] else None
                except ERRORS + (CardNotConfirmedError,) as exc:
                    status.update(label="未完成", state="error")
                    st.error(str(exc))
                else:
                    status.update(label="完成", state="complete")
                    msg = f"入库 {made['added']} 道（重复 {made['duplicate']}、不合格 {len(made['skipped'])}）"
                    if stats:
                        msg += f"；盲解：一致 {stats['verified']}、存疑 {stats['flagged']}"
                    st.session_state["notice"] = msg + "。请到“收件箱”抽查，尤其是存疑的。"
                    st.rerun()


def render_questions(db_path):
    if notice := st.session_state.pop("notice", None):
        st.success(notice)
    inbox, uploads, browse, generate = st.tabs(("收件箱", "导入", "浏览", "出题"), key="qb_section", on_change="rerun")
    with inbox:
        try:
            st.subheader("按资料核对")
            tab_review(db_path)
            with st.expander("待处理事项"):
                tab_attention(db_path)
        except ERRORS as exc:
            st.error(str(exc))
    for tab, render in ((uploads, tab_import), (browse, tab_browse), (generate, tab_generate)):
        with tab:
            try:
                render(db_path)
            except ERRORS as exc:
                st.error(str(exc))
