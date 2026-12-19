"""One draft-first path for one or many papers. All decisions after resolve_spec use its snapshot."""
from copy import deepcopy
from contextlib import nullcontext
from threading import Lock
from dataclasses import replace
import json
import re
from time import monotonic
from uuid import uuid4

from tutoros.database import connection
from tutoros.llm import LLMError
from tutoros.paper_figures import bind, bind_passage, passage_payload
from tutoros.output_normalizer import decode, has_meta_talk, normalize_groups
from tutoros.paper_document import groups, questions, skeleton
from tutoros.paper_spec import batch_prompt, resolve_spec, section_brief
from tutoros.paper_stock import english_context, english_pool, english_rows, local_rows
from tutoros.spec_exam import _SECTION_QTYPE, _canonical_section_type
from tutoros.subject_rules import ENGLISH_TOPICS

_SHARED = {"reading", "cloze", "word_bank", "translation", "grammar", "task_reading"}


class PaperClient:
    """Delay provider setup until the first gap. A bank-only job needs no API configuration."""
    def __init__(self, db, params, before_request=None):
        self.db, self.params, self.before_request = db, params, before_request
        self.client = self.exam_budget = self.settings = None
        self.disable_json_retries = True

    def chat(self, messages, **options):
        from tutoros.library_jobs import _client
        if self.params.get("source_mode") == "only":
            raise ValueError("仅用题库时请直接指定题型和数量，或选用模板。")
        if self.client is None:
            self.client = _client(self.db)
            if model := self.params.get("model"):
                self.client.settings = replace(self.client.settings, model=model)
            self.settings = self.client.settings
            self.client.exam_budget = self.exam_budget
            self.client.minimum_request_timeout = 120
            self.client.before_request = self.before_request
        return self.client.chat(messages, **options)


def _slots(spec, index):
    s = spec["sections"][index]
    offset = sum(x["count"] for x in spec["sections"][:index])
    slots = s.get("slots") or [dict(kind=_SECTION_QTYPE[s["section_type"]], no=offset+j+1,
                                    score=s["score_each"]) for j in range(s["count"])]
    return [{**slot, "section": index, "lines": s.get("lines")} for slot in slots]


def _tasks(material, index, *, replacing=None):
    spec = material["resolved_spec"]
    s = spec["sections"][index]
    kind = s["section_type"]
    rows = list(questions(material, index))
    if replacing:
        sizes = [len(replacing)]
        slots = [x for x in _slots(spec, index) if x["no"] in {q.get("no") for q in replacing}]
    else:
        missing = s["count"] - len(rows)
        if missing <= 0:
            return
        n = max(1, s.get("passages", 1) - len(material["paper"]["sections"][index]["groups"]))
        n = min(n, missing)
        sizes = [missing // n + int(j >= n-missing % n) for j in range(n)]
        slots = [x for x in _slots(spec, index) if x["no"] not in {q.get("no") for q in rows}]
    shared_text = spec["base_card_id"] == "chinese" and kind == "short_answer" and "阅读" in s["title"]
    if kind not in _SHARED and not shared_text:
        limit = 30
        if kind == "short_answer":
            limit = 2 if spec["base_card_id"] == "math" else 4
        sizes = [min(limit, sizes[0]-j) for j in range(0, sizes[0], limit)]
    for j, count in enumerate(sizes):
        task = dict(s, count=count, index=index, part=j + (len(material["paper"]["sections"][index]["groups"]) if not replacing else 0))
        if shared_text:
            task.update(shared_text=True)
        if kind == "reading":
            task.update(passages=1, instruction="本次仅出一篇完整阅读材料和对应小题。")
        if spec["base_card_id"] != "english":
            task["slots"], slots = slots[:count], slots[count:]
        yield task


def _batches(tasks, *, math=False):
    batch, weight = [], 0
    for task in tasks:
        kind = task["section_type"]
        if kind == "reading" and not task.get("slots"):
            # Keep each passage intact. One response can plan contrasting topics together.
            if batch and batch[0]["index"] == task["index"]:
                current = batch[0]
                if current["passages"] < 2 and current["count"] + task["count"] <= 10:
                    current["passages"] += 1
                    current["count"] += task["count"]
                    current["group_sizes"].append(task["count"])
                    current["instruction"] = "一篇一个 group，分篇命题，体裁、人物、开头与情节各不相同。"
                    continue
            task = dict(task, group_sizes=[task["count"]])
        # Pair small passage-fill sections to leave room for a repair within a short paper.
        fills = {"grammar", "translation", "word_bank"}
        if (kind in fills and len(batch) == 1 and batch[0]["section_type"] in fills
                and task["index"] != batch[0]["index"] and task["count"] + batch[0]["count"] <= 15):
            yield [*batch, task]
            batch, weight = [], 0
            continue
        standalone = task.get("shared_text") or kind in _SHARED or kind == "writing" or (
            math and kind == "short_answer")
        size = 30 if standalone else task["count"] * (11 if kind == "short_answer" else 1)
        if batch and (weight + size > 30 or any(x["index"] == task["index"] for x in batch)):
            yield batch
            batch, weight = [], 0
        batch.append(task)
        weight += size
    if batch:
        yield batch


def _messages(material, batch, context):
    spec = material["resolved_spec"]
    kinds = {s["section_type"] for s in batch}
    fields = "每题含 no、stem、explanation、answers 数组（先写出完整推导与依据 explanation，再给出与解析严格一致的 answers）。"
    if kinds == {"cloze"}:
        fields = ("写一篇连贯故事，直接在正常英文句子中用 [[序号:正确词|干扰词|干扰词|干扰词]] 替换待考词。"
                  "示例 She [[1:opened|hid|closed|broke]] the door and stepped inside. "
                  "每处第一项回填后语法、搭配、语义都正确。本地会自动排空号和打乱选项。")
    base = spec["base_card_id"]
    if "choice" in kinds and base not in ("english", "math"):
        fields += "情境选择题用 context（可省材料）和 question（必填设问句）代替 stem。"
    if base in ("math", "zj_science", "physics", "chemistry") and "choice" in kinds:
        fields += ('选择题先写解题过程 explanation，再写 answers（仅正确项原文），最后写 distractors 数组三个错误项'
                   '{"text":"选项","why":"6字内错因"}。不写 options 和字母，本地合并打乱。四项实质不同，不照抄原式或仅加定义域。')
    elif kinds & {"choice", "reading"}:
        fields += "选择题 options 为四项字符串，不带序号。answers 数组只写唯一正确项的完整原文，与 options 逐字相同。解析只写内容和依据，绝不使用选项字母，由本地自动编排。"
    fields += "题干、答案、解析和各解法分值须最终自洽，单选须逐项排除其余答案。仅交付定稿，不输出思考、自我纠错或修改草稿。"
    if "task_reading" in kinds:
        fields += "passage 只写正文，前四处依次挖 [[1]] 至 [[4]]，组内 task_options 数组写五个不带编号的不同选句，与正文原句不重复。前四题 answers 写对应字母，剩余题为简答。"
    if "word_bank" in kinds:
        fields += "组内给 word_bank 词框数组，每题给 word 词根。"
    if kinds & {"grammar", "translation", "word_bank"}:
        fields += "passage 中空位依次用 [[1]]、[[2]] 标记，每空一题，提示词单放 cue。"
    if "short_answer" in kinds:
        fields += "只有解答题才给评分 steps，用 [{text,points}]。answers 写实际答案，不以评分要求代替。单问须在 stem 写出完整设问。多问时 stem 只写材料与条件，parts 按顺序逐条写完整设问，text 不附编号或分值，须与 answers 一一对应，不能只写“回答下列问题”；除非教师明确要求，单道解答题最多拆 2–3 个小问。"
        if any(t.get("shared_text") for t in batch):
            fields += "同一篇只建一个 group。每个问题单独一题，不另分小问。"
    if "writing" in kinds:
        fields += "stem 为完整写作任务，answers 为范文。教师指定的字数范围必须原样写入题目，范文也遵守此范围。"
    if spec["base_card_id"] == "chinese":
        fields += (
            "需要考查“加点字”或“加点词”时，必须用 <em-dot>字</em-dot> 逐一标出所有加点字词（例如：<em-dot>贮</em-dot>蓄）；"
            "其余考查字词或句子直接用引号标明，绝不说“画线句”，且未使用 <em-dot> 时绝不写“加点字”或“加点词”。"
        )
        if "fill" in kinds:
            fields += "只出有明确空位的填空，不在题干中排列选择项。"
    if spec["base_card_id"] == "zj_social":
        fields += "文字直接给出地理事实，不出现‘图中’或假想地图。不同学科结合为同一情境。"
    if spec["base_card_id"] in ("math", "zj_science", "physics", "chemistry"):
        if spec["base_card_id"] == "math" and "choice" in kinds:
            fields += "代入原题检查定义域和分母非零，保证四项中恰好一项满足全部条件。"
        fields += "设计情境后检验实验现象与数据能否同时成立。全卷同一组数值、实验情境、已知量或设问只出现一次；不在后题给出前题答案。题干给全常量。选择、填空不用 parts。仅对直接求一个数值或解一个方程的题提供 verification，必须写完整原式。不得拿某个干扰项、一个子步骤或分子替代原题。概念辨析省略。优先选整除数据，近似值明确精度。"
    if spec["base_card_id"] in ("math", "physics", "zj_science"):
        fields += (
            "需要配图时可附 diagram（JSON 绘图规格，顶层键为 kind）与 diagram_alt（简短图说，不泄题）；不需要则填 null。"
            "几何图优先使用 construct（如 right_triangle/isosceles_triangle/parallelogram/trapezoid/circle+diameter）"
            "与 derived_points（midpoint/ratio/foot/parallel/perpendicular/intersection/reflect），不要手算复杂坐标；"
            "仅标注题干明确给出的已知直角（right_angles）、已知等长（equal_segments）、已知平行（parallel_segments）和已知边长（edge_labels），"
            "严禁标出待证关系、待求未知量或未给出的解题辅助线。函数与数轴用 function（支持三角/指对/分式/分段与多曲线）/conic（椭圆/双曲线/抛物线）/number_line，立体几何用 solid_geometry，物理受力用 force_diagram，统计用 bar/line/pie。"
            'diagram 格式示例：函数 {"kind":"function","expression":"2*sin(2*x-pi/3)","x_range":[-3.2,3.2],"y_range":[-2.5,2.5]}；'
            '受力图 {"kind":"force_diagram","scene":"horizontal","forces":[{"label":"G","angle":-90},{"label":"N","angle":90},{"label":"F","angle":0}]}（斜面用 "scene":"incline","angle":30）；'
            '几何图 {"kind":"quadrilateral","construct":{"type":"parallelogram","base":8,"side":5,"angle":65,"labels":["A","B","C","D"]},"derived_points":[{"name":"E","kind":"midpoint","of":"AD"}],"extra_segments":["BE"],"edge_labels":[{"edge":"BC","text":"8"}]}（三角形用 "kind":"triangle"，圆用 "kind":"circle"）。'
        )
        if re.search(r"配图|画图|受力图|函数图|图像|几何图|示意图|图示|带图|附图", f"{spec.get('brief') or ''} {section_brief(spec, batch)}"):
            fields += "教师已明确要求配图，对应题目必须提供合法的 diagram 对象与 diagram_alt，严禁填 null 或仅用文字描述代替配图。"
    elif spec["base_card_id"] in ("chemistry", "biology", "geography", "zj_social"):
        fields += "需要统计或函数配图时可附 diagram（支持 bar/line/pie/function/number_line）与 diagram_alt；不需要则填 null。"

    shape = []
    for t in batch:
        example = {"passage":"完整学生用原文", "questions":[]} if t.get("shared_text") or t["section_type"] in _SHARED else {"questions":[]}
        if t["section_type"] == "short_answer" and not t.get("shared_text"):
            example["questions"] = [{"no": "题号", "stem": "只给材料和条件，具体设问只写入 parts",
                "parts": [{"text": "第一个小问的完整问题", "points": 3}, {"text": "第二个小问的完整问题", "points": 3}],
                "explanation": "思路与推导", "answers": ["第一问答案", "第二问答案"],
                "steps": [{"text": "第一问依据", "points": 3}, {"text": "第二问依据", "points": 3}]}]
        if t["section_type"] == "short_answer" and spec["base_card_id"] == "math":
            example["questions"] = [{"no":"题号","stem":"条件和设问","explanation":"方法与关键推导",
                                     "answers":["结论（须与推导严格一致）"],"steps":[{"text":"关键算式","points":2}]}]
        if spec["base_card_id"] in ("math", "physics", "zj_science") and example.get("questions"):
            example["questions"][0].setdefault("diagram", None)
            example["questions"][0].setdefault("diagram_alt", "")
        if t["section_type"] == "cloze":
            example = {"passage":"含全部编号空的英文故事",
                       "explanations":["逐空的中文简析，依次写出上下文依据，不写选项字母"]}
        if t["section_type"] in {"grammar", "translation", "word_bank"}:
            example.update(passage="完整连贯多句英文短文，含 [[1]] 到 [[N]] 的全部空位",
                           questions=[{"no":1, "answers":["该空答案"], "explanation":"中文依据"}])
        if t["section_type"] == "task_reading":
            example["task_options"] = ["五个不同选句"]
        if t["section_type"] == "word_bank":
            example["word_bank"] = ["每空一个词根"]
        shape.append({"index":t["index"], "section_type":t["section_type"], "groups":[example]})
    request = {"输出":"仅输出标准 JSON，键名与字符串用英文双引号，按此结构作答。" + fields, "结构":{"sections":shape}, "本次":[]}
    request["范围"] = {k: spec[k] for k in ("grade", "semester", "edition", "scope") if spec.get(k)}
    for task in batch:
        kind = task["section_type"]
        target = dict(index=task["index"], section_type=kind, title=task["title"], count=task["count"])
        if task.get("feedback"):
            target["上次未收录原因"] = task["feedback"]
        if task.get("samples"):
            target["按序变式的原题"] = task["samples"][:task["count"]]
        if kind == "cloze":
            target["材料"] = f"一篇完整故事，恰好 {task['count']} 处双括号，按序使用编号 {list(range(1, task['count']+1))}，每个编号用一次。按年级要求写足词数。"
        elif task.get("shared_text") or kind in _SHARED:
            target["材料"] = "每组先写 passage 字符串，再在同组写对应 questions。"
        if spec["base_card_id"] == "english" and kind not in ("choice", "fill"):
            i = sum(s.get("passages", 1) for s in spec["sections"][:task["index"]]) + task["part"]
            if kind == "reading":
                sizes = task.get("word_ranges") or []
                target["分篇"] = [{"篇": chr(65+task["part"]+j), "题数":n,
                                  "建议题材":ENGLISH_TOPICS[(i+j) % len(ENGLISH_TOPICS)],
                                  "正文长度":sizes[min(task["part"]+j,len(sizes)-1)]+"词，接近上限，每段约50词" if sizes else "按年级要求"}
                                for j,n in enumerate(task.get("group_sizes", [task["count"]]))]
            else:
                target["建议题材（教师指定优先）"] = ENGLISH_TOPICS[i % len(ENGLISH_TOPICS)]
        if kind == "writing":
            length = re.findall(r"\d+\s*(?:(?:至|到|[-~—–])\s*\d+\s*)?(?:个?单词|词|字)(?:以上|左右)?", section_brief(spec, [task]))
            if length:
                target["教师限定篇幅"] = length[-1]
        if spec["base_card_id"] == "chinese" and task.get("shared_text"):
            target["文本任务"] = section_brief(spec, [task])
            if "古诗" in task["title"]:
                target["材料"] = "一首真实古诗，标题、作者、诗行分别换行，设问只基于本诗。"
            elif "现代文" in task["title"] or "阅读" in task["title"]:
                target["材料"] = "一篇完整现代文阅读材料，正文不少于 400 字、结构清晰、细节充分，设问紧扣文本内容。"
        if spec["base_card_id"] == "math" and kind == "short_answer":
            target["作答"] = "与已有题目在解法和目标上都要不同，不能只改系数或符号。每题只考一个核心问题，设问写入 stem，无挖空。除非教师要求，不拆小问。先选可行解再反推题设，回代全部条件，严格遵守指定函数类型。answers 只写结论，steps 只写关键算式和采分点，explanation 只用一句话概括方法，三者不重复。应用题必须给出每一阶段的起止条件，不得在解答中补入题干没有的假设。"
        if task.get("student_direction"):
            target["作答要求"] = task["student_direction"]
        if task.get("slots"):
            target["题位"] = [{k: v for k, v in slot.items() if k in ("no", "score", "part_points", "check_kind") or (k == "concept" and slot.get("topic") != "focus")}
                              for slot in task["slots"]]
        request["本次"].append(target)
    if material.get("dictated_words"):
        request["优先词汇"] = material["dictated_words"][:30]
    elif context and context[1]["words"]:
        request["优先词汇"] = [w["en"] for w in context[1]["words"][:24]]
    prior = [g["passage_body"][:68] for s in material["paper"]["sections"] for g in s["groups"] if g.get("passage_body")]
    if prior:
        request["避开已有材料的题材"] = prior[-8:]
    if previous := [q["stem"][:60] for q in questions(material)]:
        request["已有题目开头（避开相同条件和数据）"] = previous[-12:]
    return [{"role":"system", "content":batch_prompt(spec, batch)},
            {"role":"user", "content":json.dumps(request, ensure_ascii=False, separators=(",", ":"))}]


def _temporary_id():
    return -int(uuid4().hex[:12], 16)


def _english(db, client, task, group, points, *, subject_id="english"):
    from tutoros.spec_exam import _normalize_group, _save_parsed_chapters, _DEFAULT_DIRECTIONS
    kind = task["section_type"]
    qtype = _SECTION_QTYPE[kind]
    body, rows = group["passage"], group["questions"]
    if kind in {"word_bank", "translation", "grammar", "task_reading"}:
        if kind == "task_reading":
            from tutoros.spec_exam import SLOT_MARKER
            slots = [int(i) for i in SLOT_MARKER.findall(body)]
            required = min(4, len(rows))
            keys = [q["answers"][0] if len(q["answers"]) == 1 else "" for q in rows[:required]]
            if (slots != list(range(1, required+1)) or len(set(keys)) != required
                    or not all(k in tuple("ABCDE") for k in keys)):
                raise ValueError("选句空位须连续编号，每空对应一个不同的 A–E 字母。")
        elif len(rows) > 1 and not re.search(r"[.!?]\s+\S", body):
            raise ValueError("请提供连贯的多句短文，不能只给孤立单句。")
        if kind == "word_bank" and not group.get("word_bank"):
            from tutoros.spec_exam import bank_words
            if not bank_words(body, preserve_case=True):
                raise ValueError("缺少作答所需的 word_bank 词框。")
    try:
        if any("" in q["options"] for q in rows):
            raise ValueError("缺少必要选项。")
        parsed = _normalize_group(kind, group, points, subject_id=subject_id, score_each=task["score_each"])
    except (ValueError, TypeError, KeyError):
        if kind in _SHARED:
            raise
        # Keep independent draft rows editable when only bank metadata is missing.
        from tutoros.spec_exam import _solution_payload
        pid = _temporary_id() if body else None
        return [dict(id=_temporary_id(), revision=1, passage_id=pid, passage_body=body,
                     no=n if body else None, qtype=qtype, stem=q["stem"],
                     options=q["options"], answers=q["answers"], explanation=q["explanation"],
                     difficulty=2, points=[], source_kind="ai_original",
                     payload=_solution_payload(q, q["answers"], task["score_each"]) if qtype == "solution" else {}, trust="unverified",
                     verify_info={"origin":"paper_candidate", "paper_scope":"draft"})
                for n, q in enumerate(rows, 1)]
    chapter = dict(task, qtype=qtype, groups=[parsed], student_direction=_DEFAULT_DIRECTIONS[kind])
    _, by_id = _save_parsed_chapters(db, client, [chapter], subject_id=subject_id)
    return list(by_id.values())


def _subject_item(db, spec, row, slot):
    from tutoros.general_exam import _item
    from tutoros.subject_rules import normalize_option
    if spec["check_switches"].get("strict_option_latex"):
        row["options"] = [normalize_option(opt, chemistry=spec["base_card_id"] in ("chemistry","zj_science"))
                          for opt in row["options"]]
    row["no"] = slot["no"]
    kind = slot["kind"]
    lines = slot.get("lines") if slot.get("lines") is not None else (6 if kind == "solution" else 0)
    try:
        if "" in row["options"]:
            raise ValueError("缺少必要选项。")
        if spec["base_card_id"] == "math":
            from tutoros.math_exam import validate_item
            item = validate_item(row, slot, defer_figure=True)
        else:
            item = _item(row, dict(slot, type=kind, lines=lines), spec, defer_figure=True)
    except (TypeError, ValueError, KeyError, IndexError):
        # Preserve the surface and key for the shared local checker, including hard errors.
        payload = dict(work_lines=lines, source_tier="original", content=[])
        item = dict(no=slot["no"], qtype=kind, points_value=slot["score"], payload=payload,
                    stem=row["stem"], answers=row["answers"], options=row["options"], explanation=row["explanation"])
    # Keep binding outside the legacy metadata fallback so failed declarations survive.
    bind(db, spec["subject_id"], item["payload"], row, sanitize=True)
    has_scoring = row.get("steps") or row.get("rubric") or (row.get("payload") or {}).get("rubric")
    if kind == "solution" and has_scoring and (spec["base_card_id"] == "math" or not item["payload"].get("rubric")):
        from tutoros.spec_exam import _solution_payload
        scoring = _solution_payload(row, row["answers"], slot["score"])
        item["payload"].pop("rubric", None)
        item["payload"].update({k: scoring[k] for k in ("rubric", "score_warning", "points_value", "subparts") if k in scoring})
    if isinstance(row.get("verification"), dict):
        item["payload"].setdefault("verification", row["verification"])
    if row.get("chemical_equation"):
        item["chemical_equation"] = row["chemical_equation"]
    return dict(item, section=slot["section"], source_kind="ai_original")


def _copy_slots(item, source):
    if source.get("parts") or source.get("question") or source.get("answer_area"):
        item["payload"] = item.get("payload") or {}
    if source.get("parts"):
        item["payload"].setdefault("subparts", source["parts"])
    for key in ("question", "answer_area"):
        if source.get(key):
            item.setdefault("payload", {})[key] = source[key]


def _read_section(db, client, material, task, section, context):
    spec, kind = material["resolved_spec"], task["section_type"]
    rows, errors = [], []
    slots = {slot["no"]: slot for slot in task.get("slots", [])}
    remaining = list(task.get("group_sizes") or [task["count"]])
    for group in normalize_groups(section, kind):
        if has_meta_talk(group["passage"]) or has_meta_talk(group.get("task_options")):
            errors.append("共享材料含模型修改草稿。")
            continue
        if (kind in _SHARED or task.get("shared_text")) and not group["passage"]:
            errors.append("缺少共享材料，请补出本题组。")
            continue
        if kind in _SHARED or task.get("shared_text"):
            size = len(group["questions"])
            if size not in remaining:
                errors.append(f"请一次给足整篇小题，勿拆篇：{group['passage'][:48]}")
                continue
            remaining.remove(size)
        else:
            group["questions"] = group["questions"][:task["count"]-len(rows)]
        if not group["questions"]:
            continue
        if kind in {"choice", "reading"}:
            from itertools import chain
            from tutoros.print_rules import balance_choices
            balance_choices(group["questions"], chain(questions(material, task["index"]), rows))
        if context:
            parts = [group] if group["passage"] else [dict(group, questions=[q]) for q in group["questions"]]
            for part in parts:
                try:
                    if has_meta_talk(part["questions"]):
                        raise ValueError("题目或解析含模型修改草稿。")
                    saved = _english(db, client, task, part, context[0], subject_id=spec["subject_id"])
                    for item, source in zip(saved, part["questions"]):
                        _copy_slots(item, source)
                        item["payload"] = item.get("payload") or {}
                        bind(db, spec["subject_id"], item["payload"], source, sanitize=True)
                    bind_passage(db, spec["subject_id"], part, saved)
                    rows.extend(saved)
                except (ValueError, TypeError, KeyError) as exc:
                    errors.append(str(exc))
        else:
            passage = group["passage"]
            has_group_figure = bool(group.get("passage_payload"))
            pid = _temporary_id() if (passage or has_group_figure) else None
            saved = []
            failed = False
            for q in group["questions"]:
                if not slots:
                    break
                slot = slots.pop(q["no"] if q["no"] in slots else next(iter(slots)))
                try:
                    item = _subject_item(db, spec, q, slot)
                except ValueError as exc:
                    errors.append(str(exc))
                    failed = True
                    continue
                _copy_slots(item, q)
                if pid:
                    item.update(passage_body=passage, passage_id=pid)
                saved.append(item)
            if (passage or has_group_figure) and saved:
                if failed:
                    continue
                try:
                    bind_passage(db, spec["subject_id"], group, saved)
                except ValueError as exc:
                    errors.append(str(exc))
                    continue
            rows.extend(saved)
    return rows, errors


def _ask(db, client, material, batch, context):
    messages = _messages(material, batch, context)
    tick = monotonic()
    log = {"sections":[s["index"] for s in batch], "system_chars":len(messages[0]["content"]),
           "requested":sum(s["count"] for s in batch)}
    material.setdefault("generation_batches", []).append(log)
    try:
        spec = material["resolved_spec"]
        use_reasoning = (
            spec["base_card_id"] in ("math", "zj_science", "physics", "chemistry")
            or any(t["section_type"] == "short_answer" for t in batch)
        )
        reply = client.chat(messages, purpose="free_paper_fill",
                            max_tokens=16384 if use_reasoning else 8192,
                            temperature=0.45, reasoning=use_reasoning)
        log.update(prompt_tokens=reply.prompt_tokens, completion_tokens=reply.completion_tokens)
        truncated = getattr(reply, "finish_reason", "") == "length"
        if truncated:
            log["truncated"] = True
        try:
            sections = decode(reply.content, truncated=truncated)
            parse_error = None
        except ValueError as exc:
            sections, parse_error = [], str(exc)
    finally:
        log["seconds"] = round(monotonic()-tick, 3)
    for task in batch:
        candidates = [i for i, s in enumerate(sections) if not s.get("section_type")
                      or _canonical_section_type(s["section_type"]) == task["section_type"]]
        matching = next((i for i in candidates if str(sections[i].get("index")) == str(task["index"])), None)
        if matching is None:
            matching = next((i for i in candidates if sections[i].get("index") is None), None)
        if matching is None:
            task["_response"] = reply.content
            yield task, [], [parse_error or "没有收到对应题型的题目。"]
            continue
        section = sections.pop(matching)
        task["_response"] = json.dumps(section, sort_keys=True, ensure_ascii=False)
        rows, errors = _read_section(db, client, material, task, section, context)
        log["received"] = log.get("received", 0) + len(rows)
        yield task, rows, errors


# Serialize only stock claims within a batch. Never hold a lock during model calls.
_STOCK_LOCKS = tuple(Lock() for _ in range(32))


def _claimed(db, batch, subject):
    if not batch:
        return set()
    with connection(db) as conn:
        rows = conn.execute("""
            SELECT j.result FROM job_items i JOIN jobs j
            ON j.id=json_extract(i.result_json, '$.paper_id')
            WHERE i.job_id=? AND i.seq_no<>? AND j.subject_id=? AND j.result IS NOT NULL
        """, (*batch, subject)).fetchall()
    return {q["id"] for row in rows
            for q in questions(json.loads(row[0])["material"]) if q.get("id")}


def _stock(db, params, material, task, pool):
    if pool is not None:
        return english_rows(material, pool, task["index"], task["count"])
    return local_rows(db, params, material, task["slots"])


def _insert(material, index, rows):
    from tutoros.paper_layout import _scale_math
    section = material["resolved_spec"]["sections"][index]
    for q in rows:
        _scale_math(q, q.get("points_value", section["score_each"]))
    target = material["paper"]["sections"][index]["groups"]
    target.extend(groups(rows))
    if material["resolved_spec"]["base_card_id"] != "english":
        target.sort(key=lambda g: g["questions"][0]["no"])


def _save(db, params, material):
    from tutoros.paper_draft import refresh_draft
    refresh_draft(material, db_path=db)
    if job := params.get("_worker_job_id"):
        result = json.dumps({"summary": material["title"], "material": material}, ensure_ascii=False)
        with connection(db) as conn:
            if params.get("_batch_item"):
                job_id, number = params["_batch_item"]
                preview = {"paper_id":job, "exam_title":material["title"], "subject_id":material["subject_id"],
                           "draft_status": material["draft_status"]}
                conn.execute("UPDATE job_items SET result_json=? WHERE job_id=? AND seq_no=? AND status='RUNNING'",
                             (json.dumps(preview, ensure_ascii=False), job_id, number))
            conn.execute("UPDATE jobs SET result=? WHERE id=? AND status='running'", (result, job))


def _dictation_rows(material, index, context):
    spec = material["resolved_spec"]
    section = spec["sections"][index]
    words = list((context[1].get("words") if context else None) or [])
    if not words:
        return []
    brief = spec.get("brief") or ""
    if re.search(r"前[一]?半", brief):
        words = words[: (len(words) + 1) // 2]
    elif re.search(r"后[一]?半", brief):
        words = words[(len(words) + 1) // 2 :]
    elif section.get("count") and section["count"] < len(words):
        words = words[: section["count"]]
    days = 2 if re.search(r"两\s*天|2\s*天|分\s*天", brief) and len(words) >= 2 else 1
    split_at = (len(words) + 1) // 2 if days == 2 else len(words)
    rows = []
    for idx, w in enumerate(words):
        day_tag = f"[Day {1 if idx < split_at else 2}] " if days == 2 else ""
        pos = f"（{w['pos']}）" if w.get("pos") else ""
        zh = w.get("zh") or w.get("cn") or ""
        rows.append({
            "id": None,
            "revision": 1,
            "qtype": "fill",
            "section": index,
            "stem": f"{day_tag}默写英文：{zh}{pos} ____",
            "options": [],
            "answers": [w["en"]],
            "explanation": f"{w['en']} {w.get('pos', '')} {zh}".strip(),
            "points_value": section["score_each"],
            "source": "单元词表",
            "trust": "teacher",
        })
    section["count"] = len(rows)
    if index < len(material["paper"]["sections"]):
        material["paper"]["sections"][index]["count"] = len(rows)
    material["dictated_words"] = [w["en"] for w in words]
    return rows


def _same_focus(a, b):
    """Require shared distinctive facts, not just a topic or a sentence template."""
    from tutoros.paper_stock import normalized_stem_key
    if a.get("passage_id") or b.get("passage_id"):
        return False
    def facts(q):
        stem = q.get("stem") or ""
        answers = q.get("answers") or []
        if q.get("options") and len(answers) == 1 and answers[0] in list("ABCDE")[:len(q["options"])]:
            answers = [q["options"][ord(answers[0]) - 65]]
        quotes = set(re.findall(r'[“「《"]([^”」》"\n]{2,24})[”」》"]', stem))
        keys = {key for key in map(normalized_stem_key, answers) if len(key) >= 4}
        return normalized_stem_key(stem), quotes, keys
    left, lquotes, lkeys = facts(a)
    right, rquotes, rkeys = facts(b)
    shared = {term for term in lquotes | rquotes if term in left and term in right}
    if len(shared) >= 2 and (lkeys & rkeys or any(k in right for k in lkeys) or any(k in left for k in rkeys)):
        return True
    return bool(lkeys & rkeys and len(left) >= 24 and left[:24] == right[:24])


def _filter_valid_rows(db, material, rows, notes):
    """Use the export verdict and admit inseparable passage groups atomically."""
    from tutoros.paper_draft import _errors
    from tutoros.paper_stock import normalized_stem_key, passage_key

    prior = list(questions(material))
    seen = {normalized_stem_key(q.get("stem")) for q in prior if not q.get("passage_body")}
    bodies = {passage_key(q["passage_body"]) for q in prior if q.get("passage_body")}
    accepted = []
    for group in groups(rows):
        keys = set()
        problems = []
        body = passage_key(group["passage_body"])
        if body and body in bodies:
            problems.append("共享材料重复，请更换全文：" + group["passage_body"][:68])
        shared = passage_payload(group["questions"][0])
        for row in group["questions"]:
            problems.extend(_errors(row, material["resolved_spec"], db, shared=shared))
            key = normalized_stem_key(row.get("stem"))
            if body and key:
                key = (key, tuple(sorted(row.get("options") or [])))
            if key and (key in seen or key in keys):
                problems.append("题干与卷内已有题目重复。")
            keys.add(key)
        if problems:
            notes.extend(dict.fromkeys(problems))
        else:
            if body:
                bodies.add(body)
            else:
                seen.update(keys)
            accepted.extend(group["questions"])
    return accepted


def _accept_response(db, params, material, task, rows, notes):
    accepted = _filter_valid_rows(db, material, rows, notes)
    _insert(material, task["index"], accepted)
    material["generation_errors"].extend(f"{task['title']}：{note}" for note in notes)
    _save(db, params, material)
    return accepted


def generate_paper(db, client, params, progress, redact):
    progress("正在解析本次卷面要求")
    if material := params.pop("_checkpoint", None):
        material["generating"] = False
        material["generation_errors"].append("上次生成中断，已恢复保存的内容。")
        _save(db, params, material)
        return material
    spec = resolve_spec(db, None if params.get("source_mode") == "only" else client, params, redact)
    material = skeleton(spec)
    material["source_mode"] = params.get("source_mode", "prefer")
    material["pack_ref"] = params.get("pack_ref")
    _save(db, params, material)
    errors = material["generation_errors"]
    context = english_context(db, params, material) if spec["base_card_id"] == "english" else None
    for i, sec in enumerate(spec["sections"]):
        if sec["section_type"] == "vocab_dictation" and spec["base_card_id"] == "english":
            if rows := _dictation_rows(material, i, context):
                _insert(material, i, rows)
                _save(db, params, material)
            else:
                errors.append(f"{sec['title']}：未匹配到单元词表，请在要求中写明单元（如七年级上册 Unit 5）。")
    source = params.get("source_mode", "prefer")
    sources = params.get("math_sources") or ["bank", "original"]
    if source != "new" and params.get("bank_constraints") is not None:
        from tutoros.advanced_stock import select
        locked = set(params["bank_constraints"].get("keep_question_ids") or [])
        for i, picked in select(db, params, material).items():
            accepted = _filter_valid_rows(db, material, picked, errors)
            if locked.intersection(q["id"] for q in picked) - {q["id"] for q in accepted}:
                raise ValueError("锁定题存在重复或题面错误，请核对后再组卷。" + "；".join(errors))
            _insert(material, i, accepted)
            _save(db, params, material)
    elif source != "new" and (spec["base_card_id"] != "math" or "bank" in sources):
        progress("正在从本地题库选取完整题组")
        pool = english_pool(db, params, spec, context) if context else None
        batch_id = params.get("_batch_item")
        lock = _STOCK_LOCKS[hash(batch_id[0]) % len(_STOCK_LOCKS)] if batch_id else nullcontext()
        with lock:
            claimed = _claimed(db, batch_id, spec["subject_id"])
            if claimed and pool:
                # Retain the trust hierarchy, prefer unused whole groups within each tier.
                pool.sort(key=lambda group: (any(q["trust"] == "unverified" for q in group),
                                             any(q["id"] in claimed for q in group)))
            for i in range(len(spec["sections"])):
                if spec["sections"][i]["section_type"] == "vocab_dictation":
                    continue
                for task in _tasks(material, i):
                    picked = _stock(db, {**params, "_claimed": claimed}, material, task, pool)
                    if picked:
                        picked = _filter_valid_rows(db, material, picked, errors)
                        for q in picked:
                            if q.get("id") in claimed:
                                q["batch_repeat"] = True
                        _insert(material, i, picked)
                        _save(db, params, material)
    material["stock_count"] = sum(1 for _ in questions(material))
    if unknown := spec.get("unknown_grade_count"):
        errors.append(f"题库有 {unknown} 题未标明年级，" + ("同步选题已排除。" if spec["strict_scope"] else "请核对适用范围。"))
    if source == "only":
        if not material["stock_count"]:
            errors.append("题库没有匹配的完整题组，请调整范围或题型。")
        elif spec["flexible_stock"]:
            selected = [(s, part) for s, part in zip(spec["sections"], material["paper"]["sections"]) if part["groups"]]
            spec["sections"], material["paper"]["sections"] = map(list, zip(*selected))
            for s, part in selected:
                rows = [q for group in part["groups"] for q in group["questions"]]
                s["count"] = len(rows)
                if "passages" in s:
                    s["passages"] = len(part["groups"])
                if s.get("slots"):
                    s["slots"] = [slot for slot in s["slots"] if slot["no"] in {q["no"] for q in rows}]
            spec["total"] = round(sum(q["points_value"] for q in questions(material)), 2)
    if spec["base_card_id"] == "math" and source == "prefer" and "locked" in sources:
        from tutoros.math_sources import fill_from_bank
        for i in range(len(spec["sections"])):
            for task in _tasks(material, i):
                items = {q["no"]:q for q in questions(material)}
                try:
                    fill_from_bank(db, client, task["slots"], items, ["locked"], spec["brief"])
                except (ValueError, LLMError) as exc:
                    errors.append(str(exc))
                    break
                picked = [dict(items[s["no"]], section=i) for s in task["slots"] if s["no"] in items]
                _insert(material, i, _filter_valid_rows(db, material, picked, errors))
                _save(db, params, material)
    if source != "only" and (spec["base_card_id"] != "math" or "original" in sources):
        tasks = [t for i in range(len(spec["sections"]))
                 if spec["sections"][i]["section_type"] != "vocab_dictation"
                 for t in _tasks(material, i)]
        batches = list(_batches(tasks, math=spec["base_card_id"] == "math"))
        budget = getattr(client, "exam_budget", None)
        limit = 15 if spec["paper_mode"] == "full" else 5

        def calls_left():
            return budget.remaining() if budget else limit - len(material.get("generation_batches", []))

        from collections import deque
        queue = deque(batches)
        while queue and calls_left() > 0:
            batch = queue.popleft()
            label = "、".join(t["title"] for t in batch)
            progress("正在补题 · " + label)
            try:
                for task, rows, notes in _ask(db, client, material, batch, context):
                    accepted = _accept_response(db, params, material, task, rows, notes)
                    need = task["count"] - len(accepted)
                    if not need:
                        # If teacher explicitly requested a diagram and the paper still has 0 figures,
                        # run at most 1 targeted 1-question replacement retry on a standalone task.
                        if (
                            spec["base_card_id"] in ("math", "physics", "zj_science")
                            and not task.get("_diagram_retried")
                            and not task.get("shared_text")
                            and task["section_type"] in ("short_answer", "choice")
                            and len(accepted) >= 1
                            and calls_left() > 0
                            and re.search(r"配图|画图|受力图|函数图|图像|几何图|示意图|图示|带图|附图", f"{spec.get('brief') or ''} {section_brief(spec, [task])}")
                            and not any(
                                (q.get("payload") or {}).get("diagram_spec")
                                or any(isinstance(b, dict) and b.get("type") == "image" for b in ((q.get("payload") or {}).get("content") or []))
                                for q in questions(material)
                            )
                        ):
                            sec_groups = material["paper"]["sections"][task["index"]]["groups"]
                            if sec_groups and sec_groups[-1].get("questions"):
                                dropped = sec_groups[-1]["questions"].pop()
                                if not sec_groups[-1]["questions"]:
                                    sec_groups.pop()
                                retry_fig = dict(
                                    task,
                                    count=1,
                                    _diagram_retried=True,
                                    feedback=["本卷尚未生成任何配图，请为本题提供合法的 diagram 对象与 diagram_alt（顶层键为 kind），严禁填 null。"],
                                )
                                if "slots" in task:
                                    retry_fig["slots"] = [s for s in task["slots"] if s["no"] == dropped.get("no")] or task["slots"][-1:]
                                queue.append([retry_fig])
                        continue
                    failure = (task.pop("_response", ""), tuple(notes))
                    if not accepted and failure == task.get("_last_failure"):
                        errors.append(f"{task['title']}连续返回相同问题，已保留现有题目。")
                        continue
                    retry = dict(task, count=need, feedback=list(dict.fromkeys(notes))[:4],
                                 _last_failure=None if accepted else failure)
                    if "slots" in task:
                        used = {q["no"] for q in accepted}
                        retry["slots"] = [s for s in task["slots"] if s["no"] not in used]
                    if task.get("group_sizes"):
                        sizes = list(task["group_sizes"])
                        for group in groups(accepted):
                            sizes.remove(len(group["questions"]))
                        retry.update(group_sizes=sizes, passages=len(sizes))
                    queue.append([retry])
            except (ValueError, LLMError, TimeoutError, ConnectionError) as exc:
                errors.append(f"{label}：{exc}")
                if isinstance(exc, (LLMError, TimeoutError, ConnectionError)):
                    break
    material["generating"] = False
    _save(db, params, material)
    return material


def _change(db, params, material, chapter, stock, replacing=None):
    material = deepcopy(material)
    spec = material["resolved_spec"]
    context = english_context(db, params, material) if spec["base_card_id"] == "english" else None
    pool = english_pool(db, params, spec, context) if context and stock else None
    client = PaperClient(db, {**params, "source_mode":"new"})
    result, errors = [], []
    for task in _tasks(material, chapter, replacing=replacing):
        if stock:
            rows = _stock(db, params, material, task, pool)
        else:
            _, rows, notes = next(_ask(db, client, material, [task], context))
            errors.extend(notes)
        rows = _filter_valid_rows(db, material, rows, errors)
        _insert(material, chapter, rows)
        result.extend(rows)
    if not result or replacing and len(result) != len(replacing):
        raise ValueError("；".join(errors) or ("题库没有符合要求的完整题组。" if stock else "未返回完整题组，原题已保留。"))
    return result


def replace_group(db_path, params, material, chapter, slot, *, stock):
    rows = list(questions(material, chapter))
    if not 0 <= slot < len(rows):
        raise ValueError("这个题位已变化，请重新打开草稿。")
    q = rows[slot]
    affected = [x for x in rows if x.get("passage_id") == q["passage_id"]] if q.get("passage_id") else [q]
    return _change(db_path, params, material, chapter, stock, affected)


def fill_section(db_path, params, material, chapter, *, stock=False):
    return _change(db_path, params, material, chapter, stock)


def restore_checkpoint(conn, job_id, message):
    """Keep saved work when the task stops between batches. Never reissue completed requests."""
    from tutoros.students import timestamp
    row = conn.execute("SELECT result FROM jobs WHERE id=? AND kind='free_prep'", (job_id,)).fetchone()
    if not row or not row["result"]:
        return None
    data = json.loads(row["result"])
    m = data.get("material") or {}
    if "paper" not in m:
        return None
    m["generating"] = False
    m["generation_errors"].append(message)
    from tutoros.paper_draft import refresh_draft
    refresh_draft(m)
    conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE id=?",
                 (json.dumps(data, ensure_ascii=False), timestamp(), job_id))
    return m
