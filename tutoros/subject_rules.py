"""Per-subject teaching preferences and the prompt shared by editor and generator."""
import json
import re
from datetime import datetime, timezone

from backend.app.services.subject_specs import ROOT, SUBJECTS, _card, resolve_subject
from tutoros.database import connection
from tutoros.subjects import require_subject

BLOCKS = ("blueprint", "constraints", "distractors", "rubric", "style_prefs", "exemplars")
SCIENCE = {"math", "physics", "chemistry", "zj_science"}
BLUEPRINT_SECTION_TYPES = (
    "reading", "task_reading", "task", "cloze", "word_bank",
    "translation", "chinese_cue", "grammar", "vocab_dictation",
    "choice", "fill", "short_answer", "solution", "writing",
)
_BLUEPRINT_SECTION_LABELS = {
    "reading": "阅读理解",
    "task_reading": "任务型阅读",
    "task": "任务型阅读",
    "cloze": "完形填空",
    "word_bank": "选词填空",
    "translation": "段落翻译",
    "chinese_cue": "段落翻译",
    "grammar": "语法填空",
    "vocab_dictation": "单词默写",
    "choice": "选择题",
    "fill": "填空题",
    "short_answer": "解答与材料题",
    "solution": "解答与材料题",
    "writing": "书面表达",
}
DEFAULT_EXAM_BLUEPRINTS = {
    "english": [
        {"title": "阅读理解", "section_type": "reading", "count": 15, "score_each": 2,
         "instruction": "共 4 篇完整短文（A-D 篇），每题四选一，由易至难。"},
        {"title": "任务型阅读", "section_type": "task_reading", "count": 5, "score_each": 2,
         "instruction": "1 篇完整短文，含 4 处五选四配对空与 1 道限 15 词简答题。"},
        {"title": "完形填空", "section_type": "cloze", "count": 15, "score_each": 1,
         "instruction": "1 篇完整短文，正文设 15 个空，每空四选一。"},
        {"title": "选词填空", "section_type": "word_bank", "count": 5, "score_each": 1,
         "instruction": "5 选 5，词框 5 个原词用 | 分隔，每词限用一次，按语境适当变形。"},
        {"title": "段落翻译", "section_type": "translation", "count": 10, "score_each": 1,
         "instruction": "以一段连贯短文形式，根据括号内中文提示填词。"},
        {"title": "语法填空", "section_type": "grammar", "count": 10, "score_each": 1,
         "instruction": "1 篇完整短文，混合括号给词空与无提示空。"},
        {"title": "书面表达", "section_type": "writing", "count": 1, "score_each": 20,
         "instruction": "写清情境、要点与词数要求，附分项评分标准与参考范文。"},
    ],
    "math": [
        {"title": "选择题", "section_type": "choice", "count": 10, "score_each": 3,
         "instruction": "每题四选一，侧重基础概念、图像性质与综合判断。"},
        {"title": "填空题", "section_type": "fill", "count": 6, "score_each": 3,
         "instruction": "每题设清晰作答空位，要求结果最简且格式规范。"},
        {"title": "解答题", "section_type": "short_answer", "count": 8, "score_each": 9,
         "instruction": "写出完整推理、证明或计算步骤，附分步采分标准。"},
    ],
    "zj_social": [
        {"title": "选择题", "section_type": "choice", "count": 20, "score_each": 2,
         "instruction": "用题干内的文字、数据或史料提问，每题四选一。"},
        {"title": "材料分析题", "section_type": "short_answer", "count": 5, "score_each": 12,
         "instruction": "结合材料与所学知识分点作答，说明采分要点。"},
    ],
    "zj_science": [
        {"title": "选择题", "section_type": "choice", "count": 10, "score_each": 3,
         "instruction": "兼顾物理、化学、生物、地球科学，情境中给足数据与单位。"},
        {"title": "填空题", "section_type": "fill", "count": 5, "score_each": 4,
         "instruction": "用化学式或数量关系设空，逐空标出答题单位要求。"},
        {"title": "实验探究题", "section_type": "short_answer", "count": 2, "score_each": 10,
         "instruction": "列出实验组、对照组和观测结果，分问考查证据与结论。"},
        {"title": "计算题", "section_type": "short_answer", "count": 3, "score_each": 10,
         "instruction": "给出原始条件，列出公式、代入、单位和分步评分。"},
    ],
    "physics": [
        {"title": "选择题", "section_type": "choice", "count": 12, "score_each": 3,
         "instruction": "考查物理概念、规律理解与图像分析，每题四选一。"},
        {"title": "填空题", "section_type": "fill", "count": 8, "score_each": 2,
         "instruction": "涉及物理量计算时在题干写明所需单位或精度。"},
        {"title": "实验与计算解答题", "section_type": "short_answer", "count": 6, "score_each": 8,
         "instruction": "包含实验探究与综合计算，列出公式代入与分步评分标准。"},
    ],
    "chemistry": [
        {"title": "选择题", "section_type": "choice", "count": 15, "score_each": 3,
         "instruction": "考查物质性质、实验操作与化学用语，每题四选一。"},
        {"title": "填空与推断题", "section_type": "fill", "count": 5, "score_each": 5,
         "instruction": "化学式与方程式使用规范符号与反应条件。"},
        {"title": "实验探究与计算题", "section_type": "short_answer", "count": 3, "score_each": 10,
         "instruction": "涵盖实验装置分析、物质转化与定量计算，附分步评分。"},
    ],
    "chinese": [
        {"title": "积累与运用", "section_type": "fill", "count": 6, "score_each": 3,
         "instruction": "涵盖字音字形、词语运用及古诗文名句默写。"},
        {"title": "现代文阅读", "section_type": "short_answer", "count": 6, "score_each": 5,
         "instruction": "提供完整文学类或实用类文本，附阅读理解与赏析设问。"},
        {"title": "古诗文阅读", "section_type": "short_answer", "count": 4, "score_each": 4,
         "instruction": "结合古诗词与文言文片段，考查实词理解、翻译与鉴赏。"},
        {"title": "名著阅读", "section_type": "short_answer", "count": 2, "score_each": 3,
         "instruction": "围绕经典名著核心情节与人物形象设问。"},
        {"title": "书面表达", "section_type": "writing", "count": 1, "score_each": 50,
         "instruction": "明确文体、字数要求与分项评分标准，附参考范文。"},
    ],
    "generic": [
        {"title": "选择题", "section_type": "choice", "count": 10, "score_each": 3,
         "instruction": "每题四选一，聚焦当前范围核心概念与判断。"},
        {"title": "填空题", "section_type": "fill", "count": 10, "score_each": 2,
         "instruction": "题干留出作答空位，给出完整可接受答案。"},
        {"title": "解答与材料题", "section_type": "short_answer", "count": 5, "score_each": 10,
         "instruction": "给出完整材料与设问，附分点采分标准。"},
    ],
    "biology": [
        {"title": "选择题", "section_type": "choice", "count": 20, "score_each": 2,
         "instruction": "围绕生命观念、实验探究与生理机制设题，每题四选一。"},
        {"title": "综合材料题", "section_type": "short_answer", "count": 5, "score_each": 12,
         "instruction": "结合实验数据或情境分析作答，附分步评分要点。"},
    ],
    "politics": [
        {"title": "选择题", "section_type": "choice", "count": 20, "score_each": 2,
         "instruction": "结合法治、道德与国情材料设题，每题四选一。"},
        {"title": "材料分析题", "section_type": "short_answer", "count": 5, "score_each": 12,
         "instruction": "结合情境材料与核心观点分点作答，附采分标准。"},
    ],
    "history": [
        {"title": "选择题", "section_type": "choice", "count": 20, "score_each": 2,
         "instruction": "依据史实与史料情境设题，每题四选一。"},
        {"title": "史料分析题", "section_type": "short_answer", "count": 5, "score_each": 12,
         "instruction": "结合图文史料提取信息并论证观点，附采分标准。"},
    ],
    "geography": [
        {"title": "选择题", "section_type": "choice", "count": 20, "score_each": 2,
         "instruction": "结合区域认知与人地关系材料设题，每题四选一。"},
        {"title": "综合分析题", "section_type": "short_answer", "count": 5, "score_each": 12,
         "instruction": "围绕区域特征与地理过程综合设问，附采分要点。"},
    ],
}
OPTION_STYLE = "题干和选项中的幂、分式、根号、化学式均使用 $...$ 包围的标准 LaTeX。"
PRIORITY_IRON_RULE = (
    "【三层优先级铁律】\n"
    "1. 第一优先级（最高）：老师「本卷具体要求」明确指定的题型、题量、顺序、词汇范围与特殊要求无条件覆盖默认规范；\n"
    "2. 第二优先级：未提及部分严格遵循「学科宪法」与「默认出题规范」；\n"
    "3. 第三优先级：严守答案唯一、无图不强引、学生卷不泄露答案。"
)
ENGLISH_DEFAULT_EXAM_SPEC = (
    "英语默认出题规范（语法三大项默认顺序）："
    "1. 选词填空（5 选 5，词框选词并用适当形式填空）；"
    "2. 段落翻译（10 题，以一段话形式根据括号内中文提示填词）；"
    "3. 语法填空（10 题，完整短文混合给词空与无提示空）。"
)
CHECK_SQL = """CREATE TABLE IF NOT EXISTS subject_rule_overrides(
 subject_id TEXT PRIMARY KEY REFERENCES subjects(id), base_card_id TEXT NOT NULL,
 custom_notes TEXT NOT NULL, block_overrides TEXT NOT NULL, check_switches TEXT NOT NULL,
 updated_at TEXT NOT NULL)"""


HIGH_SCHOOL_BLUEPRINTS = {
    "math": [
        {"title": "单项选择题", "section_type": "choice", "count": 8, "score_each": 5,
         "instruction": "浙江新高考单选，每题四选一，覆盖集合、函数、向量、立体几何、解析几何与数列概率。"},
        {"title": "多项选择题", "section_type": "choice", "count": 3, "score_each": 6,
         "instruction": "每题四个选项，考察综合推理与图像性质辨析，选对得满分、部分选对得部分分。"},
        {"title": "填空题", "section_type": "fill", "count": 3, "score_each": 5,
         "instruction": "每题设清晰作答空位，结果最简且格式规范。"},
        {"title": "解答题", "section_type": "short_answer", "count": 5, "score_each": 15,
         "instruction": "涵盖解三角形/数列、立体几何、概率统计、圆锥曲线与导数压轴，附分步采分标准。"},
    ],
    "english": [
        {"title": "阅读理解", "section_type": "reading", "count": 15, "score_each": 2.5,
         "instruction": "共 4 篇完整短文（A-D 篇），每题四选一，考察细节、推理、词义与主旨。"},
        {"title": "七选五", "section_type": "task_reading", "count": 5, "score_each": 2.5,
         "instruction": "1 篇完整短文设 5 处段内/段首空，提供 7 个备选句。"},
        {"title": "完形填空", "section_type": "cloze", "count": 15, "score_each": 1,
         "instruction": "1 篇完整叙事短文，设 15 个空，每空四选一。"},
        {"title": "语法填空", "section_type": "grammar", "count": 10, "score_each": 1.5,
         "instruction": "1 篇完整短文，混合给词提示空与无提示词空。"},
        {"title": "应用文写作", "section_type": "writing", "count": 1, "score_each": 15,
         "instruction": "约 80 词交际应用文，要点齐全、语言得体，附参考范文。"},
        {"title": "读后续写", "section_type": "writing", "count": 1, "score_each": 25,
         "instruction": "提供约 350 词故事前文与两段首句，续写约 150 词，保持人物与情节连贯。"},
    ],
    "physics": [
        {"title": "单项选择题", "section_type": "choice", "count": 10, "score_each": 3,
         "instruction": "浙江高考物理单选，覆盖运动、受力、能量动量、电磁与近代物理。"},
        {"title": "多项选择题", "section_type": "choice", "count": 3, "score_each": 4,
         "instruction": "综合图像、实验原理与临界分析，每题四个选项。"},
        {"title": "非选择题（实验与计算）", "section_type": "short_answer", "count": 5, "score_each": 12,
         "instruction": "含力学/电学实验探究与综合计算题，写明已知常量、公式代入、单位与分步评分。"},
    ],
}


def default_exam_blueprint(base, stage=""):
    if base not in SUBJECTS:
        raise ValueError("请选择内置底座。")
    if stage and ("高" in str(stage)) and base in HIGH_SCHOOL_BLUEPRINTS:
        return [dict(item) for item in HIGH_SCHOOL_BLUEPRINTS[base]]
    source = DEFAULT_EXAM_BLUEPRINTS.get(base, DEFAULT_EXAM_BLUEPRINTS["generic"])
    return [dict(item) for item in source]


def normalize_exam_blueprint(raw):
    if not isinstance(raw, list) or len(raw) > 30:
        raise ValueError("标准整卷蓝图须为最多 30 个大题的列表。")
    normalized = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ValueError(f"蓝图第 {index} 大题格式无效。")
        section_type = str(item.get("section_type") or "").strip()
        if section_type not in BLUEPRINT_SECTION_TYPES:
            raise ValueError(f"蓝图第 {index} 大题题型无效：{section_type}")
        title = str(item.get("title") or "").strip() or _BLUEPRINT_SECTION_LABELS[section_type]
        if len(title) > 80:
            raise ValueError(f"蓝图第 {index} 大题名称最多 80 字。")
        count = item.get("count")
        if type(count) is not int or not 1 <= count <= 100:
            raise ValueError(f"蓝图第 {index} 大题题量须为 1～100 的整数。")
        score_each = item.get("score_each")
        if type(score_each) not in (int, float) or score_each < 0 or score_each > 200:
            raise ValueError(f"蓝图第 {index} 大题每题分值无效。")
        rounded = round(float(score_each), 2)
        score_val = int(rounded) if rounded.is_integer() else rounded
        instruction = str(item.get("instruction") or "").strip()
        if len(instruction) > 500:
            raise ValueError(f"蓝图第 {index} 大题形式说明最多 500 字。")
        normalized.append({
            "title": title,
            "section_type": section_type,
            "count": count,
            "score_each": score_val,
            "instruction": instruction,
        })
    return normalized


def defaults(base):
    if base not in SUBJECTS:
        raise ValueError("请选择内置底座。")
    return {"base_card_id": base, "custom_notes": "", "block_overrides": {},
            "exam_blueprint": default_exam_blueprint(base),
            "check_switches": {"arithmetic_check": base in SCIENCE, "chem_balance_check": base in {"chemistry","zj_science"},
                               "orphan_figure_check": True, "strict_option_latex": base in SCIENCE}}


def read_rules(db, subject, *, reference=None):
    with connection(db) as conn:
        name = require_subject(conn, subject)["name"] if subject != "english" else subject
        row = conn.execute("SELECT * FROM subject_rule_overrides WHERE subject_id=?", (subject,)).fetchone()
    from tutoros.subject_packs import active_pack
    pack = active_pack(db, subject, reference=reference, allow_unregistered=(subject == "english" and reference is None))
    data = defaults(row["base_card_id"] if row else resolve_subject(name))
    if row:
        data.update(dict(row))
        overrides = json.loads(row["block_overrides"])
        raw_blueprint = overrides.pop("exam_blueprint", None)
        data["block_overrides"] = overrides
        data["check_switches"] = json.loads(row["check_switches"])
        if raw_blueprint is not None:
            parsed_bp = json.loads(raw_blueprint) if isinstance(raw_blueprint, str) else raw_blueprint
            data["exam_blueprint"] = normalize_exam_blueprint(parsed_bp)
    pack_ref = [pack.manifest["id"], pack.manifest["version"], pack.digest] if pack else None
    return {**data, "updated_at": row["updated_at"] if row else None,
            "constitution": pack.manifest.get("constitution", {}) if pack else {},
            "pack_layout": pack.manifest.get("layout", {}) if pack else {},
            "pack_ref": pack_ref}


def validate(data):
    original = defaults(data["base_card_id"])
    switches, raw_overrides, notes = (data[k] for k in ("check_switches", "block_overrides", "custom_notes"))
    if set(switches) != set(original["check_switches"]) or any(type(v) is not bool for v in switches.values()):
        raise ValueError("四个机检开关均须为布尔值。")
    if not isinstance(raw_overrides, dict):
        raise ValueError("规范块格式无效。")
    overrides = dict(raw_overrides)
    embedded_bp = overrides.pop("exam_blueprint", None)
    if set(overrides)-set(BLOCKS) or any(not isinstance(v,str) or len(v)>4000 for v in overrides.values()):
        raise ValueError("规范块无效或超过 4000 字。")
    if not isinstance(notes,str) or len(notes)>4000:
        raise ValueError("专属要求最多 4000 字。")
    raw_bp = data.get("exam_blueprint")
    if raw_bp is None and embedded_bp is not None:
        raw_bp = json.loads(embedded_bp) if isinstance(embedded_bp, str) else embedded_bp
    blueprint = original["exam_blueprint"] if raw_bp is None else normalize_exam_blueprint(raw_bp)
    return {**original, "check_switches": switches, "custom_notes": notes.strip(),
            "block_overrides": {k:v.strip() for k,v in overrides.items() if v.strip()},
            "exam_blueprint": blueprint}


def write_rules(conn, subject, data):
    data = validate(data)
    require_subject(conn, subject)
    stored_overrides = dict(data["block_overrides"])
    if data["exam_blueprint"] != default_exam_blueprint(data["base_card_id"]):
        stored_overrides["exam_blueprint"] = json.dumps(data["exam_blueprint"], ensure_ascii=False)
    conn.execute("""INSERT INTO subject_rule_overrides VALUES(?,?,?,?,?,?)
        ON CONFLICT(subject_id) DO UPDATE SET base_card_id=excluded.base_card_id,
        custom_notes=excluded.custom_notes, block_overrides=excluded.block_overrides,
        check_switches=excluded.check_switches, updated_at=excluded.updated_at""",
        (subject,data["base_card_id"],data["custom_notes"],json.dumps(stored_overrides,ensure_ascii=False),
         json.dumps(data["check_switches"]),datetime.now(timezone.utc).isoformat()))


def blocks(base, kinds):
    card = _card(base)
    blueprints = card["qtype_blueprints"]
    mapped = {"reading":"choice", "cloze":"choice", "task_reading":"task", "grammar":"fill",
              "translation":"fill", "word_bank":"fill"}
    blueprint = "\n".join(dict.fromkeys(blueprints.get(k, blueprints.get(mapped.get(k), blueprints["solution"])) for k in kinds))
    if base == "english":
        blueprint = f"{ENGLISH_DEFAULT_EXAM_SPEC}\n{blueprint}"
    return {"blueprint":blueprint,
            "constraints":"\n".join(card["domain_invariants"]), "distractors":card["distractor_design"],
            "rubric":"\n".join(card["scoring_rubric_template"].values()),
            "style_prefs": card["meta"]["scope"],
            "exemplars":json.dumps(card["golden_few_shot"],ensure_ascii=False)}


class RuleCompiler:
    """Compile teacher preferences within the immutable subject and core contracts."""
    @staticmethod
    def section(data, kind, methods=()):
        """Compile just one drafting task. Never read the whole-paper blueprint here."""
        base = data["base_card_id"]
        card = _card(base)
        choice = kind in {"choice", "reading", "cloze"}
        subjective = kind in {"short_answer", "writing", "task_reading", "solution"}
        # CORE_SPEC 的学生端底线与题型工艺分开，返回格式由实际生成器提供。
        rules = ["先解题再命题，条件与材料自足，无图不引图，学生题面不泄露答案。"]
        from tutoros.print_rules import print_instruction
        if instruction := print_instruction(base, kind):
            rules.append(instruction)
        if not subjective:
            rules.append("客观题有唯一结论，列出可接受的等价答案。")
        if choice:
            rules.append("干扰项各有排除依据，选项在长度、结构和精度上均衡。")
        if subjective:
            rules.append("列明可观察的分步采分点，分值合计须与题分一致。")
        if base == "english":
            rules.append(english_section_guidance([kind]))
        else:
            rules.extend(line for line in card["domain_invariants"] if choice or "干扰项" not in line)
            if choice:
                rules.append(card["distractor_design"])
            if base not in SCIENCE:
                rules.append("本次仅有文字。所需空间关系与数据直接写在题干里，不可要求读图、看表或参照另附材料。")
            if base in SCIENCE:
                rules.append("数学表达式用 $...$ 包围标准 LaTeX，写清物理量、单位和精度。")
            switches = data["check_switches"]
            if switches["arithmetic_check"]:
                rules.append("数值题另附 verification，按原始条件和统一单位写算式，不写 expected。"
                             '例如路程120米、用时20秒求速度，答案 6 m/s，"verification":{"kind":"arithmetic","expression":"120/20"}。'
                             if base in {"physics", "zj_science"} else
                             '数值题另附原始条件，勿填 expected。例如求 6×7，"verification":{"kind":"arithmetic","expression":"6*7"}。')
                if base == "math":
                    rules.append('解方程时左右分列，例如 "verification":{"kind":"equation","expression":"2*x+1","right":"7"}。')
            if switches["chem_balance_check"]:
                rules.append('方程式另附正确的 chemical_equation。若求配平系数，按物质顺序写整数比，'
                             '例如 "verification":{"kind":"chemical_balance","reactants":["H2","O2"],"products":["H2O"]}。')
        constitution = data.get("constitution", {})
        for key in ("red_lines", "materials", "cognition", "local_exam",
                    "misconceptions" if choice else "scoring" if subjective else None):
            if key and isinstance(line := constitution.get(key), str) and line.strip():
                rules.append(line.strip())
        rules.extend(item["rule"] for item in methods)
        overrides = data.get("block_overrides", {})
        rules.extend(overrides[key] for key in ("constraints", "style_prefs", "distractors", "rubric")
                     if overrides.get(key) and (key != "distractors" or choice) and (key != "rubric" or subjective))
        rules.append(data.get("custom_notes", ""))
        return "\n".join(dict.fromkeys(filter(None, rules)))

    @staticmethod
    def compile(data, stage, kinds, *, task="draft"):
        if task=="ocr":
            from backend.app.services.subject_specs import ocr_spec
            return ocr_spec(data["base_card_id"])+"\n"+cleaning_prompt(data)
        if task=="intake":
            return "只提取明确事实，保留不确定字段，个人身份信息不进入教学规范。"
        if task in ("writing","writing_rubric"):
            base = data["base_card_id"]
            rubric = data["block_overrides"].get("rubric",blocks(base,["solution"])["rubric"])
            return "\n".join(filter(None,[
                "依据原文举例，结合教师作文要求给出可执行修改。"+("只返回 JSON 对象，feedback 为中文反馈。" if task=="writing" else ""),
                rubric, json.dumps(data.get("constitution",{}),ensure_ascii=False), data["custom_notes"]]))
        if task=="export":
            return {"base_card_id": data["base_card_id"]}
        return _draft_prompt(data,stage,kinds)


def prompt(data, stage, kinds):
    return RuleCompiler.compile(data,stage,kinds)


def _draft_prompt(data, stage, kinds):
    base = data["base_card_id"]
    effective = {**blocks(base,kinds), **data["block_overrides"]}
    parts = [PRIORITY_IRON_RULE,
             (ROOT/"CORE_SPEC.md").read_text(encoding="utf8"),
             f"学科：{_card(base)['meta']['name']}。学段：{stage}。",
             {"小学":"用直观情境和一步数量关系。","初中":"从直接应用过渡到两步推理。","高中":"说明模型适用条件。"}.get(stage,"")]
    if base == "english":
        parts.append(english_section_guidance(kinds))
    if "constraints" in data["block_overrides"]:
        parts.append("必须保留的学科工艺：" + "\n".join(_card(base)["domain_invariants"]))
    if data["check_switches"]["arithmetic_check"]:
        parts.append("计算题提供 verification，包含 kind 和 expression 原始算式，方程附 right。保留真实题面的量纲。")
    if data["check_switches"]["chem_balance_check"]:
        parts.append("方程式题提供 chemical_equation，记录正确答案的完整方程式。")
    if not data["check_switches"]["strict_option_latex"]:
        effective["style_prefs"] = effective["style_prefs"].replace(OPTION_STYLE,"").strip()
    if data["check_switches"]["strict_option_latex"] and OPTION_STYLE not in effective["style_prefs"]:
        parts.append(OPTION_STYLE)
    if data.get("constitution"):
        parts.append("在核心命题要求内应用学科包规范：" + json.dumps(data["constitution"],ensure_ascii=False))
    parts.extend(effective[k] for k in BLOCKS if k!="rubric" or "solution" in kinds)
    if data["block_overrides"].get("exemplars"):
        parts.append(blocks(base,kinds)["exemplars"])
    if data["custom_notes"]:
        parts.append("在核心命题合同内优先遵循教师的专属要求：\n"+data["custom_notes"])
    return "\n".join(parts)


def teaching_guidance(db, subject, kinds, *, reference=None):
    """Apply teaching rules to specialised pipelines which supply their own schema."""
    data = read_rules(db,subject) if db is not None else defaults(resolve_subject(subject))
    if reference:
        from tutoros.subject_packs import active_pack
        data["constitution"] = active_pack(db,subject,reference=reference).manifest.get("constitution",{})
    compiled = RuleCompiler.compile(data,"初中",kinds)
    return "\n" + re.sub(r"`{3}json.*?`{3}", "", compiled, flags=re.S) + "\n"


def estimate(text):
    return len(re.findall(r"[\u3400-\u9fff]|[A-Za-z0-9_]{1,4}|[^\s\w]",text))


_OPTION_TERM = r"(?:[+-]?[A-Za-z0-9.]+(?:\^(?:-?\d+|\{-?\d+\}))?|\([A-Za-z0-9.+*^ -]+\))"


def normalize_option(text, *, chemistry=False):
    if not isinstance(text, str) or "$" in text:
        return text
    source = text.strip()
    if re.match(r"^\\(?:[dt]?frac|sqrt|ce|mathrm)\b", source) and not re.search(r"[\u3400-\u9fff]", source):
        return "$" + source + "$"
    formula = source.translate(str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789"))
    molecule = r"(?:[A-Z][a-z]?(?:\d+|_\{?\d+\}?)?|\(|\)\d*)+"
    multiple_elements = len(re.findall(r"[A-Z]", formula)) > 1
    if (re.fullmatch(molecule + r"(?:\^\{?\d*[+-]\}?)?", formula)
            and (chemistry and (multiple_elements or re.search(r"[0-9^a-z]", formula))
                 or multiple_elements and re.search(r"\d", formula))):
        return r"$\ce{" + formula + "}$"
    if match := re.fullmatch(r"(?:√|sqrt)\s*(\d+(?:\.\d+)?|[a-zA-Z]|\([A-Za-z0-9.+*^ -]+\))", source):
        return r"$\sqrt{" + match[1].removeprefix("(").removesuffix(")") + "}$"
    if re.fullmatch(rf"{_OPTION_TERM}\s*/\s*{_OPTION_TERM}", source):
        top, bottom = (part.strip().removeprefix("(").removesuffix(")") for part in source.split("/"))
        top, bottom = (re.sub(r"\^(-?\d+)", r"^{\1}", part) for part in (top, bottom))
        if not any(re.search(r"[a-zA-Z]{2,}", part) for part in (top, bottom)):
            return r"$\frac{" + top + "}{" + bottom + "}$"
    if re.fullmatch(r"[a-zA-Z0-9]+\^-?\d+", source):
        return "$" + re.sub(r"\^(-?\d+)", r"^{\1}", source) + "$"
    return text

def cleaning_prompt(config):
    styles = config["block_overrides"].get("style_prefs","")
    return "\n".join(filter(None, [OPTION_STYLE if config["check_switches"]["strict_option_latex"] else "",
                        styles, config["custom_notes"], "以上仅用于排版，照录题目原意。"]))

# 由 docs/skills/english-teaching/命题与审题规范.md 第 10–12 页浓缩，老师本卷要求优先。
_READING_LENGTHS = {
    "九": ("130–210", "210–300", "230–320", "250–350"),
    "八": ("100–170", "160–230", "190–270", "220–300"),
    "七": ("80–140", "120–180", "150–210", "170–240"),
}


def reading_targets(brief):
    match = re.search(r"([七八九789])年级|初([一二三])", brief)
    if not match:
        return []
    grade = (match[1] or match[2]).translate(str.maketrans("789一二三", "七八九七八九"))
    return list(_READING_LENGTHS[grade])


ENGLISH_SECTION_RULES = {
    "reading": "阅读按篇独立成文。A定位与条件，B变化与原因，C整理关系，D跨段证据与判断。"
               "A/B/C/D词数：" + "；".join(k+"年级"+"、".join(v) for k,v in _READING_LENGTHS.items())
               + "。按年级写足全文，短摘要不能代替正文。",
    "cloze": "完形先写完整叙事再挖空。九年级260–340词，八年级190–270词，七年级130–200词。结合搭配、因果、转折与人物心理，各空独立可解。",
    "task_reading": "任务型九年级还原加简答170–250词，表格匹配130–230词，短文问答160–250词；八年级120–200词，七年级90–160词。空号只放正文，题干不重复占位符或横线。",
    "writing": "写清读者、目的、可发挥的要点和篇幅，严禁使用李华或 Li Hua。按情境指定真实角色和受众，如社团干事向新成员发出邀请。附评分边界与范文，范文正文不计称呼、问候、结束语和署名，须满足题干词数范围。",
    "grammar": "给词空须有判断价值，禁止无意义照抄原词。只有语境确实考查不可数名词、复数主语一般现在时动词原形、原级比较等不变形式时才可保留原词，在解析中说明依据。",
    "translation": "中文提示与后续英文之间留空格，语境应足以判断词形。",
}
ENGLISH_TOPICS = ("社区合作", "自然观察", "科技与生活", "文化传承", "校园选择", "旅行见闻", "家庭记忆", "体育成长", "艺术体验", "劳动实践", "科学实验", "城市交通")


def math_slot_guidance(sections):
    """Only request raw calculation inputs supported by the current math slots."""
    fields = {
        "arithmetic": "expression 原式", "algebra": "expression 原式", "vertex": "expression 二次函数右端",
        "function": "expression 函数右端和 at 代入值", "equation": "expression 和 right 分列等号两侧，逐个写实数根",
        "inequality": "expression、right 和 operator（<、<=、>、>=）",
        "median": "values 数据数组", "weighted_average": "等长的 values 数据数组和 weights 正权重数组",
        "polygon_sum": "sides 多边形边数", "similar_scale": "values 为 AB、DE、AC 三个边长，求对应边 DF",
        "parallel_angle": "angle 已知角度和 relation（corresponding、alternate、consecutive）",
        "inscribed_angle": "angle 小于 180 的整数圆心角，求圆周角",
        "quadratic_interval": "y=(x-m)^2+base 在 [low,high] 上，给 ±30 内整数 base、low、high、at、target，"
                              "low<high，target>base。答案依次为 m=at 时最小值、最大值，最小值为 target 时从小到大的两个 m",
    }
    kinds = dict.fromkeys(slot.get("check_kind") for row in sections for slot in row.get("slots", []))
    selected = [f"{kind} 用 {fields[kind]}" for kind in kinds if kind in fields]
    if selected:
        return "指定 check_kind 的题令 verification.kind 与其一致，算式用 + - * / ^ 和括号。\n" + "\n".join(selected)
    return ""


def english_section_guidance(kinds):
    rules = ["跨题组不得复用人物故事、核心事件或同一段材料。题材服从本卷要求，词数按英文正文计算，交稿前自行核对。"]
    if set(kinds) & {"fill", "grammar", "choice", "word_bank"}:
        rules.append("词性辨析须靠语境区分形容词与副词。给词空只给词根原形，不直接提供待考派生答案；无提示空不给词。")
    if set(kinds) & {"fill", "choice"}:
        rules.append("独立专项达到10题时，至少覆盖5个不同生活场景，如校园、家庭、旅行、运动、科技、环保，分散人物与情境。辨析题由浅入深，涉及形容词、副词时在指定范围内覆盖原级、比较级、最高级与词性转换。")
    return "\n".join(rules + [ENGLISH_SECTION_RULES[k] for k in dict.fromkeys(kinds) if k in ENGLISH_SECTION_RULES])
