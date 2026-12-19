"""模块、单元和独立成册共用同一套自由备课入口。"""
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
from random import sample

import streamlit as st

from tutoros.database import connection
from tutoros.docx_export import paper_text
from tutoros.free_documents import DOWNLOAD_EDITIONS, TEACHER_QUICK_LABEL, display_chapter, material_refs, read_available_items, standalone_files
from tutoros.free_exam import exam_gaps, exam_teacher_returns, gap_line, reading_slot_label, resolve_reading_slots
from tutoros.free_prep import (encode, free_prep_version, requested_count,
                             uncovered_points, version_label, workbook_word_gaps)
from tutoros.free_slot_swap import SWAP_FAILURE, last_swap, queue_swap, slots
from tutoros.free_student_paper import paper_release_problems, paper_review_notes
from tutoros.jobs import ExamBudget, cancel, enqueue, worker_alive
from tutoros.jobs_ui import STATUS
from tutoros.llm import LLMError, load_settings
from tutoros.module_export import CLOZE_DIRECTION, _student_stem, cloze_passage_view, reading_student_stem, split_passage_notes
from tutoros.questions import read_question
from tutoros.session_prep import adopt_free_prep, paper_question_view
from tutoros.sessions import get_session
from tutoros.students import timestamp
from tutoros.vocabulary import load_writing_vocabulary
from tutoros.word_bank import bank_words, uses_word_bank
from tutoros.word_preview_ui import show_word_preview

ROOT = Path(__file__).resolve().parents[1]


@st.fragment(run_every=2)
def _progress(db_path, job_id):
    with connection(db_path) as conn:
        row = conn.execute("SELECT status,progress FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row["status"] in ("queued", "running"):
        phase = "排队中" if row["status"] == "queued" else "生成中"
        st.info(f"{phase} · {row['progress']}" if row["progress"] else phase)
    else:
        st.rerun()


def word_picker(key, *, default=()):
    library = load_writing_vocabulary()
    options = {f"{w['en']} · {w['cn']} · {group}（{w['level']}）":
               {**w, "source": library["title"], "group": group} for group, words in library["groups"].items() for w in words}
    groups = st.multiselect("按词汇用途分组", list(library["groups"]), key=key + "_groups",
                            placeholder="全部分组，可选多个用途")
    left, right = st.columns(2)
    level = left.selectbox("词汇层级", ("初高中", "雅思进阶", "全部层级"), key=key + "_level")
    pool = [label for label, word in options.items()
            if (not groups or word["group"] in groups) and (level == "全部层级" or word["level"] == level)]
    initial = []
    by_entry = {(w["en"], w["cn"], w.get("group"), w.get("level")): label for label, w in options.items()}
    for word in default:
        label = by_entry.get((word["en"], word["cn"], word.get("group"), word.get("level")))
        if label is None or options[label] != word:
            label = f"{word['en']} · {word['cn']} · {word.get('group', '')}（原稿 {len(initial)+1}）"
            options[label] = word
        initial.append(label)
    if not pool:
        right.caption("这个范围暂无词条")
    else:
        if st.session_state.get(key + "_count", 1) > len(pool):
            st.session_state[key + "_count"] = len(pool)
        count = right.number_input("抽词数量", min_value=1, max_value=len(pool), value=min(20, len(pool)),
                                   key=key + "_count")
        left, right = st.columns(2)
        left.button(f"整组选入（{len(pool)}）", key=key + "_bundle", disabled=not groups,
                    on_click=_set_words, args=(key, pool))
        right.button(f"随机抽 {count} 词", key=key + "_draw", on_click=_draw_words, args=(key, pool, count))
    if key not in st.session_state:
        st.session_state[key] = initial
    total, clear = st.columns([3, 1], vertical_alignment="center")
    total.write(f"已选 {len(st.session_state[key])} 词")
    clear.button("清空", key=key + "_clear", disabled=not st.session_state[key], on_click=_set_words, args=(key, []))
    with st.expander("核对或增删词条"):
        selected = st.multiselect("本次选词", list(options), placeholder="按英文、中文或用途搜索", key=key)
    return [options[k] for k in selected]


def _set_words(key, words):
    st.session_state[key] = words


def _draw_words(key, pool, count):
    _set_words(key, sample(pool, count))


def open_free_result(job_id, student_id=None, *, stay_on_page=False):
    editor = st.session_state.get("prep_editor")
    if editor and st.session_state.get(editor["prefix"] + "_mode") == "free":
        from tutoros.prep_ui import close_prep
        close_prep()
    st.session_state["free_result_id"] = job_id
    st.session_state["free_result_student"] = student_id
    if not stay_on_page:
        st.session_state["page_requested"] = "学生档案" if student_id else "智能备课"
    st.session_state.pop("prep_knowledge_open", None)
    st.session_state.pop("prep_view_id", None)
    if student_id and not stay_on_page:
        section_key = f"student_section_{student_id}"
        # 从当前学生计划打开成品时，沿用已渲染的导航控件。
        if (st.session_state.get("page") == "学生档案"
                and st.session_state.get("selected_student") == student_id
                and st.session_state.get(section_key) == "计划"):
            return
        # 侧栏、收件箱和修订按钮都能打开结果，筛选控件可能已经渲染。
        st.session_state["free_student_requested"] = student_id


def preview(material, db_path, key, *, heading=True, revise=None, ai_disabled=False, swap=None, swapping=False):
    if heading:
        st.subheader(material["title"])
    release_problems = paper_release_problems(material)
    findings = list(dict.fromkeys([*workbook_word_gaps(material), *material.get("unfulfilled_no_cue", []),
                                   *material.get("unfulfilled_range", []), *material.get("repair_unresolved", []),
                                   *release_problems, *paper_review_notes(material)]))
    if release_problems:
        st.error("缺口待补 · 可下载教师工作稿。")
    constraints = material.get("exam_spec", {}).get("constraints", [])
    if constraints:
        st.error("\n\n".join(constraints))
    missing_sections = exam_gaps(material)
    for chapter in material["chapters"]:
        for block in chapter["blocks"]:
            if exam_teacher_returns(material, block) and block not in missing_sections:
                missing_sections.append(block)
    if len(missing_sections) > 1 and revise and not constraints and st.button(
            "修订全部待处理板块", key=key + "_exam_pending", disabled=ai_disabled):
        revise("exam_section", "__pending__")
    for block in missing_sections:
        st.write(gap_line(block))
        if not block.get("reading_slots_unresolved"):
            for slot in block.get("reading_slots", []):
                missing = slot["count"] - slot.get("actual_items", slot["count"])
                if missing > 0:
                    st.caption(f"{reading_slot_label(slot['passage_slot'])} · 还缺 {missing} 题")
        for _, issue in exam_teacher_returns(material, block):
            st.caption(issue)
        if note := block.get("revision_failure") or block.get("content_gap") or block.get("reason"):
            st.caption(note)
        if revise and not constraints and st.button("只补这一块", key=key + "_exam_" + block["id"], disabled=ai_disabled):
            revise("exam_section", block["id"])
    chapters = material["chapters"]
    count = sum(len(block.get("questions", ())) + len(block.get("entries", ()))
                for chapter in chapters for block in chapter["blocks"])
    st.caption(f"练习 {count} 题")
    recovery = [(block["title"], event) for chapter in chapters for block in chapter["blocks"]
                for event in block.get("recovery", [])]
    repairs = material.get("repair_attempts", [])
    if recovery or repairs:
        with st.expander("补题与复判记录"):
            for title, event in recovery:
                st.write(f"{title} · {event['step']} · {event.get('result') or event.get('reason', '')}")
            for attempt in repairs:
                label = "补题" if attempt["action"] == "gaps" else "按审阅返修"
                if reason := attempt.get("reason"):
                    st.write(f"{label} · {reason}")
                elif remaining := attempt.get("remaining"):
                    st.write(f"{label} · 仍待处理 {len(remaining)} 项")
                else:
                    st.write(f"{label} · 通过")
    gaps = []
    coverage_gap = False
    displays = []
    numbers = []
    offset = 1
    with connection(db_path) as conn:
        conn.execute("BEGIN")
        all_items = {q["id"]: q for q in read_available_items(conn, material_refs(material))}
        for chapter in chapters:
            by_id = {}
            numbers.append(offset)
            for block in chapter["blocks"]:
                for ref in block.get("questions", []):
                    by_id[ref["id"]] = all_items.get(ref["id"])
                    offset += 1
                if block["type"] == "词测" and len(block["entries"]) < block.get("count", 0):
                    gaps.append(f"{block['title']} {len(block['entries'])}/{block['count']} 词")
                if block["type"] != "题库" or "count" not in block:
                    continue
                if block.get("topic_gap"):
                    gaps.append(block["topic_gap"])
                gaps.extend(block.get("evidence_issues", []))
                coverage_gap |= bool(uncovered_points(block, [by_id[ref["id"]] for ref in block["questions"]
                                                               if by_id[ref["id"]]]))
                actual, unit = len(block["questions"]), "题"
                if block.get("passage_count"):
                    actual = len({q["passage_id"] for ref in block["questions"]
                                  if (q := by_id[ref["id"]]) and q.get("passage_id")})
                    unit = "篇"
                if actual < requested_count(block):
                    gaps.append(f"{block['title']} {actual}/{requested_count(block)} {unit}")
            displays.append(display_chapter(chapter, by_id, teacher=True))
    if gaps or coverage_gap or release_problems:
        with st.container(border=True, key=f"tutor_card_{key}_gaps"):
            st.markdown("**卷面缺口**")
            for gap in dict.fromkeys([*gaps, *release_problems]):
                st.write(gap)
            if revise and not material.get("exam_spec") and st.button(
                    "一键补足", key=key + "_fill_gaps", disabled=ai_disabled):
                revise("gaps")
    notes = list(dict.fromkeys(note for note in [*findings, *material["warnings"]] if note not in release_problems))
    if notes:
        with st.expander(f"卷面提示（{len(notes)} 项）"):
            for warning in notes:
                count_only = any(token in warning for token in ("：需要 ", "：计划 ")) and "，实际 " in warning
                if not (gaps and count_only):
                    st.caption(warning)
    reported = {issue for r in material["reviews"] for issue in r["issues"]}
    local_issues = [issue for issue in release_problems if issue not in reported]
    issues = len(reported) + len(local_issues)
    if material.get("confirmed_key_errors") and revise and st.button("修订已核实的答案键", key=key + "_repair_keys"):
        revise("keys")
    with st.expander(f"教学依据与审阅（{issues} 项）" if issues else "教学依据与审阅"):
        local_repairs = any(b.get("topic_gap") or b.get("evidence_issues") for c in chapters for b in c["blocks"])
        pending = (reported or local_repairs or material.get("quality_findings")
                   or material.get("repair_unresolved") or material.get("form_group_issues"))
        if revise and not material.get("exam_spec") and pending and st.button(
                "按审阅修改", type="primary", key=key + "_apply_review", disabled=ai_disabled):
            revise("review")
        for issue in local_issues:
            st.write("• " + issue)
        for r in material["reviews"]:
            if r["issues"]:
                st.markdown("**" + r["chapter"] + "**")
                for issue in r["issues"]:
                    st.write("• " + issue)
        if not issues:
            st.write("未发现待核对项。")
    with st.expander("题目与讲解", expanded=True):
        first = next((i for i, (_, blocks) in enumerate(displays) if blocks), 0)
        index = st.selectbox("章节", range(len(chapters)), index=first,
                             format_func=lambda n: f"{n+1}. {displays[n][0]}", key=key) if len(chapters) > 1 else 0
        show_answers = st.toggle("显示参考答案", key=key + "_answers")
        title, blocks = displays[index]
        preview_slots = [slot for slot in slots(material, all_items) if slot.chapter == index] if swap else []
        swaps_by_question = {slot.items[0]["id"]: slot for slot in preview_slots if slot.items}
        swaps_by_activity = {id(chapters[index]["blocks"][slot.block]): slot for slot in preview_slots if not slot.items}

        def slot_line(text, slot):
            if slot is None:
                st.text(text)
                return
            left, right = st.columns([5, 2], vertical_alignment="top")
            left.text(text)
            label = "换一篇" if slot.passage else "换一题"
            if right.button(label, key=f"{key}_swap_{slot.id}", disabled=swapping):
                swap(slot.id)

        if len(chapters) == 1 and blocks:
            st.markdown("### " + title)
        number = numbers[index]
        for b in blocks:
            if b["title"] != title or len(blocks) > 1:
                st.markdown("### " + b["title"])
            if b["type"] == "题库":
                direction = paper_text(b.get("student_direction", ""))
                if not direction and b.get("qtypes") == ["cloze"]:
                    direction = CLOZE_DIRECTION
                if direction:
                    st.write(direction)
                cloze_views = {}
                for pid, rows in groupby(enumerate(b["items"], number),
                                          key=lambda entry: entry[1] and entry[1]["passage_id"]):
                    if not pid:
                        continue
                    group = list(rows)
                    body, numbers_at = cloze_passage_view([item for _, item in group], group[0][0])
                    if body:
                        cloze_views[pid] = (body, numbers_at)
                previous = None
                reading_labels = {slot["passage_id"]: reading_slot_label(slot["passage_slot"])
                                  for slot in b.get("reading_slots", []) if slot["passage_id"] is not None}
                for no, q in enumerate(b["items"], number):
                    if q is None:
                        st.warning(f"第 {no} 题已变化，请重新生成。")
                        continue
                    if q["passage_id"] and previous != q["passage_id"]:
                        label = reading_labels.get(q["passage_id"])
                        slot = swaps_by_question.get(q["id"])
                        if slot or label:
                            slot_line(label or "阅读材料", slot)
                        if view := cloze_views.get(q["passage_id"]):
                            st.text(view[0])
                        else:
                            paragraphs, _ = split_passage_notes(q["passage_body"])
                            st.text("\n".join(paragraphs))
                    previous = q["passage_id"]
                    stem = "" if previous in cloze_views else _student_stem(q["stem"])[0]
                    if q["qtype"] == "reading" and q["passage_id"]:
                        stem = reading_student_stem(stem)
                    slot_line(f"{no}. {stem}", swaps_by_question.get(q["id"]) if not previous else None)
                    if q["options"]:
                        st.text("　".join(f"{l}. {o}" for l, o in zip("ABCDE", q["options"])))
                    if show_answers:
                        st.caption(" / ".join(q["answers"]) + "　" + paper_text(q["explanation"]))
                        if pending := q.get("word_bank_pending"):
                            st.caption("原稿候选待核词根：" + " / ".join(pending) + "。可在手工改题中核准本题。")
                number += len(b["items"])
            elif b["type"] == "词测":
                show_english = b["direction"] == "看英写中"
                st.text(b["direction"] + " · " + "、".join(
                    w["en" if show_english else "cn"] + ("　" + w["cn" if show_english else "en"] if show_answers else "")
                    for w in b["entries"]))
            elif b["type"] == "讲解":
                for g in b["guides"]:
                    for s in g["body"]["sections"]:
                        st.text(s["title"] + " · " + " ".join(s["rules"]))
            else:
                if instruction := paper_text(b["instruction"]):
                    slot_line(instruction, swaps_by_activity.get(id(b)))
                if show_answers and b["teacher"]:
                    st.caption(paper_text(b["teacher"]))


def _submit_free(db_path, params):
    if not load_settings(ROOT, db_path):
        raise ValueError("请在设置中配置 DeepSeek 后重新生成。")
    if not worker_alive(db_path):
        raise ValueError("后台尚未运行，请从 TutorOS 启动器打开后台后重新生成。")
    revision = bool(params.get("revision_action") and params.get("revises_job_id"))
    params = {k: v for k, v in params.items() if k not in ("_exam_requests", "_worker_job_id", "_exam_grades", "_exam_limit")}
    digest = sha256(encode(params).encode()).hexdigest()
    # A completed draft from before the release checks changed must not satisfy a new repair request.
    prefix = "free:"
    if revision:
        rules = sha256()
        for name in ("free_revision.py", "free_student_paper.py", "free_supply.py", "free_prep.py", "free_exam.py",
                     "free_form_constraints.py", "question_quality.py", "session_prep.py"):
            rules.update(Path(__file__).with_name(name).read_bytes())
        with connection(db_path) as conn:
            source = free_prep_version(conn, params["revises_job_id"])
        if not source or source["status"] != "done":
            raise ValueError("原稿已不可用，请从备课记录重新打开。")
        data = json.loads(source["result"])
        findings = encode([data["material"], data.get("quality_findings", [])])
        prefix = f"free:revision:{rules.hexdigest()}:{sha256(findings.encode()).hexdigest()}:"
    return enqueue(db_path, "free_prep", params, dedupe_key=prefix + digest, reuse_completed=revision)


def _submit_independent(db_path, params):
    new_params = {key: value for key, value in params.items()
                  if key not in ("revises_job_id", "revision_action", "revision_section")}
    return _submit_free(db_path, new_params)


def render_free_revision(db_path, pick, key, *, row=None, prep_revision=0, params=None, ai_disabled=False,
                         open_result=open_free_result):
    if row and (row["archived"] or row["status"] not in ("planned", "prepared")):
        return
    if params is None:
        with connection(db_path) as conn:
            snapshot = free_prep_version(conn, pick)
        if snapshot is None:
            return
        params = json.loads(snapshot["params"])
    with st.popover("修改这份要求", key=key + "_change_request", type="tertiary"):
        brief = st.text_area("教学要求", value=params["brief"], max_chars=6000, key=key + "_revise_brief")
        anchor = dict(params.get("anchor", {}))
        if row is None and type(anchor.get("分钟")) is int and 1 <= anchor["分钟"] <= 480:
            anchor["分钟"] = st.number_input("课时（分钟）", min_value=1, max_value=480,
                                              value=anchor["分钟"], key=key + "_revise_minutes")
        with st.expander("指定词汇"):
            words = word_picker(key + "_revise_words", default=params.get("words", []))
        if st.button("生成修订稿", type="primary", key=key + "_revise", disabled=ai_disabled or not brief.strip()):
            revised = {**params, "brief": brief.strip(), "words": words, "revises_job_id": pick}
            revised.pop("revision_action", None)
            if "anchor" in params:
                revised["anchor"] = anchor
            if row:
                revised.update(session_revision=row["revision"], prep_revision=prep_revision, students=row["student_ids"])
                from tutoros.sessions import course_anchor
                revised["anchor"] = {**revised.get("anchor", {}), **course_anchor(row)}
            try:
                job = _submit_free(db_path, revised)
            except (ValueError, LLMError) as exc:
                st.error(str(exc))
            else:
                open_result(job, next(iter(revised.get("students", [])), None), stay_on_page=True)
                st.rerun()


def render_free(db_path, entry, *, anchor=None, row=None, prep_revision=0, students=(), adopted=None, scope_error=None,
                default_brief="", scope_only=False, open_submitted=False, result_slot=None):
    independent = entry == "independent"
    if students and not row:
        entry += "_students_" + "_".join(str(s) for s in sorted(students))
    key = "free_independent" if open_submitted and st.session_state.get("page") == "智能备课" else "free_" + entry
    if scope_error:
        st.info(scope_error)
    scoped = bool(anchor and (anchor.get("单元编号") or anchor.get("模块")))
    if scope_only:
        brief = "按本课已选的教学范围备课。"
    else:
        brief = st.text_area("还想加哪些练习？" if scoped else "这次想怎么上、怎么练？", value=default_brief,
                             key=key + "_brief", max_chars=6000,
                             help="可打字，也可用 Windows 的 Win + H 口述。只填写教学要求。",
                             placeholder="例如：一般过去时和过去进行时，各出十道填空。")
    words = []
    if independent or not scope_only:
        with st.container(horizontal=True, gap="xsmall", key=f"prep_props_{key}"):
            if independent:
                saved_minutes = st.session_state.get(key + "_minutes")
                with st.popover(f"{saved_minutes} 分钟" if saved_minutes else "课时（可选）",
                                key=key + "_property_minutes"):
                    minutes = st.number_input("本份讲义用时（分钟，可选）", min_value=1, max_value=480,
                                              value=None, key=key + "_minutes")
                if minutes is not None:
                    anchor = {**(anchor or {}), "分钟": minutes}
            if not scope_only:
                with st.popover("指定词汇", key=key + "_property_words"):
                    words = word_picker(key + "_words")
    label = "生成备课" if open_submitted else ("生成本课备课" if scope_only else "生成自由备课")
    if st.button(label, type="primary", key=key + "_generate",
                 disabled=bool(scope_error) or (not open_submitted and not brief.strip())):
        try:
            if not brief.strip():
                raise ValueError("请填写这节自由课的要求。")
            params = {"entry": entry, "brief": brief.strip(), "anchor": anchor or {}, "words": words,
                      "students": list(students), "session_id": row["id"] if row else None}
            if scope_only:
                params["scope_only"] = True
            if row:
                params.update(session_revision=row["revision"], prep_revision=prep_revision)
            job_id = _submit_free(db_path, params)
            if result_slot:
                st.session_state[result_slot] = job_id
                st.rerun()
            if open_submitted:
                open_free_result(job_id, next(iter(students), None), stay_on_page=True)
                st.rerun()
            st.session_state[key + "_pick"] = job_id
        except (ValueError, LLMError) as exc:
            st.error(str(exc))
    if open_submitted:
        return
    with connection(db_path) as conn:
        rows = conn.execute("""SELECT id,status,progress,error,json_extract(NULLIF(result,''),'$.summary') AS title,
            json_extract(params,'$.brief') AS brief,
            json_extract(NULLIF(result,''),'$.material.exam_repair_failures[0].target') AS repair_failed
            FROM jobs WHERE kind='free_prep' AND json_extract(params,'$.archived_at') IS NULL AND
            (json_extract(params,'$.entry')=? OR (?='independent' AND json_extract(params,'$.session_id') IS NULL
             AND coalesce(json_array_length(params,'$.students'),0)=0))
            ORDER BY id DESC""", (entry, entry)).fetchall()
    if not rows:
        return
    labels = {r["id"]: f"#{r['id']}　{r['title'] or r['brief'][:40]} · "
              + ("补题未完成" if r["repair_failed"] else STATUS[r["status"]]) for r in rows}
    if st.session_state.get(key + "_pick") not in labels:
        st.session_state.pop(key + "_pick", None)
    pick = st.selectbox("自由备课记录", list(labels), format_func=labels.get, key=key + "_pick")
    job = next(r for r in rows if r["id"] == pick)
    if job["status"] in ("queued", "running"):
        _progress(db_path, pick)
        return
    if job["status"] != "done":
        st.warning(job["error"] or STATUS[job["status"]])
        return
    if row and pick == adopted:
        return
    render_free_result(db_path, pick, key, row=row, prep_revision=prep_revision)


from tutoros.saved_material import checked_material


def _manual_edit(db_path, job_id, material, expected_result, key, row, prep_revision, student_id, revise, *,
                 ai_disabled=False, open_result=open_free_result):
    from tutoros.free_revision import _revision_items, publish_paper_question, save_manual_revision

    slots = {}
    number = 0
    for ci, chapter in enumerate(material["chapters"]):
        for bi, block in enumerate(chapter["blocks"]):
            if block["type"] != "题库":
                continue
            for slot, ref in enumerate(block["questions"]):
                number += 1
                slots[ci, bi, slot] = f"第 {number} 题 · {block['title']}"
            if (len(block["questions"]) < block.get("count", 0) and not block.get("passage_count")
                    and set(block.get("qtypes", [])) & {"choice", "fill"}):
                slots[ci, bi, len(block["questions"])] = f"补一道题 · {block['title']}"
    if not slots:
        return
    with st.popover("手工改题／补题", key=key + "_edit", type="tertiary"):
        ci, bi, slot = st.selectbox("手工修订位置", list(slots), format_func=slots.get, key=key + "_slot")
        block = material["chapters"][ci]["blocks"][bi]
        prefix = f"{key}_{ci}_{bi}_{slot}"
        if slot == len(block["questions"]):
            types = [t for t in block["qtypes"] if t in ("choice", "fill")]
            if not types:
                st.caption("本板块请按原篇补题。")
                return
            names = {"choice": "选择", "fill": "填空", "task": "简答", "writing": "写作"}
            qtype = st.selectbox("补题题型", types, format_func=names.get, key=prefix + "_type")
            q = {"qtype": qtype, "stem": "", "options": [], "answers": [], "explanation": ""}
        else:
            with connection(db_path) as conn:
                try:
                    items = _revision_items(conn, material)
                except ValueError:
                    items = {q["id"]: q for q in read_available_items(conn, block["questions"])}
            q = items.get(block["questions"][slot]["id"])
            if not q:
                st.caption("该题原版本已不可用，请从退回记录修订。")
                return
            if body := q.get("passage_body"):
                st.text(body)
            if (not body and q["qtype"] in ("choice", "fill")
                    and (q.get("verify_info") or {}).get("origin") == "paper_candidate"
                    and st.button("确认此题入库", key=prefix + "_publish")):
                try:
                    published = publish_paper_question(db_path, job_id, q["id"])
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.success(f"已确认入库，题号 #{published}。")
            if uses_word_bank(block):
                st.caption("以下保留原稿候选。请按整篇每词限用一次核准本题答案及解析，保存后的这份教师键优先。")
        with st.form(prefix + "_form"):
            stem = st.text_area("题干", q["stem"], key=prefix + "_stem")
            options = st.text_area("选项（每行一项）", "\n".join(q["options"]), key=prefix + "_options") if (
                q["qtype"] in ("choice", "reading", "cloze") or q["options"]) else ""
            answers = st.text_area("答案（每行一项）", "\n".join(q["answers"]), key=prefix + "_answers")
            root = None
            if uses_word_bank(block):
                root = st.selectbox("核准本题词框原词", bank_words(q["passage_body"]), index=None,
                                    placeholder="需要指定词根时选择", key=prefix + "_root")
            explanation = st.text_area("教师解析", q["explanation"], key=prefix + "_explanation")
            submit = st.form_submit_button("保存手工修订稿")
        if submit:
            values = {"qtype": q["qtype"], "stem": stem, "options": [s.strip() for s in options.splitlines() if s.strip()],
                      "answers": [s.strip() for s in answers.splitlines() if s.strip()], "explanation": explanation}
            if root:
                values["word_bank_root"] = root
            try:
                child = save_manual_revision(db_path, job_id, expected_result=expected_result, chapter_index=ci,
                    block_index=bi, slot=slot, values=values, session_revision=row["revision"] if row else None,
                    prep_revision=prep_revision)
            except ValueError as exc:
                st.error(str(exc))
            else:
                open_result(child, student_id, stay_on_page=True)
                st.rerun()


def _report_item(db_path, job_id, material, key):
    from tutoros.question_quality import record_finding, record_reading_teacher_issue

    refs = [r for c in material["chapters"] for b in c["blocks"] for r in b.get("questions", [])]
    if not refs:
        return
    with st.expander("退回卷中题目"):
        number = st.selectbox("卷面题号", range(1, len(refs) + 1), key=key + "_item")
        ref = refs[number - 1]
        with connection(db_path) as conn:
            question = next((q for q in read_available_items(conn, refs) if q["id"] == ref["id"]), None)
            if not question:
                raw = read_question(conn, ref["id"])
                if raw and not raw["archived"] and raw["revision"] == ref["revision"]:
                    question = paper_question_view(raw, ref)
        if not question:
            st.caption("题库已更新这道题，请查看该卷的退回记录。")
            return
        st.write(question["stem"])
        options = question["options"]
        if options:
            st.write("　".join(f"{chr(65 + i)}. {option}" for i, option in enumerate(options)))
        modes = ["单题有合理异答", "同卷题目互相提示"]
        if question["qtype"] == "reading" and question.get("passage_body"):
            modes.append("教师解析或举证评分有误")
            modes.append("阅读选项与原文不符")
        if question["qtype"] == "cloze" and question.get("passage_body"):
            modes.append("修订指定干扰项")
        scope = st.selectbox("影响范围", modes, key=key + "_scope_" + str(number))
        option = (st.selectbox("须修订的选项", range(len(options)), format_func=lambda i: chr(65+i),
                               key=key + "_option_" + str(number)) if scope in ("阅读选项与原文不符", "修订指定干扰项") else None)
        teacher_issue = scope == "教师解析或举证评分有误" or option is not None
        if teacher_issue:
            st.write(question["explanation"])
        with st.form(key + "_finding_form_" + str(number)):
            alternative = ("" if teacher_issue else
                           st.text_input("可成立的另一答案或同卷泄露的答案（填答案文字）"))
            evidence = st.text_area("原文或教师解析引文" if teacher_issue else "题面依据（粘贴题干、选项或语篇原文）")
            reason = st.text_input("退回原因")
            submit = st.form_submit_button("确认退回")
        if submit:
            try:
                if teacher_issue:
                    record_reading_teacher_issue(db_path, job_id, ref["id"], expected_revision=ref["revision"],
                                                 evidence=evidence, reason=reason, option=option)
                else:
                    record_finding(db_path, ref["id"], expected_revision=ref["revision"],
                                   scope="question" if scope.startswith("单题") else "combination",
                                   alternative=alternative, evidence=evidence, reason=reason, job_id=job_id)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()


def render_free_result(db_path, pick, key, *, row=None, prep_revision=0, adopted=False, result_slot=None,
                       historical=False, show_budget=True):
    def open_result(job_id, student_id=None, *, stay_on_page=True):
        if result_slot:
            st.session_state[result_slot] = job_id
        else:
            open_free_result(job_id, student_id, stay_on_page=stay_on_page)

    with connection(db_path) as conn:
        result = free_prep_version(conn, pick)
        if not result:
            st.error("没有找到这份自由备课。")
            return
        params = json.loads(result["params"])
        swap_task = last_swap(conn, pick, session_id=row["id"] if row else params.get("session_id"))
        latest_child = conn.execute("""SELECT id FROM jobs WHERE kind='free_prep'
            AND json_extract(params,'$.revises_job_id')=? AND json_extract(params,'$.archived_at') IS NULL
            AND status IN ('queued','running','done') ORDER BY id DESC LIMIT 1""", (pick,)).fetchone()
        people = [s for sid in params.get("students", []) if (s := conn.execute(
            "SELECT id,name FROM students WHERE id=?", (sid,)).fetchone())]
    parent = result["parent_id"]
    student_id = people[0]["id"] if people else None
    swap_wait_key = f"{key}_{pick}_swap_wait"
    if (swap_task and swap_task["id"] == st.session_state.get(swap_wait_key)
            and swap_task["status"] not in ("queued", "running")):
        st.session_state.pop(swap_wait_key, None)
        if swap_task["status"] == "done":
            child = json.loads(swap_task["result"])["child_id"]
            if adopted and row:
                # The active course prep now points to the child; refresh that course directly.
                st.rerun()
            st.session_state["notice"] = f"已换题，当前为修订稿 #{child}。"
            open_result(child, student_id, stay_on_page=True)
            st.rerun()
    if row is None and (session_id := params.get("session_id")):
        from tutoros.session_prep import get_prep

        row = get_session(db_path, session_id)
        current = get_prep(db_path, session_id)
        if current and current["blocks"].get("job_id") == pick:
            _open_session(session_id)
            st.rerun()
        prep_revision = current["revision"] if current else 0
    if row and not adopted:
        historical = historical or row["archived"] or (
            params.get("session_revision"), params.get("prep_revision")
        ) != (row["revision"], prep_revision)
    if result["status"] != "done":
        st.subheader("生成失败" if result["status"] == "failed" else "修订稿" if parent else "自由备课")
        if parent:
            st.caption(version_label(result))
            if result["parent_visible"]:
                st.button(f"查看原稿 #{parent}", key=key + "_parent", on_click=open_result,
                          args=(parent, student_id), kwargs={"stay_on_page": True})
        if result["status"] in ("queued", "running"):
            if result["status"] == "queued" and st.button("取消备课", key=key + "_cancel", type="tertiary"):
                cancel(db_path, pick)
                st.rerun()
            _progress(db_path, pick)
        else:
            st.warning(result["error"] or STATUS[result["status"]])
            if result["status"] in ("failed", "cancelled") and not historical:
                st.write(params.get("brief", ""))
                if st.button("按原要求重新生成", key=key + "_retry"):
                    try:
                        job = _submit_independent(db_path, params)
                    except (ValueError, LLMError) as exc:
                        st.error(str(exc))
                    else:
                        open_result(job, student_id, stay_on_page=True)
                        st.rerun()
        return
    data = json.loads(result["result"])
    material = checked_material(db_path, data, params)
    st.subheader(material["title"])
    if material.get("student_changes"):
        st.caption("本次修订涉及：" + "；".join(material["student_changes"]))
    if material.get("teacher_changes"):
        numbers = "、".join(map(str, material["teacher_changes"]))
        st.caption(f"教师版已修订第 {numbers} 题的答案或解析。")
    if repairs := material.get("local_repairs"):
        refs = [ref for chapter in material["chapters"] for block in chapter["blocks"]
                for ref in block.get("questions", [])]
        positions = {ref["id"]: i for i, ref in enumerate(refs, 1)}
        with st.expander("查看局部返修"):
            for repair in repairs:
                if repair["id"] not in positions:
                    continue
                st.write(f"第 {positions[repair['id']]} 题 · 本卷局部修订")
                before, after = repair["before"], repair["after"]
                if "options" in after:
                    for old, new in zip(before["options"], after["options"]):
                        if old != new:
                            st.write(f"原选项 {old} → 新选项 {new}")
                elif "passage_body" in after:
                    st.write("本空的共享语篇已修订。")
    blocked = bool(material.get("current_release_error"))
    swapping = bool(swap_task and swap_task["status"] in ("queued", "running"))
    failures = material.get("exam_repair_failures", [])
    status = ("历史稿" if historical or result["replacement_id"] else "缺口待补" if blocked else
              "可下载" if data.get("confirmed_at") or adopted and row["status"] != "planned" else "待确认")
    budget = ExamBudget(db_path, pick)
    ai_disabled = budget.remaining() <= 0
    usage = f"本卷模型请求 {budget.used}/{budget.limit} 次" if show_budget and budget.used is not None else ""
    st.caption(" · ".join(filter(None, ("、".join(p["name"] for p in people), version_label(result), status, usage))))
    for failure in failures:
        counts = (f"消耗 {failure['used']} 次，新增 0 题，剩余 {failure['remaining']} 次额度"
                  if failure["remaining"] is not None else "新增 0 题")
        st.warning(f"{failure['target']}未补成（{counts}）。")
    if blocked:
        st.error(material["current_release_error"])
    download_area = st.container() if status == "可下载" and not swapping else None
    if swapping:
        _progress(db_path, swap_task["id"])
    elif swap_task and swap_task["status"] in ("failed", "interrupted"):
        st.warning(SWAP_FAILURE)
    if params.get("revision_action") == "slot_swap":
        st.success(f"换题完成 · 修订稿 #{pick}")
    linked = result["replacement_id"] or (parent if result["parent_visible"] else None)
    if linked:
        label = "查看已采用的修订稿" if result["replacement_id"] else "查看原稿"
        st.button(f"{label} #{linked}", key=key + "_linked_" + str(pick), on_click=open_result,
                  args=(linked, student_id), kwargs={"stay_on_page": True})
    if latest_child and latest_child["id"] != linked:
        latest_id = latest_child["id"]
        st.button(f"打开已有修订稿 #{latest_id}", key=f"{key}_child_{latest_id}",
                  on_click=open_result, args=(latest_id, student_id), kwargs={"stay_on_page": True})
    can_revise = not historical and not result["replacement_id"] and (
        row is None or not row["archived"] and row["status"] in ("planned", "prepared"))
    if can_revise and ai_disabled and not swapping:
        reason = "本卷 AI 额度已用完" if budget.used is not None else "旧卷缺少完整的模型用量记录"
        st.info(f"{reason}。仍可换题、手动编辑，或新建独立任务。")
        if st.button("新建独立任务", key=key + "_new_root"):
            try:
                job = _submit_independent(db_path, params)
            except (ValueError, LLMError) as exc:
                st.error(str(exc))
            else:
                open_result(job, student_id, stay_on_page=True)
                st.rerun()
    if can_revise and not swapping and not params.get("scope_only"):
        render_free_revision(db_path, pick, f"{key}_{pick}", row=row, prep_revision=prep_revision, params=params,
                             ai_disabled=ai_disabled, open_result=open_result)
    time = params.get("anchor", {})
    if row:
        time = {"日期": row["session_date"], "分钟": row["duration_minutes"]}
    def build(name, audiences=("student", "teacher"), *, draft=False):
        return standalone_files(db_path, material, name=name, date=time.get("日期", ""),
                                minutes=time.get("分钟"), audiences=audiences, draft=draft)

    if blocked:
        errors = material["release_errors"]
        for index, person in enumerate(people or [{"name": ""}]):
            name = person["name"]
            for audience, label in (("student", "学生卷"), ("teacher", "教师版")):
                draft = audience in errors
                if draft and audience == "student":
                    continue
                if draft:
                    label = "教师工作稿"
                try:
                    content = build(name, (audience,), draft=draft)[audience]
                except ValueError as exc:
                    st.caption(f"{label}暂时无法生成。{exc}")
                    continue
                suffix = f" · {name}" if name else ""
                st.download_button(f"下载{label} (#{pick}){suffix}", content, f"{material['title']}-稿{pick}-{label}.docx",
                                   key=f"{key}_{pick}_{index}_{audience}_partial", on_click="ignore")


    def docx_preview():
        names = {p["id"]: p["name"] for p in people}
        selected = st.selectbox("预览对象", list(names), format_func=names.get,
                                key=key + "_preview_person") if len(people) > 1 else next(iter(names), None)
        name = names.get(selected, "")
        return build(name, ("student", "teacher_quick"))
    if not blocked and not adopted and not swapping:
        render_document_preview(docx_preview, f"{key}_{pick}_pages", teacher_label=TEACHER_QUICK_LABEL)
    def revise(action, section=None):
        revised = {**params, "revises_job_id": pick, "revision_action": action}
        if section:
            revised["revision_section"] = section
        if row:
            revised.update(session_revision=row["revision"], prep_revision=prep_revision, students=row["student_ids"])
        try:
            if action != "keys" and ExamBudget(db_path, pick).remaining() <= 0:
                raise ValueError("本卷 AI 额度已用完，可手动编辑题目或新建独立任务。")
            job = _submit_free(db_path, revised)
        except (ValueError, LLMError) as exc:
            st.error(str(exc))
        else:
            open_result(job, student_id, stay_on_page=True)
            st.rerun()

    if can_revise and not swapping:
        _manual_edit(db_path, pick, material, result["result"], f"{key}_{pick}_manual", row, prep_revision, student_id, revise,
                     ai_disabled=ai_disabled, open_result=open_result)
        _report_item(db_path, pick, material, key + "_quality_" + str(pick))
    def swap(slot_id):
        if not worker_alive(db_path):
            st.warning("后台暂未就绪，已保留原题。")
            return
        try:
            task = queue_swap(db_path, pick, slot_id, result["result"], session_id=row["id"] if row else None)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state[swap_wait_key] = task
            st.rerun()

    preview(material, db_path, key + "_chapter_" + str(pick), heading=False,
            revise=revise if can_revise and not swapping else None, ai_disabled=ai_disabled,
            swap=swap if can_revise and not blocked else None, swapping=swapping)
    if swapping:
        return False
    if historical:
        return
    if adopted:
        return not blocked
    if row:
        if result["replacement_id"]:
            return
        if st.button("采用为本课备课", key=key + "_adopt", disabled=blocked):
            try:
                adopt_free_prep(db_path, row["id"], pick, session_revision=row["revision"], prep_revision=prep_revision)
            except ValueError as exc:
                st.error(str(exc))
            else:
                if result_slot:
                    st.session_state.pop(result_slot, None)
                else:
                    _open_session(row["id"])
                st.rerun()
    else:
        cache = key + "_word_" + str(pick)
        fingerprint = sha256(encode(material).encode()).hexdigest()
        if st.session_state.get(cache + "_version") != fingerprint:
            st.session_state.pop(cache, None)
            st.session_state[cache + "_version"] = fingerprint
        confirmed = data.get("confirmed_at")
        label = "生成 Word" if confirmed or result["replacement_id"] else "确认并生成 Word"
        build_downloads = bool(confirmed and not result["replacement_id"] and not blocked)
        if (blocked or cache not in st.session_state) and not build_downloads:
            build_downloads = st.button(label, key=cache + "_go", type="primary", disabled=blocked)
        if build_downloads and cache not in st.session_state:
            try:
                if len(people) != len(params.get("students", [])):
                    raise ValueError("原备课的学生档案已变化，请重新选择后生成。")
                files = []
                for person in people or [{"name": ""}]:
                    per_person = {}
                    for audience, _ in DOWNLOAD_EDITIONS:
                        try:
                            per_person.update(build(person["name"], (audience,)))
                        except ValueError as exc:
                            st.error(str(exc))
                    files.append((person["name"], per_person))
                complete = all(len(pair[1]) == len(DOWNLOAD_EDITIONS) for pair in files)
                if complete and not confirmed and not result["replacement_id"]:
                    with connection(db_path) as conn:
                        changed = conn.execute("""UPDATE jobs SET result=json_set(result,'$.confirmed_at',?)
                                        WHERE id=? AND kind='free_prep' AND status='done'
                                        AND json_extract(params,'$.archived_at') IS NULL
                                        AND json_extract(result,'$.confirmed_at') IS NULL
                                        AND result=?""", (timestamp(), pick, result["result"])).rowcount
                        if not changed:
                            raise ValueError("这份备课的状态已变化，请重新打开。")
                st.session_state[cache] = files
            except ValueError as exc:
                st.session_state.pop(cache, None)
                st.error(str(exc))
            else:
                if complete and not confirmed and not result["replacement_id"]:
                    st.rerun()
        if blocked:
            return
        for index, (name, files) in enumerate(st.session_state.get(cache, [])):
            if not files:
                continue
            with download_area if download_area is not None else st.container():
                if name:
                    st.write(name + (f" · #{people[index]['id']}" if len(people) > 1 else ""))
                columns = st.columns(len(files))
                for column, (audience, data) in zip(columns, files.items()):
                    title = dict(DOWNLOAD_EDITIONS)[audience]
                    stem = material["title"]
                    column.download_button(f"下载{title} (#{pick})", data, f"{stem}-稿{pick}-{title}.docx",
                                           key=f"{cache}_{index}_{audience}", type="primary" if audience == "student" else "secondary",
                                           mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document", on_click="ignore")


def _open_session(session_id):
    from tutoros.course_prep_ui import open_course_workspace

    open_course_workspace(session_id=session_id)


def render_document_preview(build, key, *, teacher_label="教师版"):
    if not st.toggle("预览 Word 版式", key=key + "_show"):
        return
    audience = st.radio("版本", ("学生卷", teacher_label), horizontal=True, key=key + "_version")
    try:
        files = build()
        teacher_key = "teacher_quick" if "teacher_quick" in files and teacher_label == TEACHER_QUICK_LABEL else "teacher"
        show_word_preview(files["student" if audience == "学生卷" else teacher_key], key + audience, audience + ".docx")
    except ValueError as exc:
        st.warning(str(exc))
