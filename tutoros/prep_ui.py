"""三步本机备课工作台。外部模型由老师自行粘贴，无自动发送。"""
from datetime import date
import json
from pathlib import Path
from random import sample
import sqlite3
from uuid import uuid4

import streamlit as st

from tutoros.autoprep import AutoPrepError, revise_with_review, run_auto_prep
from tutoros.course_prep_ui import english_students, render_scheduled_config, return_from_workspace, scope_fields, student_options
from tutoros.free_prep_ui import render_document_preview, render_free, render_free_result, word_picker
from tutoros.session_prep_ui import render_session_prep
from tutoros.prep_layout import prep_columns, prep_context, prep_result_empty
from tutoros.docx_export import export_docx
from tutoros.llm import DeepSeekClient, LLMError, load_settings
from tutoros.plan_view import render_readable, render_review
from tutoros.prep import display_aliases, replace_text
from tutoros.teaching_methods import skill_prompt, stage_context
from tutoros.lessons import get_lesson, list_lessons
from tutoros.sessions import course_scope, get_session, validate_course_plan
from tutoros.prep import (build_prep_context, generate_prep_prompt, get_lesson_plan,
                         list_lesson_plans, parse_and_restore_plan, save_lesson_plan, set_plan_archived, requires_knowledge_guide)
from tutoros.syllabus import (SYLLABUS_NOTICE, TARGET_KINDS, GRAMMAR_TOPICS, READING_TOPICS,
                              list_grade_books, list_units, specialty_target)
from tutoros.vocabulary import (load_unit_vocabulary, select_vocabulary, parse_custom_vocabulary,
                                vocabulary_from_metadata, validate_selection, normalized_word, SOURCE_LABELS)

ERRORS = (ValueError, LookupError, sqlite3.Error, OSError)
STATUS = {"draft":"草稿","ready":"待授课","completed":"已授课"}
ROOT = Path(__file__).resolve().parents[1]


def usage_log_path(db_path):
    return Path(db_path).parent / "llm_usage.jsonl"


def get_client(db_path):
    """未配置密钥返回 None；配置文件写错时抛 LLMError。"""
    settings = load_settings(ROOT, db_path)
    return DeepSeekClient(settings, usage_log_path(db_path)) if settings else None


def open_prep(student_id=None, plan=None):
    st.session_state["prep_editor"] = {"student_id":student_id,"plan":plan,"token":uuid4().hex,
                                       "prefix":"prep_"+uuid4().hex}


def close_prep():
    editor = st.session_state.pop("prep_editor",None)
    if editor:
        for key in list(st.session_state):
            if key.startswith(editor["prefix"]):
                del st.session_state[key]


def close_prep_view():
    st.session_state.pop("prep_view_id", None)
    student = st.session_state.pop("prep_detail_student", None)
    if origin := st.session_state.pop("prep_detail_origin", None):
        st.session_state["page_requested"] = origin
        if origin == "学生档案" and student:
            st.session_state["selected_student"] = student
            st.session_state[f"student_section_{student}"] = "计划"
            st.session_state["student_mobile_detail"] = True


def render_dashboard(plan):
    if not plan["plan_body"]:
        st.caption("草稿 · 未生成讲义")
        return
    tab, handout = st.tabs(["教师授课看板","讲义预览与下载"])
    with tab:
        dashboard = plan["display_body"]["teacher_dashboard"]
        st.markdown(dashboard["stage_diagnosis"])
        for phase in dashboard["time_allocation"]:
            st.subheader(f"{phase['phase']} · {phase['minutes']}分钟")
            st.markdown(phase["script_and_tips"])
        st.markdown("**语法突破**")
        st.markdown(dashboard["grammar_breakthrough"])
        for name,tips in dashboard["individual_tips"].items():
            st.markdown("**"+name+"**")
            st.write(tips)
    with handout:
        vocabulary = vocabulary_from_metadata(plan["syllabus_unit"])
        if vocabulary:
            st.caption(f"本课已绑定 {len(vocabulary['words'])} 个词条；导出前会再次核对主词表。")
        else:
            st.warning("这个旧包或专项包没有绑定词表，不能据此认定词汇来自课本附录。教材同步课请重新生成并绑定词表。")
        render_document_preview(lambda: {a: export_docx(plan, a) for a in ("student", "teacher")},
                                f"saved_plan_{plan['id']}")
        with st.expander("题目与答案"):
            render_readable(plan["display_body"])
        st.caption("优先打印独立学生卷。合订版答案另起一页但可能有多页，不能只排除最后一页。")
        if plan["status"] != "draft":
            for audience,label in (("student","下载学生卷 Word"),("teacher","下载教师答案 Word"),("combined","下载合订版 Word")):
                st.download_button(f"{label} (备课包 #{plan['id']})",export_docx(plan,audience),f"TutorOS-{plan['id']}-{audience}.docx",
                                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                   key=f"download_{plan['id']}_{audience}")



def remember_target(field, widget_key):
    st.session_state["prep_editor"].setdefault("target_draft", {})[field] = st.session_state[widget_key]


def render_prep_target(editor, stored):
    """独立于教材的专项入口；草稿放在控件外，切换目标时可恢复。"""
    draft = editor.setdefault("target_draft", {})
    prefix = editor["prefix"]
    def args(field, initial):
        draft.setdefault(field, initial)
        widget_key = prefix + "_" + field
        return {"key": widget_key, "on_change": remember_target, "args": (field, widget_key)}
    def select(label, field, options, initial, formatter=str):
        opts = args(field, initial)
        value = st.selectbox(label, options, index=options.index(draft[field]) if draft[field] in options else 0,
                             format_func=formatter, **opts)
        draft[field] = value
        return value
    def text(label, field, initial=""):
        opts = args(field, initial)
        value = st.text_input(label, value=draft[field], max_chars=300, **opts)
        draft[field] = value
        return value
    stored_unit = stored.get("unit", {})
    kind = select("备课目标", "target_kind", list(TARGET_KINDS), stored_unit.get("target_kind", "unit"), TARGET_KINDS.get)
    if kind != "unit":
        options = list(GRAMMAR_TOPICS if kind == "grammar" else READING_TOPICS)
        initial = stored_unit.get("topic_options", []) if stored_unit.get("target_kind") == kind else []
        field = kind + "_topics"
        opts = args(field, initial)
        topics = st.multiselect("选择语法知识点" if kind == "grammar" else "选择阅读技巧", options,
                                default=draft[field], max_selections=3, placeholder="点击选择，可选1～3项", **opts)
        draft[field] = topics
        custom = text("自定义专项内容 *", kind + "_custom", stored_unit.get("custom_topic", "")) if "其他（自行填写）" in topics else ""
        try:
            return None, specialty_target(kind, topics, custom), None
        except ValueError as exc:
            # 未选专项时仍能显示完整工作台，生成时才给出填写提示。
            return None, {"target_kind": kind}, str(exc)
    books = list_grade_books()
    book = select("年级 / 教材册别", "book", books, stored.get("book", books[0]))
    units = list_units(book)
    codes = [unit["unit_code"] for unit in units]
    saved_code = stored_unit.get("unit_code") if stored.get("book") == book else None
    code = select("教材单元", "unit_" + book, codes, saved_code or codes[0],
                  lambda value: next(unit["title"] for unit in units if unit["unit_code"] == value))
    # 旧包沿用保存时的锚点快照，不因目录更新悄悄更换历史配置。
    unit = dict(stored_unit if code == saved_code else next(unit for unit in units if unit["unit_code"] == code))
    with st.expander("目录来源"):
        st.write(unit.get("source", "旧备课包保存的教材配置"))
    if code.endswith("CUSTOM"):
        unit["title"] = text("实际单元标题 *", "title_" + book, stored_unit.get("title", "") if code == saved_code else "")
        unit["grammar_focus"] = text("指定语法或主题（可选）", "grammar_" + book,
                                     stored_unit.get("grammar_focus", "") if code == saved_code else "")
    return book, unit, None


def remember_vocabulary(identity, field, widget_key):
    st.session_state["prep_editor"]["vocab_drafts"][identity][field] = st.session_state[widget_key]


def render_vocabulary(editor, stored, book, unit):
    kind = unit.get("target_kind", "unit")
    code = unit.get("unit_code", "SPECIAL-" + kind.upper())
    identity = (book or "专项配套词表") + "_" + code
    drafts = editor.setdefault("vocab_drafts", {})
    if identity not in drafts:
        saved = stored.get("vocabulary")
        if not saved or (saved.get("book"), saved.get("unit_code")) != (book or "专项配套词表", code):
            saved = None
        library = load_unit_vocabulary(book, code)
        extras = []
        if saved and saved["verification"] != "teacher_supplied" and library:
            # 重新打开旧包时下拉仍提供本单元全部词，原选词保持勾选；词库外的追加词放回追加框。
            available = {normalized_word(w["en"]): w["en"] for w in library["words"]}
            selected = [available[normalized_word(w["en"])] for w in saved["words"] if normalized_word(w["en"]) in available]
            writes = {normalized_word(w["en"]) for w in saved.get("writing_words", [])}
            extras = [w for w in saved["words"] if normalized_word(w["en"]) not in available and normalized_word(w["en"]) not in writes]
            record = library
        else:
            record = saved or library
            selected = [w["en"] for w in record["words"]] if saved else ([w["en"] for w in record["words"][:15]] if record else [])
        drafts[identity] = {"record": record, "custom": bool(saved and saved["verification"] == "teacher_supplied"),
                            "enabled": bool(saved), "selected": selected,
                            "extra": "\n".join(w["en"] + " | " + w["cn"] for w in extras),
                            "writing": saved.get("writing_words", []) if saved else [],
                            "text": "\n".join(w["en"] + " | " + w["cn"] for w in saved["words"]
                                              if w not in [{"en": a["en"], "cn": a["cn"]} for a in saved.get("writing_words", [])]) if saved else ""}
    draft = drafts[identity]
    def args(field):
        widget_key = editor["prefix"] + "_vocab_" + identity + "_" + field
        return {"key": widget_key, "on_change": remember_vocabulary, "args": (identity, field, widget_key)}
    if kind != "unit":
        enabled = st.checkbox("指定专项配套词表（可选）", value=draft["enabled"], **args("enabled"))
        if not enabled:
            st.caption("专项未指定词表时，模型可选择配套词，不称作课内词。")
            return None, None
    record = draft["record"]
    with st.expander("从自由词库选词"):
        writing = word_picker(editor["prefix"] + "_writing_" + identity, default=draft["writing"])
        draft["writing"] = writing
    def with_writing(selection):
        if not writing:
            return selection
        selected = dict(selection)
        selected["words"] = list(selected["words"])
        spellings = {normalized_word(w["en"]) for w in selected["words"]}
        added = []
        for w in writing:
            spelling = normalized_word(w["en"])
            if spelling not in spellings:
                selected["words"].append({"en": w["en"], "cn": w["cn"]})
                spellings.add(spelling)
                added.append(w)
        if len(added) != len(writing):
            st.caption(f"本课沿用已选释义，合并了 {len(writing) - len(added)} 个拼写相同的词。")
        selected["writing_words"] = added
        if added:
            selected["source"] += "；课外自由词：" + "、".join(w["en"] for w in added)
        return validate_selection(selected)
    is_library = record and record["verification"] != "teacher_supplied"
    custom = True
    if is_library:
        st.caption(f"{SOURCE_LABELS[record['verification']]} · {book} · {code} · {len(record['words'])}词（历史包使用保存时快照）")
        if record["verification"] != "appendix_transcribed":
            st.warning(record.get("notice", "参考词表，请核对手中教材。"))
        custom = st.checkbox("本次改用老师指定词表", value=draft["custom"], **args("custom"))
    elif kind == "unit" and not code.endswith("CUSTOM"):
        st.warning("该册单元尚未收录已核对的附录词表。请补充本课词表后生成，系统不会猜测课内单词。")
    try:
        if custom:
            text = st.text_area("本课词表（每行：英文 | 中文释义）", value=draft["text"], height=160,
                                help="也可粘贴两列制表符文本。保存在本机备课草稿中，重新打开可继续使用。", **args("text"))
            if not text.strip() and writing:
                return with_writing({"book": book or "专项配套词表", "unit_code": code, "source": "教师选词",
                                     "verification": "teacher_supplied", "version": 1, "words": []}), None
            return with_writing(parse_custom_vocabulary(text, book, code)), None
        all_words = [w["en"] for w in record["words"]]
        select_key = args("selected")["key"]
        def set_selection(words):
            draft["selected"] = list(words)
            st.session_state[select_key] = list(words)
        left, middle, right = st.columns(3)
        left.button(f"全选本单元 {len(all_words)} 词", key=editor["prefix"] + "_vocab_all_" + identity,
                    on_click=set_selection, args=(all_words,))
        middle.button("恢复默认前15个", key=editor["prefix"] + "_vocab_15_" + identity,
                      on_click=set_selection, args=(all_words[:15],))
        right.button("清空", key=editor["prefix"] + "_vocab_clear_" + identity, on_click=set_selection, args=([],))
        amount, draw = st.columns(2, vertical_alignment="bottom")
        count = amount.number_input("本单元抽词数量", 1, len(all_words), min(20, len(all_words)),
                                    key=editor["prefix"] + "_vocab_count_" + identity)
        if draw.button(f"从本单元随机抽 {count} 词", key=editor["prefix"] + "_vocab_draw_" + identity):
            set_selection(sample(all_words, count))
        if select_key not in st.session_state:
            st.session_state[select_key] = draft["selected"]
        selected = st.multiselect("本节课单词（可增删）", all_words,
                                  placeholder="点击框内空白处，从下拉列表中添加单词", **args("selected"))
        st.caption(f"已选 {len(selected)} / {len(all_words)} 词")
        if len(selected) > 25:
            st.warning(f"已选 {len(selected)} 个词。词越多讲义越长，超过约25个词时 DeepSeek 可能输出不完整；建议分两次课。")
        extra_key = args("extra")
        draft.setdefault("extra", "")
        extra_text = st.text_area("追加词表中没有的词（可选，每行：英文 | 中文释义）", value=draft["extra"], height=80,
                                  help="本单元词库不全时在这里补充；这些词会标注为老师追加，不冒充课本附录。", **extra_key)
        selection = select_vocabulary(record, selected) if selected else {**record, "words": []}
        if extra_text.strip():
            extra = parse_custom_vocabulary(extra_text, book, code)["words"]
            selection["words"] += extra
            selection["source"] += "；另有老师追加：" + "、".join(w["en"] for w in extra)
            selection = validate_selection(selection)
        selection = validate_selection(with_writing(selection))
        with st.expander(f"核对本课词表与来源 · {len(selection['words'])}词"):
            st.table({"英文": [w["en"] for w in selection["words"]], "中文": [w["cn"] for w in selection["words"]]})
            st.write(selection["source"])
            st.caption(selection.get("notice", "使用保存时词表快照"))
        return selection, None
    except ValueError as exc:
        return None, str(exc)


def prep_editor(db_path,students,editor):
    prefix,plan = editor["prefix"],editor["plan"]
    def key(field):
        return prefix+"_"+field
    ids = [p["student_id"] for p in plan["participants"]] if plan else ([editor["student_id"]] if editor["student_id"] else [])
    st.subheader("配置")
    names = student_options(english_students(students))
    if plan:
        names.update(student_options([s for s in students if s["id"] in ids]))
    source_id = plan["source_lesson_id"] if plan else None
    if not plan:
        lessons = list_lessons(db_path,subject="英语")
        lessons = [r for r in lessons if (participants := get_lesson(db_path, r["id"])["participants"])
                   and len(participants) <= 2 and set(participants) <= names.keys()]
        sources = {None:"直接选择学生",**{r["id"]:f"{r['lesson_date']} · {(r['body'].get('quick_note', r['body']['content']) or '课堂记录').splitlines()[0][:30]} · #{r['id']}" for r in lessons}}
        source_id = st.selectbox("从历史课堂带入参与学生（可选）",list(sources),format_func=sources.get,key=key("source"))
        if source_id and editor.get("source") != source_id:
            st.session_state[key("students")] = list(get_lesson(db_path,source_id)["participants"])
        editor["source"] = source_id
    selected = st.multiselect("参与学生（1～2位）",list(names),default=None if key("students") in st.session_state else ids,format_func=names.get,
                              disabled=bool(plan) or bool(source_id),key=key("students"))
    target = st.date_input("目标上课日期",value=date.fromisoformat(plan["target_date"]) if plan else date.today(),key=key("date"))
    duration = st.number_input("课时（分钟）", min_value=30, max_value=360,
                               value=plan["duration_minutes"] if plan else 120, step=1, key=key("minutes"))
    stored = json.loads(plan["syllabus_unit"]) if plan and plan["syllabus_unit"].startswith("{") else {}
    book, unit, target_error = render_prep_target(editor, stored)
    reading_target = unit.get("target_kind") == "reading"
    if reading_target and st.session_state.get(key("mode")) not in ("standard", "free"):
        st.session_state[key("mode")] = "standard"
    labels = {"vocab_heavy":"🔥 词汇攻坚（默认60分钟带读＋60分钟基础练）",
              "standard":"🎯 标准综合（默认30分钟词汇＋90分钟综合练）"}
    if reading_target:
        del labels["vocab_heavy"]
    labels["free"] = "自由课"
    mode_index = list(labels).index(plan["teaching_mode"] if plan and plan["teaching_mode"] in labels else "standard")
    mode = st.radio("课型重心",list(labels),index=mode_index,
                    format_func=labels.get,key=key("mode"))
    if mode == "free":
        anchor = {"册别": book, "单元或专项": unit.get("title"), "单元编号": unit.get("unit_code"),
                  "日期": target.isoformat(), "分钟": duration, "所选专项": unit.get("focus_topics", [])}
        if unit.get("unit_code", "").endswith("-CUSTOM") and unit.get("grammar_focus"):
            anchor["指定语法"] = unit["grammar_focus"]
        render_free(db_path, "target_" + str(unit.get("unit_code") or unit.get("target_kind")), anchor=anchor, students=selected,
                    scope_error=target_error or ("请填写实际单元标题。" if not unit.get("title") else None))
        st.button("退出编辑", key="prep_cancel", on_click=close_prep)
        return
    vocabulary, vocabulary_error = render_vocabulary(editor, stored, book, unit)
    if reading_target:
        st.caption("标准综合保留阅读材料与解题训练。")
    notes = st.text_area("补充训练要求 / 校内进度说明",stored.get("notes",""),max_chars=16000,key=key("notes"),
                         help="例如：重点复习现在完成时，或练习推理判断。新备课包会在题目前加入对应规则、步骤、讲解例句与易错提醒。")
    focuses = {}
    for sid in selected:
        initial = next((p["custom_focus"] for p in plan["participants"] if p["student_id"]==sid),"") if plan else ""
        focuses[sid] = st.text_area(names[sid]+" · 个别重点（可选）",initial,max_chars=6000,key=key(f"focus_{sid}"))
    private = st.checkbox("本次Prompt包含教师私人备注（默认不包含）",key=key("private"))
    st.caption("发送或复制前，请检查补充内容里是否有学校、联系方式等个人信息。")
    config = (selected,target.isoformat(),duration,mode,book,unit,notes,focuses,private,source_id,vocabulary)
    if plan:
        editor.setdefault("original_config",config)
    st.subheader("生成")
    if plan and plan["plan_body"]:
        st.caption("已有讲义重新生成时会另存新草稿，保留原备课包与答案。")
    try:
        client = get_client(db_path)
        client_error = None
    except LLMError as exc:
        client, client_error = None, str(exc)

    def make_draft():
        """组装代号Prompt并保存草稿；返回（新草稿, 审题用的代号化依据）。"""
        if target_error:
            raise ValueError(target_error)
        if vocabulary_error:
            raise ValueError(vocabulary_error)
        current = editor["plan"]
        reuse = current and not current["plan_body"]
        context = build_prep_context(db_path,selected,include_private_notes=private)
        if reuse:
            context["alias_map"] = current["alias_map"]
        for alias,sid in zip(context["students"],selected):
            context["students"][alias]["custom_focus"] = focuses[sid]
        prompt = generate_prep_prompt(context,book,unit,notes,duration,mode,vocabulary=vocabulary)
        methods = stage_context(db_path, "draft", ("fill", "reading", "cloze"))
        prompt += skill_prompt(methods)
        pid = save_lesson_plan(db_path,selected,target.isoformat(),duration_minutes=duration,teaching_mode=mode,
              syllabus_unit=json.dumps({"book":book,"unit":unit,"notes":notes,"vocabulary":vocabulary,"guide_required":True},ensure_ascii=False),
              source_lesson_id=source_id,prompt_text=prompt,custom_focus=focuses,
              plan_id=current["id"] if reuse else None,
              expected_revision=current["revision"] if reuse else None,
              request_token=None if reuse else editor["token"])
        if not reuse:
            # 同一编辑窗口再次新建时需要新令牌，否则会命中上一份草稿的重复提交保护。
            editor["token"] = uuid4().hex
        redactions = {**context.get("_name_redactions",{}), **{n:a for a,n in context["alias_map"].items()}}
        materials = replace_text({"book":book,"unit":unit.get("title"),"target_kind":unit.get("target_kind","unit"),
                                  "lesson_vocabulary":[w["en"]+" | "+w["cn"] for w in (vocabulary or {}).get("words",[])],
                                  "teacher_notes":notes,"duration_minutes":duration,"mode":mode}, redactions)
        materials["教学方法"] = methods
        return get_lesson_plan(db_path,pid), materials

    def after_draft(new_plan, json_text=""):
        editor["plan"] = new_plan
        editor["generated_config"] = config
        st.session_state[key("json")] = json_text
        st.session_state[key("confirm")] = False

    if client:
        if st.button("生成备课",key="prep_auto",type="primary"):
            try:
                new_plan, materials = make_draft()
            except ERRORS as exc:
                st.error(str(exc))
            else:
                after_draft(new_plan)
                editor.pop("auto",None)
                with st.status("一键备课进行中…",expanded=True) as status:
                    try:
                        result = run_auto_prep(client,new_plan["prompt_text"],new_plan["alias_map"],duration,mode,materials,
                                               vocabulary=vocabulary_from_metadata(new_plan["syllabus_unit"]),
                                               require_guide=requires_knowledge_guide(new_plan["syllabus_unit"]),
                                               on_progress=status.write)
                    except (AutoPrepError, LLMError) as exc:
                        status.update(label="生成未完成",state="error")
                        editor["auto_error"] = str(exc)
                        st.session_state[key("json")] = getattr(exc,"last_text","")
                    else:
                        status.update(label="生成完成",state="complete")
                        editor.pop("auto_error",None)
                        editor["auto"] = {"generated_text":result.raw_json, "model": client.settings.model,
                                          "review":result.review.as_dict() if result.review else None,
                                          "attempts":result.attempts,"tokens":result.tokens,"materials":materials}
                        st.session_state[key("json")] = result.raw_json
                st.rerun()
    elif client_error:
        st.error(client_error)
    else:
        st.write("DeepSeek 未配置，可手动生成 Prompt。")
    manual_label = "生成 Prompt" if client else "生成 Prompt"
    if st.button(manual_label,key="prep_generate",type="secondary" if client else "primary"):
        try:
            new_plan, _ = make_draft()
        except ERRORS as exc:
            st.error(str(exc))
        else:
            after_draft(new_plan)
            editor.pop("auto",None)
            editor.pop("auto_error",None)
            st.rerun()
    plan = editor["plan"]
    if plan:
        auto = editor.get("auto")
        if editor.get("auto_error"):
            st.error(editor["auto_error"])
        with st.expander("查看本次发送给模型的 Prompt（已用代号替换姓名）",expanded=not client):
            st.code(plan["prompt_text"],language="markdown")
            st.caption("手动方式：点击代码区复制按钮，粘贴给网页模型，再把完整JSON贴回下方。")
        st.subheader("预览")
        if auto:
            st.caption(f"程序校验已通过（调用 {auto['attempts']} 次生成，约 {auto['tokens']} tokens）。")
            if auto["review"]:
                render_review(auto["review"])
                blocking = [i for i in auto["review"]["issues"] if i["severity"] in ("错误","存疑")]
                if blocking and st.button(f"按审题意见自动修正（{len(blocking)} 项）",key="prep_revise"):
                    with st.status("正在修正…",expanded=True) as status:
                        try:
                            result = revise_with_review(client,plan["prompt_text"],st.session_state.get(key("json"),""),blocking,
                                                        plan["alias_map"],duration,mode,auto["materials"],
                                                        vocabulary=vocabulary_from_metadata(plan["syllabus_unit"]),
                                                        require_guide=requires_knowledge_guide(plan["syllabus_unit"]),
                                                        on_progress=status.write)
                        except (AutoPrepError, LLMError) as exc:
                            status.update(label="修正未完成",state="error")
                            editor["auto_error"] = str(exc)
                        else:
                            editor.pop("auto_error",None)
                            auto.update(generated_text=result.raw_json, model=client.settings.model,
                                        review=result.review.as_dict() if result.review else None,
                                        attempts=auto["attempts"]+result.attempts,tokens=auto["tokens"]+result.tokens)
                            st.session_state[key("json")] = result.raw_json
                            st.session_state[key("confirm")] = False
                    st.rerun()
        current_text = st.session_state.get(key("json")) if key("json") in st.session_state else (
            json.dumps(plan["plan_body"],ensure_ascii=False,indent=2) if plan["plan_body"] else "")
        if current_text:
            try:
                preview = parse_and_restore_plan(current_text,plan["alias_map"],duration,mode,
                                                 vocabulary=vocabulary_from_metadata(plan["syllabus_unit"]),
                                                 require_knowledge_guide=requires_knowledge_guide(plan["syllabus_unit"]))
            except ValueError as exc:
                st.warning("当前 JSON 暂未通过校验：" + str(exc))
            else:
                def render_draft():
                    aliases = {name: alias for alias, name in display_aliases(plan["alias_map"]).items()}
                    draft = {**plan, "status": "ready", "plan_body": replace_text(preview, aliases)}
                    return {a: export_docx(draft, a) for a in ("student", "teacher")}
                render_document_preview(render_draft, key("draft_pages"))
                with st.expander("题目与答案",expanded=bool(auto)):
                    render_readable(preview)
        json_box = st.expander("查看 / 手动修改 JSON",expanded=not auto)
        text = json_box.text_area("AI返回 JSON（可带json代码围栏；编辑时也可微调原JSON）",
                                  json.dumps(plan["plan_body"],ensure_ascii=False,indent=2) if plan["plan_body"] else "",
                                  height=240,max_chars=500000,key=key("json"))
        confirmed = st.checkbox("我已看过审题结果，核对了词表、文章逻辑、题目答案、姓名和教材进度，确认保存",key=key("confirm"))
        status = st.selectbox("备课状态",["ready","completed"],format_func=STATUS.get,
                              index=1 if plan["status"]=="completed" else 0,key=key("status"))
        if st.button("保存备课",key="prep_parse",type="primary"):
            try:
                if not confirmed:
                    raise ValueError("请先核对题目与答案，再勾选确认。")
                if editor.get("generated_config",editor.get("original_config")) != config:
                    raise ValueError("课型或配置已改变，请先重新生成Prompt。")
                # 编辑旧包时必须保持原配置；更改配置走重新生成，不把旧答案配上新课时。
                if (plan["target_date"],plan["duration_minutes"],plan["teaching_mode"]) != (target.isoformat(),duration,mode):
                    raise ValueError("日期或课型已改变，请先重新生成Prompt。")
                restored = parse_and_restore_plan(text,plan["alias_map"],duration,mode,
                                                  vocabulary=vocabulary_from_metadata(plan["syllabus_unit"]),
                                                  require_knowledge_guide=requires_knowledge_guide(plan["syllabus_unit"]))
                save_lesson_plan(db_path,selected,target.isoformat(),duration_minutes=duration,teaching_mode=mode,
                    syllabus_unit=plan["syllabus_unit"],source_lesson_id=plan["source_lesson_id"],prompt_text=plan["prompt_text"],
                    plan_body=restored,status=status,custom_focus=focuses,plan_id=plan["id"],expected_revision=plan["revision"],
                    generation_model=auto.get("model") if auto and text == auto.get("generated_text") else None)
            except ERRORS as exc:
                st.error(str(exc))
            else:
                close_prep()
                st.session_state["notice"] = "备课包已保存，可查看看板及下载学生卷和教师答案。"
                st.rerun()
    st.button("退出编辑",key="prep_cancel",on_click=close_prep)


def render_independent_prep(db_path, students):
    slot = "independent_prep_job"
    job = st.session_state.get(slot)
    by_id = {student["id"]: student["name"] for student in students}
    selected_ids = st.session_state.get("prep_course_students", [])
    if selected_ids or job:
        prep_context(db_path, "智能备课", [by_id[sid] for sid in selected_ids if sid in by_id], job_id=job)
    configuration, results = prep_columns("independent")
    with configuration:
        names = student_options(english_students(students))
        selected = st.multiselect("关联学生（可选）", list(names), format_func=names.get, max_selections=2,
                                  placeholder="通用材料", key="prep_course_students") if names else []
        plan, modules = scope_fields("prep_course")
        kinds = plan["kinds"]
        if kinds:
            scope_error = None
            try:
                scope = course_scope(validate_course_plan(plan, modules), modules)
            except ValueError as exc:
                scope_error = str(exc)
                scope = {"课型": kinds}
            render_free(db_path, "independent", anchor=scope, students=selected, scope_only="free" not in kinds,
                        scope_error=scope_error, open_submitted=True, result_slot=slot)
    with results:
        if job:
            with st.container(border=True, key=f"prep_result_{job}"):
                st.button("收起本次结果", key="close_independent_result", type="tertiary",
                          on_click=st.session_state.pop, args=(slot, None))
                render_free_result(db_path, job, f"independent_result_{job}", result_slot=slot, show_budget=False)
        else:
            prep_result_empty()


def render_workspace(db_path, students, workspace):
    labels = {"教师工作台": "返回工作台", "学生档案": "返回学生档案", "课堂记录": "返回课堂", "智能备课": "返回备课"}
    st.button(labels.get(workspace["origin"], "返回备课"), key="return_course_workspace", type="tertiary",
              on_click=return_from_workspace, args=(workspace,))
    if sid := workspace["session_id"]:
        row = get_session(db_path, sid)
        if row["archived"]:
            st.warning("该课次已作废。")
            return
        if not set(row["student_ids"]) <= {student["id"] for student in english_students(students)}:
            st.info("这节课包含其他学科学生。")
            st.button("在课堂查看课次", on_click=st.session_state.update,
                      args=({"page_requested": "课堂记录", "session_open_requested": sid,
                             "course_workspace": None},))
            return
        by_id = {student["id"]: student for student in students}
        people = [by_id[sid]["name"] for sid in row["student_ids"]]
        names = {sid: f"{student['name']} · {student['grade']}" for sid, student in by_id.items()}
        for sid in row["student_ids"]:
            if people.count(by_id[sid]["name"]) > 1:
                names[sid] += f"（档案 #{sid}）"
        render_session_prep(db_path, row, names, origin=workspace["origin"], context_people=people)
    else:
        people = [student["name"] for student in students if student["id"] == workspace["student_id"]]
        prep_context(db_path, workspace["origin"], people)
        configuration, results = prep_columns("scheduled")
        with configuration:
            st.subheader("安排下次课")
            render_scheduled_config(db_path, students=students, student_id=workspace["student_id"])
        with results:
            prep_result_empty()


def render_prep(db_path,students,student_id=None):
    from tutoros.teaching_methods_ui import render_related_methods
    if st.session_state.get("prep_editor"):
        prep_editor(db_path,students,st.session_state["prep_editor"])
        return
    if student_id is None and (workspace := st.session_state.get("course_workspace")):
        render_workspace(db_path, students, workspace)
        return
    if student_id is None and (plan_id := st.session_state.get("prep_view_id")):
        label = {"教师工作台":"返回工作台", "学生档案":"返回学生计划"}.get(st.session_state.get("prep_detail_origin"), "返回全部备课")
        st.button(label, key="prep_view_back", type="tertiary", on_click=close_prep_view)
        try:
            plan = get_lesson_plan(db_path, plan_id)
            st.subheader(f"{plan['target_date']} · {' / '.join(plan['alias_map'].values())} · #{plan_id}")
            if plan["archived"]:
                st.warning("这份备课包已作废，以下仅供查看。")
            render_dashboard(plan)
            if not plan["archived"]:
                st.button("编辑备课包", key=f"prep_edit_{plan_id}", on_click=open_prep, args=(student_id, plan))
        except ERRORS as exc:
            st.error(str(exc))
        return
    if student_id is None:
        render_independent_prep(db_path, students)
    elif student_id in student_options(english_students(students)):
        with st.expander("自由课 · 试卷与练习册"):
            render_free(db_path, "independent", students=[student_id], open_submitted=True)
    from tutoros.free_prep import completed_free_preps
    from tutoros.prep_library_ui import render_library
    origin = student_id
    english = english_students(students)
    if english and (student_id is None or any(s["id"] == student_id for s in english)):
        st.button("按学生配置备课包",key="prep_new",on_click=open_prep,args=(student_id,))
    with st.expander("筛选备课"):
        student_id, start, end = render_prep_filters(students, student_id)
        failures_only = st.checkbox("仅看生成失败", key=f"prep_failures_only_{origin}")
    start, end = start.isoformat() if start else "", end.isoformat() if end else ""
    archived = st.segmented_control("备课记录状态", ("进行中与已完成", "已作废"), required=True,
                                   default="进行中与已完成", key="prep_library_tab",
                                   label_visibility="collapsed") == "已作废"
    try:
        prefix = f"prep_inbox_{origin}" + ("_archived" if archived else "")
        limit = st.session_state.get(f"{prefix}_count", 12) + 1
        plans = [] if failures_only else list_lesson_plans(
            db_path, student_id, start, end, include_archived=archived, limit=-1 if archived else limit)
        if archived:
            plans = [plan for plan in plans if plan["archived"]][:limit]
        jobs = completed_free_preps(db_path, student_id=student_id, start=start, end=end, limit=limit,
                                    include_failed=True, archived=archived, newest_first=True, failures_only=failures_only)
        if not (plans or jobs):
            st.caption("暂无已作废备课。" if archived else "没有符合条件的备课。")
        render_library(db_path, jobs, plans, {s["id"]:s["name"] for s in students},
                       prefix=prefix, student_id=origin, archived=archived)
    except ERRORS as exc:
        st.error(str(exc))
    render_related_methods(db_path, "prep")


def render_prep_filters(students, student_id):
    if student_id is None:
        names = {None:"全部学生",**{s["id"]:f"{s['name']} · {s['grade']} · #{s['id']}" for s in students}}
        student_id = st.selectbox("筛选学生",list(names),format_func=names.get,key="prep_filter_student")
    left,right = st.columns(2)
    for key in ("prep_start", "prep_end"):
        if isinstance(value := st.session_state.get(key), str):
            st.session_state[key] = date.fromisoformat(value) if value else None
    start = left.date_input("开始日期", value=None, key="prep_start")
    end = right.date_input("结束日期", value=None, key="prep_end")
    return student_id, start, end
