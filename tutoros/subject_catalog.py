"""Display the installed catalog alongside the existing teaching point identifiers."""
from tutoros.math_pack import PACK_ID
from tutoros.subjects import ENGLISH, MATH


# The shipped Zhejiang teaching pack supplies a teaching outline by volume.
# Point IDs below are the pack's existing tags. Chapter names are reference labels.
MATH_BOOKS = {
    "七年级上册": [("有理数与运算", "M01.1"), ("实数", "M01.1"), ("代数式与整式加减", "M01.1"),
             ("一元一次方程", "M01.2"), ("图形的初步知识", "M02.1")],
    "七年级下册": [("相交线与平行线", "M02.1"), ("二元一次方程组", "M01.2"), ("整式的乘除", "M01.1"),
             ("因式分解", "M01.1"), ("分式", "M01.2"), ("数据与统计图表", "M03.1")],
    "八年级上册": [("三角形的初步认识", "M02.1"), ("特殊三角形", "M02.1"), ("一元一次不等式（组）", "M01.2"),
             ("图形与坐标", "M01.2"), ("一次函数", "M01.2")],
    "八年级下册": [("二次根式", "M01.1"), ("一元二次方程", "M01.2"), ("数据分析初步", "M03.1"),
             ("平行四边形", "M02.2"), ("特殊平行四边形", "M02.2"), ("反比例函数", "M01.2")],
    "九年级上册": [("二次函数", "M01.2"), ("简单事件的概率", "M03.1"), ("圆的基本性质", "M02.2"),
             ("相似三角形", "M02.1")],
    "九年级下册": [("解直角三角形", "M02.1"), ("直线与圆的位置关系", "M02.2"), ("投影与三视图", "M02.1")],
}


MATH_LEAVES = {
    "有理数与运算": ("有理数混合运算", "绝对值与数轴"),
    "实数": ("平方根与立方根", "无理数估值"),
    "代数式与整式加减": ("代数式求值", "合并同类项"),
    "一元一次方程": ("移项与去分母", "列一元一次方程"),
    "图形的初步知识": ("线段计算", "角的和差"),
    "相交线与平行线": ("平行线性质与判定", "拐点辅助线"),
    "二元一次方程组": ("代入消元", "加减消元"),
    "整式的乘除": ("同底数幂的运算", "整式乘除与乘法公式"),
    "因式分解": ("提公因式", "平方差与完全平方"),
    "分式": ("分式有意义的条件", "分式方程验增根"),
    "数据与统计图表": ("频数与频率", "统计图表读数"),
    "三角形的初步认识": ("三角形的边角关系", "全等三角形判定"),
    "特殊三角形": ("等腰三角形分类", "勾股定理"),
    "一元一次不等式（组）": ("不等式解集与端点", "不等式组与整数解"),
    "图形与坐标": ("平面直角坐标系", "点的坐标和变换"),
    "一次函数": ("一次函数图象与性质", "一次函数求值"),
    "二次根式": ("二次根式的条件", "二次根式运算"),
    "一元二次方程": ("一元二次方程求解", "判别式和根的关系"),
    "数据分析初步": ("平均数、中位数和众数", "离散程度"),
    "平行四边形": ("平行四边形性质", "平行四边形判定"),
    "特殊平行四边形": ("矩形判定", "菱形与正方形"),
    "反比例函数": ("反比例函数图象", "反比例函数求值"),
    "二次函数": ("二次函数图象和顶点", "限定区间最值"),
    "简单事件的概率": ("列表或树状图", "等可能性与概率"),
    "圆的基本性质": ("垂径定理", "圆周角"),
    "相似三角形": ("相似判定与对应边", "相似中的比例计算"),
    "解直角三角形": ("锐角三角函数", "测高与坡度"),
    "直线与圆的位置关系": ("切线性质与判定", "圆的位置关系"),
    "投影与三视图": ("投影", "三视图"),
}


def math_chapters():
    return {book: [{"title": title, "points": {
        f"zj.{7 + index // 2}{'a' if index % 2 == 0 else 'b'}.{chapter}.{leaf}": name
        for leaf, name in enumerate(MATH_LEAVES[title], 1)}}
        for chapter, (title, _) in enumerate(chapters, 1)]
        for index, (book, chapters) in enumerate(MATH_BOOKS.items())}


def math_chapter_points():
    return {key: name for chapters in math_chapters().values()
            for chapter in chapters for key, name in chapter["points"].items()}


def math_chapter_module_points():
    return [(tag.split(".")[0], point, name)
            for book, chapters in math_chapters().items()
            for chapter, (_, tag) in zip(chapters, MATH_BOOKS[book])
            for point, name in chapter["points"].items()]


def tree(db_path, subject):
    from tutoros.subject_adapters import catalog

    scope = subject["id"]
    data = catalog(db_path, scope)
    modules = data.get("modules", [])
    points = {p["id"]: p["name"] for module in modules for p in module.get("points", [])}
    books = {}
    versions = data.get("versions") or []
    if versions:
        local = {m["name"]: {p["id"]: p["name"] for p in m["points"]}
                 for m in modules if m["id"].startswith("local-module-")}
        if local:
            return [*versions, {"title": "教师自建目录", "books": {"自建主题": [
                {"title": title, "points": points} for title, points in local.items()]}}]
        return versions
    if scope == MATH and subject.get("pack_id") == PACK_ID:
        books = {**math_chapters(), **(data.get("books") or {})}
        label = "浙教版新版 · 学科包目录参考"
    elif scope == ENGLISH:
        label = "新外研版 · 教材目录参考"
        books = {book: [{"title": unit["title"], "points": dict(unit.get("points") or {}),
                         "unit_code": unit.get("unit_code")} for unit in units]
                 for book, units in data.get("books", {}).items()}
    else:
        books = dict(data.get("books") or {})
        label = f"{subject['name']} · {subject.get('pack_version') or '自定义'}"
    if modules:
        books["学科考点"] = [
            {"title": module["name"], "points": {p["id"]: p["name"] for p in module.get("points", [])}}
            for module in modules]
    return [{"title": label, "books": books}]
