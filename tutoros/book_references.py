"""Offline seven-grade teaching directory. Chapter titles and teaching divisions have separate provenance."""
from itertools import zip_longest

SOURCES = {
    "历史":"https://www.jyeoo.com/resource/tb/5/100437",
    "道德与法治":"https://www.jyeoo.com/resource/tb/4/100388",
    "地理":"https://www.ditu.cn/dtssy/dtsgjjc/rjbczdltc/rjbczdltcdyfc/202607/10/1662676311596901658.html",
}
CHAPTERS = {
    "历史":[("史前时期：原始社会与中华文明的起源","早期人类活动 原始农业 文明形成"),
            ("夏商周时期：奴隶制王朝的更替和向封建社会的过渡","王朝更替 春秋战国 社会变革"),
            ("秦汉时期：统一多民族封建国家的建立和巩固","秦的统一 汉代治理 丝绸之路"),
            ("三国两晋南北朝时期：孕育统一和民族交融","政权分立 江南开发 民族交融")],
    "地理":[("地球","经纬网定位 地球自转 地球公转"),("地图","比例尺 方向判读 地形图"),
            ("陆地和海洋","海陆分布 地形差异 海陆变迁"),("天气与气候","天气符号 气候要素 气候类型"),
            ("居民与文化","人口分布 聚落差异 文化多样性"),("发展与合作","发展差异 区域联系 国际合作")],
    "道德与法治":[("少年有梦","适应初中生活 认识自己 实现梦想"),("成长的时空","家庭生活 师生关系 友谊与集体"),
            ("珍爱我们的生命","敬畏生命 安全防护 身心健康"),("追求美好人生","人生目标 人生态度 人生价值")],
}


# Edition-level unit names are bibliographic facts. Teaching points below are local suggestions.
BIOLOGY_BOOKS = {
    "七年级上册":[("生物和细胞","生物特征 显微镜观察 结构层次"),("多种多样的生物","植物类群 动物分类 分类依据")],
    "七年级下册":[("植物的生活","种子萌发 开花结果 物质运输"),("人体生理与健康（一）","营养摄取 气体交换 血液循环")],
    "八年级上册":[("人体生理与健康（二）","神经调节 激素调节 健康生活"),("生物与环境","生态系统 食物关系 生态保护")],
    "八年级下册":[("生命的延续和发展","生殖方式 遗传现象 生物多样性")],
}
BIOLOGY_SOURCES = {
    "版本与单元":"https://www.pep.com.cn/xw/zt/hd/12/xjcjs/cz/202409/t20240914_1995532.html",
    "分册核对":"https://www.tabyue.com/bio/index.html",
}


HISTORY_BOOKS = {
    "统编版 2025": {"八年级下册": [
        ("中华人民共和国成立和社会主义制度的建立","开国大典 土地改革 工业化"),
        ("社会主义建设道路的探索","历史背景 建设成就 榜样人物"),
        ("改革开放与中国特色社会主义的开创","历史转折 农村改革 对外开放"),
        ("中国特色社会主义迈向21世纪","市场经济 港澳回归"),
        ("在新形势下坚持和发展中国特色社会主义","社会发展 科技进步"),
        ("中国特色社会主义进入新时代","时代背景 民生改善"),
        ("全面建设社会主义现代化国家","发展目标 历史进程")]},
    "统编版 2026": {"九年级上册": [
        ("文明的产生和古代亚非文明","古埃及 两河流域 古印度"),
        ("古代欧洲文明","希腊城邦 罗马文明"),
        ("封建时代的欧洲","庄园 城市 大学"),
        ("中古时期的亚洲、非洲和美洲","文明交流 区域比较"),
        ("走向近代","文艺复兴 新航路"),
        ("资本主义制度的初步确立","英国革命 美国独立 法国革命"),
        ("第一次工业革命和马克思主义的诞生","工业革命 社会变迁")]},
}
HISTORY_INDEX = "https://www.zxls.com/generation/czpd/List_1532.html"


def volume_profile(volumes, directory, discipline, category, sources):
    if not volumes or any(book not in directory for book in volumes):
        return None
    books, modules = {}, []
    for book in volumes:
        books[book] = []
        for title, topics in directory[book]:
            points = topics.split()
            books[book].append({"title": title, "points": points})
            modules.extend({"name": name, "discipline": discipline, "points": [name]} for name in points)
    return {"subject_category": category, "disciplines": [discipline], "modules": modules,
            "books": books, "sources": sources}


def reference_profile(info):
    stage, subject, edition = (info.get(key) for key in ("学段", "学科", "教材版本"))
    if stage == "初中" and subject in ("生物", "生物学") and edition == "人教版 2024":
        return volume_profile(info.get("册次"), BIOLOGY_BOOKS, "生物", "stem", BIOLOGY_SOURCES)
    if stage == "初中" and subject == "历史" and edition in HISTORY_BOOKS:
        sources = {"版本与分册目录": HISTORY_INDEX}
        if edition == "统编版 2025":
            sources["版次核对"] = "https://gxjy.sdei.edu.cn/jndsimg/xqjy2026test.jsp?articleId=207075"
        return volume_profile(info.get("册次"), HISTORY_BOOKS[edition], "历史", "humanities", sources)
    if info.get("册次")!=["七年级上册"] or info.get("学段")!="初中":
        return None
    subject,edition=info["学科"],info["教材版本"]
    combined=subject in {"历史与社会·道法","浙江社会","社会","初中社会","浙江初中社会"}
    if combined and edition=="统编历史道法＋人教地理 2024":
        fields=list(CHAPTERS)
    elif subject in CHAPTERS and edition==("人教版 2024" if subject=="地理" else "统编版 2024"):
        fields=[subject]
    else:
        return None
    units,modules=[],[]
    for group in zip_longest(*(CHAPTERS[f] for f in fields)):
        for field,entry in zip(fields,group):
            if not entry:continue
            title,topics=entry
            names=topics.split()
            units.append({"title":field+" · "+title if combined else title,"points":names})
            modules.extend({"name":n,"discipline":field,"points":[n]} for n in names)
    return {"subject_category":"humanities","disciplines":fields,"modules":modules,
            "books":{"七年级上册":units},"sources":{f:SOURCES[f] for f in fields}}
