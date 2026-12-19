"""把备课入口已选的范围转成独立练习，保留后加要求的题量。"""
from tutoros.knowledge import list_modules, point_names
from tutoros.module_export import DEFAULT_MODULE_QUESTIONS


TOPIC_POINTS = {
    "一般现在时": ("G07",), "一般过去时": ("G08",), "一般将来时": ("G10",),
    "现在进行时": ("G09.1", "G09.2"), "过去进行时": ("G09.3", "G09.4"), "现在完成时": ("G11",),
    "时态综合辨析": ("G12.1",), "主谓一致": ("G12.2",), "被动语态": ("G14",),
    "名词与冠词": ("G02", "G03"), "代词": ("G05", "G06"), "介词与介词短语": ("G19.3", "G19.4"),
    "形容词与副词": ("G15",), "比较级与最高级": ("G16",), "情态动词": ("G13",), "非谓语动词": ("G18",),
    "宾语从句": ("G21",), "定语从句": ("G22.3",), "状语从句": ("G22.1", "G22.2"),
    "疑问句与感叹句": ("G20.1", "G20.2"), "There be 句型": ("G20.3",),
    "细节定位与同义替换": ("R01.1",), "主旨大意与标题选择": ("R01.2",), "推理判断": ("R01.3",),
    "词义猜测": ("R01.4",), "作者态度与写作目的": ("R01.3",), "阅读速度与时间分配": ("R01.5",),
    "任务型阅读与信息整合": ("Q04",),
}

MODULE_TYPES = {"R01": ["reading"], "Q01": ["cloze"], "Q02": ["fill"], "Q03": ["fill"],
                "Q04": ["task", "choice"], "Q05": ["writing"]}


def range_chapters(anchor, sources, *, include_unit_quiz=True):
    modules = {m["id"]: m["name"] for m in list_modules()}
    by_name = {name: (point,) for point, name in {**point_names(), **modules}.items()}
    by_name.update(TOPIC_POINTS)
    code = anchor.get("单元编号") or ""
    if anchor.get("模块"):
        targets = [(modules[mid], (mid,)) for mid in dict.fromkeys(anchor["模块"]) if mid in modules]
    else:
        topics = anchor.get("所选专项", [])
        if not topics and code in {"SPECIAL-GRAMMAR", "SPECIAL-READING"}:
            # 已保存的自由备课只有标题；修改原要求也能带回当时的范围。
            topics = (anchor.get("单元或专项") or "").partition("：")[2].split("、")
        targets = [(topic, by_name.get(topic, ())) for topic in dict.fromkeys(topics) if topic]
        if focus := anchor.get("指定语法"):
            targets.append((focus, by_name.get(focus, ())))
    chapters, unresolved = [], []
    for title, points in targets:
        if not points:
            unresolved.append(f"{title}：题库没有可核对的考点映射。")
            continue
        module = points[0].split(".")[0]
        block = {"title": title, "type": "题库", "points": list(points), "levels": [], "terms": [],
                 "qtypes": MODULE_TYPES.get(module, ["choice", "fill"]), "count": DEFAULT_MODULE_QUESTIONS,
                 "scope_practice": True}
        if module in {"R01", "Q01", "Q02", "Q04"}:
            block["allow_passages"] = True
        blocks = [block]
        if anchor.get("模块安排", {}).get(points[0]) == "teach":
            blocks.insert(0, {"title": "知识讲解", "type": "讲解", "points": list(points), "scope_practice": True})
        chapters.append({"title": title, "methods": [], "blocks": blocks})
    if include_unit_quiz and code and not code.startswith("SPECIAL-"):
        if entries := sources.get(code):
            block = {"title": "单元词汇", "type": "词测", "sources": [code], "words": [], "advanced": False,
                     "direction": "看中写英", "count": min(15, len(entries)), "scope_practice": True}
            chapters.insert(0, {"title": anchor.get("单元或专项") or "教材单元", "methods": [], "blocks": [block]})
        elif "unit" in anchor.get("课型", []) or not targets:
            unresolved.append("所选单元暂无可用于练习的已收录词表或指定考点。")
    return chapters, unresolved
