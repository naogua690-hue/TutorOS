"""集中维护学段、年级、学科和学习基础模板。"""

STAGES = {
    "初中": {
        "grades": ("七年级", "八年级", "九年级"),
        "subjects": ("语文", "数学", "英语", "科学", "社会"),
    },
    "高中": {
        "grades": ("高中一年级", "高中二年级", "高中三年级"),
        "subjects": ("语文", "数学", "英语", "政治", "历史", "地理", "化学", "物理", "生物", "技术"),
    },
}

ENGLISH_MODULES = (
    ("listening", "听力"), ("reading", "阅读"), ("cloze", "完形填空"),
    ("task_reading", "任务型阅读"), ("grammar", "语法填空"),
    ("word_selection", "选词填空"), ("translation", "翻译"), ("writing", "作文"),
)
SOCIAL_MODULES = (
    ("history", "历史"), ("civics", "思政"), ("geography", "地理"),
)
# 已保存的旧项继续允许读取和保存，不再作为新档案的录入模板。
LEGACY_SOCIAL_MODULES = (
    ("china_modern", "中国近代史"), ("china_ancient", "中国古代史"),
    ("china_contemporary", "中国现代史"), ("world_ancient", "世界古代史"),
    ("world_modern", "世界近代史"), ("world_contemporary", "世界现代史"),
    ("multiple_choice", "选择题"), ("true_false", "判断题"), ("written_response", "主观题"),
)


def foundation_modules(stage: str, subject: str) -> tuple[tuple[str, str], ...]:
    if subject == "英语":
        return ENGLISH_MODULES
    if stage == "初中" and subject == "社会":
        return SOCIAL_MODULES
    return (("overall", "整体基础"),)


def legacy_foundation_modules(stage: str, subject: str) -> tuple[tuple[str, str], ...]:
    if stage == "初中" and subject == "社会":
        return LEGACY_SOCIAL_MODULES
    return ()
