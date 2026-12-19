"""讲解卡的起草和审核提示词。"""
import json

CARD_SYSTEM = "你是严谨的初中英语教研员，只返回 JSON。"

STYLE_GUIDE = """讲法要求（来自老师本人的讲义风格）：
1. 先给全景分类（overview），让学生知道这一类知识有哪几块。
2. 能列表就列表：如人称 × 主格/宾格/物主/反身，用 table 表达。
3. 用中文意思帮记：给出语义锚点或口诀（mnemonic），如“某 → 不确定”。没有好口诀就留空，不要硬凑。
4. 放回句子结构讲：说明这个词在句子里作主语、宾语还是定语，所以用哪种形式。
5. 成对对比：同一情境的前后两句、易混的一对词放在一起讲。
6. 给错误示范：contrasts 里写学生常见的错句、正确写法和原因。
7. 易错拼写和变形单独列在 pitfalls。
8. 讲解要详细：每个细分点的 rules 要覆盖规则本身、适用条件、常见例外、初中阶段怎么考；学生拿这张卡就能自学。"""

CARD_RULES = """输出要求：
- 面向浙江初中生（外研版新教材），中文讲解要短、准、口语化；不超出初中要求。
- 每个细分点一个 section，point_id 必须用下面给的编号，全部覆盖、顺序一致。
- 例句全部原创、地道、语法正确，每句给中文；不要使用学生真实姓名。
- 知识必须准确。有争议或你不确定的说法，不写进 rules，而是写进 uncertain 让老师核实。
- 老师讲义要点只作参考：讲法可以沿用。若其中有笔误、不严谨或与规范不一致之处，按正确知识写，并把“讲义原话 → 你的改法 → 原因”写进该细分点的 diffs，让老师看到并自己决定采纳。原话必须是上面讲义要点或资料摘录里**真实存在的句子，逐字摘抄**；找不到对应原话就不要写，绝不能编造讲义里没有的说法。没有出入就留空数组。
- 老师的知识部分来自自学，不一定准确：对讲义里每一条说法都要独立核对，不要因为是老师写的就默认正确。
只返回 JSON：
{"overview": "全景概述", "sections": [{"point_id": "编号", "title": "标题", "rules": ["核心规则"], "mnemonic": "口诀或语义锚点，可空",
 "table": {"headers": ["列1","列2"], "rows": [["…","…"]]} 或 null, "examples": [{"en": "例句", "cn": "中文", "note": "简短说明"}],
 "contrasts": [{"wrong": "错句", "right": "正确写法", "why": "原因"}], "pitfalls": ["易错点"], "uncertain": ["需老师核实之处"],
 "diffs": ["讲义原说法 → 改法 → 原因"]}]}
限制：每个 section 规则≤8条、例句1～6个、对比≤5组、易错≤6条、出入≤6条；每段文字≤2000字。"""

CARD_REVIEW_CHECKLIST = (
    "语法规则、定义、例外是否准确，是否有以偏概全的说法",
    "例句是否地道、语法正确，中文翻译是否准确",
    "对比中的错句确实是错的、正确写法确实正确，原因解释是否到位",
    "拼写、词形变化、表格内容是否有错",
    "是否超出初中要求或遗漏了初中常考的重点",
    "口诀是否会误导学生",
)


def card_prompt(module: dict, notes: list[dict] | None, *, dropped: str) -> str:
    points = "\n".join(f"- {p['id']}：{p['name']}" for p in module["points"])
    reference = module.get("teacher_reference")
    return (f"请为初中英语课程模块「{module['name']}」写一张讲解卡，供老师上课讲解和学生课前对照学习。\n"
            f"细分点：\n{points}\n\n{STYLE_GUIDE}\n\n"
            + (f"老师讲义要点（参考，不必照抄）：\n{reference}\n\n" if reference else "")
            + (("老师导入的教辅/讲义摘录（来源是网络教辅，同样可能有错，要逐条独立核对，不要照抄；与规范不一致处写进 diffs）：\n"
                + "\n".join(f"- 《{n['material']}》{n['title']}：{n['body']}" for n in notes) + "\n\n") if notes else "")
            + dropped + "\n\n" + CARD_RULES)


def card_review_prompt(body: dict) -> str:
    return ("请审核下面这张初中英语讲解卡，逐项检查：\n" +
              "\n".join(f"{i}. {c}" for i, c in enumerate(CARD_REVIEW_CHECKLIST, 1)) +
              "\n返回 JSON：{\"summary\": \"一句话评价\", \"issues\": [{\"severity\": \"错误|存疑|建议\", "
              "\"location\": \"如 G05.2 第2条规则\", \"problem\": \"具体问题\", \"fix\": \"修改建议\"}]}。没有问题时 issues 为空数组。\n\n"
              + json.dumps(body, ensure_ascii=False, indent=1))
