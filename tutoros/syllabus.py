"""修订版教材锚点。未核实的目录不伪装成官方教材内容。"""
from copy import deepcopy

BOOKS = [f"{grade}年级{term}册 (新外研)" for grade in ("七", "八", "九") for term in ("上", "下")]
SYLLABUS_NOTICE = "已收录六册 Unit 标题参考；完整目录仍待逐册对照出版社原书，语法和词表不自动推断。若与手中教材不符，可选择自定义单元。"
SOURCE_URL = "https://2u4u.fltrp.com/c/2026-04-19/541611.shtml"
# 公开修订版教辅目录索引，不作为官方目录认证；只保存标题，不复制教材正文。
UNIT_TITLES = (
    ("A new start", "More than fun", "Family ties", "Time to celebrate", "Fantastic friends", "The power of plants"),
    ("The secrets of happiness", "Go for it!", "Food matters", "The art of having fun", "Amazing nature", "Hitting the road"),
    ("This is me", "Getting along", "Make it happen!", "Digital life", "Play by the rules?", "When disaster strikes"),
    ("Career talks", "Growing pains and gains", "What makes a great team?", "Helping out", "Looking into nature", "Living with nature"),
    ("Teenagers today", "On the money", "Past passing by", "Heroes", "A fine balance", "Live green"),
    ("Life choices", "The road to success", "Art for life", "More than words", "Under the waves", "Looking beyond"),
)
CATALOG_SOURCES = (
    "https://jx.panqjy.cn/books/3002334/", "https://jx.panqjy.cn/books/3002358/",
    "https://jx.panqjy.cn/books/3002359/", "https://jx.panqjy.cn/books/3002360/",
    "https://jx.panqjy.cn/books/3002361/", "https://jx.panqjy.cn/books/3002362/",
)
TARGET_KINDS = {"unit": "教材单元", "grammar": "语法专项（不限单元）", "reading": "阅读技巧专项（不限单元）"}
GRAMMAR_TOPICS = (
    "一般现在时", "一般过去时", "一般将来时", "现在进行时", "过去进行时", "现在完成时",
    "时态综合辨析", "被动语态", "名词与冠词", "代词", "介词与介词短语", "形容词与副词",
    "比较级与最高级", "情态动词", "非谓语动词", "主谓一致", "宾语从句", "定语从句",
    "状语从句", "疑问句与感叹句", "There be 句型", "其他（自行填写）",
)
READING_TOPICS = (
    "细节定位与同义替换", "主旨大意与标题选择", "推理判断", "词义猜测", "指代关系",
    "篇章结构与逻辑衔接", "作者态度与写作目的", "长难句拆解", "任务型阅读与信息整合",
    "阅读速度与时间分配", "其他（自行填写）",
)
WENZHOU_EXAM_SPECS = {
    "label": "按本项目任务书配置的温州题型训练模板（非已核实的当年官方卷规格）",
    "cloze_blanks": 15, "vocab_usage_a": 5, "vocab_usage_b": 10, "grammar_fill": 10,
    "notice": "题量用作训练契约；年份与学校要求请老师核对。阅读为微特训，完形选择完整15题。",
}


def list_grade_books() -> list[str]:
    return list(BOOKS)


def list_units(book: str) -> list[dict]:
    if book not in BOOKS:
        raise ValueError("请选择有效教材册别。")
    index = BOOKS.index(book)
    code = f"{7 + index // 2}{'A' if index % 2 == 0 else 'B'}"
    result = [{"unit_code": f"{code}-U{number}", "title": f"Unit {number} {title}",
               "grammar_focus": "未指定；请勿推断该单元官方语法范围", "core_themes": [], "sample_vocab": [],
               "verified": False, "source": CATALOG_SOURCES[index] + "（教辅目录参考，待实书核对）"}
              for number, title in enumerate(UNIT_TITLES[index], 1)]
    if index == 0:
        result[0].update(verified=True, source="https://teacher.unischool.cn/course/1557/tasks（仅核实标题）")
        result[2].update(verified=True, source=SOURCE_URL + "（仅核实标题）")
    result.append({"unit_code": code + "-CUSTOM", "title": "自定义单元 / 校内讲义",
                   "grammar_focus": "以老师补充内容为准", "core_themes": [], "sample_vocab": [],
                   "verified": False, "source": "老师提供实际单元、语法或词表"})
    return deepcopy(result)


def specialty_target(kind: str, topics: list[str], custom: str = "") -> dict:
    if kind not in ("grammar", "reading"):
        raise ValueError("请选择语法或阅读技巧专项。")
    options = GRAMMAR_TOPICS if kind == "grammar" else READING_TOPICS
    if not isinstance(topics, list) or not 1 <= len(topics) <= 3 or any(topic not in options for topic in topics):
        raise ValueError("请选择1～3个有效专项知识点或技巧。")
    if not isinstance(custom, str) or len(custom) > 300:
        raise ValueError("自定义专项最多300字。")
    if "其他（自行填写）" in topics and not custom.strip():
        raise ValueError("请填写自定义专项内容，或选择已有选项。")
    focus = [topic for topic in dict.fromkeys(topics) if topic != "其他（自行填写）"]
    if "其他（自行填写）" in topics:
        focus.append(custom.strip())
    label = "语法专项" if kind == "grammar" else "阅读技巧专项"
    return {"unit_code": "SPECIAL-" + kind.upper(), "title": label + "：" + "、".join(focus),
            "target_kind": kind, "focus_topics": focus, "topic_options": list(dict.fromkeys(topics)),
            "custom_topic": custom.strip() if "其他（自行填写）" in topics else "",
            "grammar_focus": "、".join(focus) if kind == "grammar" else "仅为所选阅读技巧提供必要配套语法",
            "core_themes": [], "sample_vocab": [], "verified": False, "source": "教师选择专项，不绑定教材单元"}
