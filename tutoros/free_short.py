"""一次生成独立短专项，再用学生面独立核键。"""
import re

from tutoros.subject_rules import teaching_guidance
from tutoros.ai_task import run_json_task
from tutoros.database import connection
from tutoros.exam_standard import ASSESSMENT_STANDARD_ID, bank_item_problems, item_gives_grammar_away
from tutoros.free_student_paper import _positive_requirements, asked_for_word_quiz, independent_request
from tutoros.knowledge import point_names
from tutoros.questions import blank_count, validate_question
from tutoros.teaching import clean_text
from tutoros.teaching_methods import skill_prompt, stage_context

_COUNT = r"([1-9]\d{0,2}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])\s*(?:道(?:小?题)?|小?题)"
_CHOICE = re.compile(r"单(?:项)?选|选择题|四选一|词汇选用")


def _mixed_sections(text, teacher_number):
    parts = re.split(r"[；;。.,，、+＋\n]|(?:然后|再做|再练)", text)
    sections = []
    totals = []
    for part in parts:
        numbers = re.findall(_COUNT, part)
        if not numbers:
            continue
        topic = part.strip(" ：:")
        if re.search(r"总共|共计|合计|全卷共", topic) or not (_CHOICE.search(part) or "填空" in part):
            totals.extend(teacher_number(n) for n in numbers)
            continue
        if len(numbers) != 1 or bool(_CHOICE.search(part)) == ("填空" in part):
            return []
        sections.append({"count": teacher_number(numbers[0]), "qtype": "choice" if _CHOICE.search(part) else "fill",
                         "task": topic})
    count = sum(part["count"] for part in sections)
    if (len(sections) == 2 and {part["qtype"] for part in sections} == {"choice", "fill"}
            and 10 <= count <= 20 and all(total == count for total in totals)):
        return sections
    return []


def short_practice_spec(brief):
    from tutoros.free_prep import _asks_no_cue, _teacher_number

    text = _positive_requirements(brief)
    if (asked_for_word_quiz(text)
            or re.search(r"整卷|期末|一模|二模|真题|题库|课次|练习册|教材|单元|\bunit\b|分值|每题.{0,5}分|总分|满分|"
                         r"阅读理解|语篇|完形|短文|作文|写作|书面表达|讲解|听力|词框|附加|另出|另加", text, re.I)):
        return None
    if not _asks_no_cue(brief) and (mixed := _mixed_sections(text, _teacher_number)):
        return mixed
    kinds = {qtype for match, qtype in ((_CHOICE.search(text), "choice"), ("填空" in text, "fill")) if match}
    counts = re.findall(_COUNT, text)
    if (len(kinds) != 1 or len(counts) != 1 or "板块" in text
            or re.search(r"选择(?:题)?(?:和|与|加)填空|填空(?:题)?(?:和|与|加)选择", text)):
        return None
    count = _teacher_number(counts[0])
    if not 10 <= count <= 20 or (not independent_request(brief) and re.search(r"口语|同桌|搭档|课堂导入", text)):
        return None
    qtype = kinds.pop()
    no_cue = _asks_no_cue(brief)
    balanced = re.search(r"两类各半\s*[:：]\s*一类\s*(.+?)[，,；;]\s*另一类\s*([^。；;\n]+)", text)
    if balanced and not no_cue and count % 2 == 0:
        return [{"count": count // 2, "qtype": qtype, "task": task.strip()} for task in balanced.groups()]
    return count, qtype, no_cue


_TEMPLATES = {
    "choice": ('每题四个 options，key 是一个大写字母 A–D。逐项回填整个语境，'
               '如果另一项通过改变观察角度也能自然表达，给 stem 增加事实后再定稿。'
               'distractor_check 引用题面具体事实，禁止用“通常用某个时态”代替证据。'
               '例：Look! Mina ____ in the pool. → ["swims","is swimming","swam","will swim"],"key":"B"。'),
    "fill": ('每题一处 ____，列全合理答法。老师要求给词时，把动词原形放在括号里，并用语境消除其他形式。'
             '例：Last Tuesday, Mina ____ (visit) the museum. → ["visited"]。'),
    "no_cue": ('每题一处 ____，只填一个英语单词，无任何词根、首字母、汉译或词框。'
               '以具体结构或上下文锁定范围，列全自然答法。例：Neither Mina ____ Leo has the key. → ["nor"]。'),
}


def _short_rows(items, count, qtype, point, *, no_cue=False):
    from tutoros.free_supply import _vary_correct_positions

    if not isinstance(items, list):
        raise ValueError("短专项需要题目列表。")
    rows, defects = [], []
    for number, raw in enumerate(items[:count], 1):
        try:
            if not isinstance(raw, dict):
                raise ValueError("缺少题目结构")
            if qtype == "choice" and raw.get("key") in ("A", "B", "C", "D"):
                raw = {**raw, "answers": [raw["key"]]}
            q = validate_question({**raw, "qtype": qtype, "points": [point], "no": number})
            if problem := bank_item_problems(q):
                raise ValueError(problem)
            if item_gives_grammar_away(q["stem"]) or (qtype == "fill" and blank_count(q["stem"]) != 1):
                raise ValueError("题面泄答或空位数量不符")
            if no_cue and re.search(r"[()（）\u3400-\u9fff]", q["stem"]):
                raise ValueError("无提示词题含额外提示")
            if qtype == "choice":
                if len(q["options"]) != 4:
                    raise ValueError("单选需要四个选项")
                q["answer_text"] = q["options"][ord(q["answers"][0]) - 65]
            rows.append(q)
        except ValueError as exc:
            defects.append(f"第 {number} 题草稿：{exc}")
    if qtype == "choice" and count > 1:
        _vary_correct_positions(rows)
    return rows, defects


def draft_short_practice(client, brief, spec, grades, progress, *, fixed_point=None, avoid=(), db_path=None):
    from tutoros.free_prep import _outline_points, encode
    count, qtype, no_cue = spec
    labels = point_names()
    scope = _outline_points(brief, {}, grades)
    points = {fixed_point: labels[fixed_point]} if fixed_point else {
        point: title for point, title in scope.items() if point in labels}
    if not points and not no_cue:
        written = brief.casefold().replace("’", "'")
        matches = {}
        for ident, name in labels.items():
            terms = re.findall(r"[a-z]{4,}(?:\s+[a-z]+)*", name.casefold())
            rank = sum(bool(re.search(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", written)) for term in terms)
            if rank:
                matches[ident] = rank
        if matches:
            points = {ident: labels[ident] for ident, rank in matches.items() if rank == max(matches.values())}
    system = ('直接原创一份初中英语独立专项，不输出大纲。严格按指定作答动作、题型和题量。'
              '老师要求几类、各几题或各半时，先按配额把题号分组，再逐组编题。'
              '要辨析的词或形式必须放在作答位置，让学生亲自选择，不能只把它写进题干当提示。'
              '改写类必须直接对比原表达和目标表达，不要改成泛考时态。'
              '每题只测要求的区别，换真实情境和句型，禁止复用下面的例题。'
              'stem 只写英文题面，无题号或规则提示。explanation 用一句简短的依据，学生版不见。'
              '只返回 JSON {title,direction,point,questions:[{stem,explanation'
              + (',options,key,distractor_check' if qtype == "choice" else ',answers')
              + '}] }。point 从考点编号选一项。填空的 answers 为可接受填法数组。'
              + _TEMPLATES["no_cue" if no_cue else qtype])
    topic = brief.casefold().replace("’", "'")
    if qtype == "choice" and "一般过去" in brief and "过去进行" in brief:
        system += ("本卷专练已完成/当时尚未完成。过去进行题给两句，明确在观察时动作已开始、还没完成。"
                   "一般过去题用写完并提交、做完可计数的全部项目等确切结果，仍给过去进行作为干扰项。"
                   "至少交叉使用这两种考法；‘昨天/八点/when/while’本身不是证据。"
                   "示例：Lily started her puzzle at 7. At 7:30 it was only half done, so she ____ on it when I called. → was working。")
    elif qtype == "choice" and "mustn't" in topic and "don't have to" in topic:
        system += ("这份卷的四个选项固定为 mustn't / don't have to / must / have to。"
                   "全卷的正确项只允许 A 或 B，C 和 D 永远是干扰项。"
                   "明确写出违规后果或许可条件。选 don't have to 时题面要同时明确可做、也可不做。")

    def validate(data):
        if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
            raise ValueError("短专项需要题目列表。")
        point = fixed_point or ("Q02.2" if no_cue else data.get("point"))
        if not isinstance(point, str) or point not in labels or (points and point not in points):
            point = next(iter(points), "Q02.1")
        title = clean_text(data.get("title") or "英语专项练习", "专项名称", 110, True)
        direction = clean_text(data.get("direction", ""), "作答说明", 400)
        if no_cue:
            direction = "每空限填一个适当的词。"
        rows, defects = _short_rows(data["questions"], count, qtype, point, no_cue=no_cue)
        return title, direction, point, rows, defects

    payload = {"要求": brief, "年级": grades, "题数": count, "考点": points}
    if avoid:
        payload["避免重复的题面"] = avoid
        system += "换情境及主要线索，不只换人名或数字。"
    progress(f"正在直接生成 {count} 道{('单选' if qtype == 'choice' else '填空')}题…")
    title, direction, point, rows, defects = run_json_task(client, purpose="free_short_practice", max_tokens=3000, messages=[
        {"role": "system", "content": teaching_guidance(db_path,"english",[qtype]) + system + skill_prompt(stage_context(db_path, "draft", (qtype,), short=True))},
        {"role": "user", "content": encode(payload)},
    ], validate=validate, max_repairs=0).data
    return title, direction, point, rows, defects


def draft_mixed_practice(client, brief, specs, grades, progress, *, db_path=None):
    from tutoros.free_prep import _outline_points, encode

    catalog = point_names()
    slots = []
    for ident, spec in enumerate(specs, 1):
        catalog_scope = _outline_points(spec["task"], {}, grades)
        choices = {key: catalog[key] for key in catalog_scope if key in catalog}
        if spec["qtype"] == "choice" and "词汇" in spec["task"]:
            choices = {"Q03.1": catalog["Q03.1"]}
        slots.append({**spec, "slot": ident, "points": choices})

    def validate(data):
        if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
            raise ValueError("混合短卷须返回分组。")
        title = clean_text(data.get("title") or "词汇与语法练习", "卷名", 110, True)
        batches = []
        for spec in slots:
            number, qtype = spec["slot"], spec["qtype"]
            matches = [s for s in data["sections"] if isinstance(s, dict) and s.get("slot") == number]
            raw = matches[0] if len(matches) == 1 else {}
            point = raw.get("point")
            if not isinstance(point, str) or point not in (spec["points"] or catalog):
                point = next(iter(spec["points"]), "Q02.1")
            default = "词汇选用" if qtype == "choice" else "语法填空"
            label = f"{number}. " + clean_text(raw.get("title") or default, "板块名称", 110)
            direction = clean_text(raw.get("direction", ""), "作答说明", 400)
            rows, defects = _short_rows(raw.get("questions", []), spec["count"], qtype, point)
            batches.append((label, direction, point, spec["count"], qtype, False, rows, defects))
        return title, batches

    progress("正在一次生成短练习的两个板块…")
    return run_json_task(client, purpose="free_short_practice", max_tokens=3000, max_repairs=0, messages=[
        {"role": "system", "content": "直接原创两个独立书面板块。按 slots 的 slot、题型、task 和精确题数分开。"
         "每个板块只做该格 task，不把另一板块的考点或作答动作混进来。"
         "辨析两个词时，它们都必须出现在待选项中；转换表达时，让学生选改写后的表达，"
         "给出转换前的事实或表达，不把时间词辨析当作转换。"
         "词汇组选项保持同一语法形式，只靠英语语境判词义；可以用常见不同动作作干扰，"
         "写出可区分的对象、地点或结果，各选项回填后核对搭配和介词。"
         "要求给词填空时给括号内原形，并写出足以唯一定位答案的语境。"
         "每题用不同情境，题干只写英文，教师解析引用有效线索。"
         "返回 JSON {title,sections:[{slot,title,direction,point,questions:[{stem,explanation,options,key,distractor_check}]}]}。"
         "单选 key 只给 A–D 一个字母，填空把 key 和 options 换成 answers 数组。"
         "point 优先选对应板块 points 里的细分编号。不要合并两个板块。"
         + teaching_guidance(db_path,"english",[s["qtype"] for s in slots]) + skill_prompt(stage_context(db_path, "draft", [s["qtype"] for s in slots], short=True))},
        {"role": "user", "content": encode({"要求": brief, "年级": grades, "slots": slots})},
    ], validate=validate).data


def build_short_practice(db_path, client, brief, spec, students, progress, redact, *, enable_blind=None):
    from tutoros.free_documents import material_refs
    from tutoros.free_prep import assemble, blueprint, review_paper
    from tutoros.free_supply import save_paper_candidates
    from tutoros.session_prep import _read_items

    with connection(db_path) as conn:
        grades = list(dict.fromkeys(row[0] for sid in students for row in
                                    conn.execute("SELECT grade FROM students WHERE id=?", (sid,))))
    if isinstance(spec, list):
        title, batches = draft_mixed_practice(client, brief, spec, grades, progress, db_path=db_path)
    else:
        count, qtype, no_cue = spec
        title, direction, point, rows, defects = draft_short_practice(client, brief, spec, grades, progress, db_path=db_path)
        batches = [(title, direction, point, count, qtype, no_cue, rows, defects)]
    blocks, candidates, warnings = [], {}, []
    for label, direction, point, count, qtype, no_cue, rows, defects in batches:
        candidates[label] = save_paper_candidates(db_path, client, rows, max_count=count) if rows else []
        blocks.append({"title": label, "type": "题库", "points": [point], "qtypes": [qtype], "count": count,
                       "item_mode": "no_cue" if no_cue else "",
                       "student_direction": direction or ("选择最佳答案。" if qtype == "choice" else "根据句意填空。")})
        warnings.extend(defects)
    plan = blueprint({"title": title, "kind": "试卷", "chapters": [{"title": title, "blocks": blocks}]}, {})
    for block in plan["chapters"][0]["blocks"]:
        block.update(independent_written=True, standalone_only=True)
    material = assemble(db_path, plan, {}, [], [], supplement=lambda block, *_: (candidates[block["title"]], ""))
    material.update(independent_written=True, assessment_standard=ASSESSMENT_STANDARD_ID,
                    reviews=[], selections=[], short_practice=True)
    if enable_blind is not None:
        material["enable_blind_review"] = enable_blind
    material["warnings"].extend(warnings)
    with connection(db_path) as conn:
        by_id = {item["id"]: item for item in _read_items(conn, material_refs(material))}
    review_paper(client, material, by_id, redact, progress, db_path=db_path)
    return material
