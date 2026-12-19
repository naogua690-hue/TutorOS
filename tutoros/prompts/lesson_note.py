"""课后速记整理提示词。"""
import json


def messages(raw_text, aliases, modules, planned, points):
    payload = {"速记原文": raw_text, "本课学生代号": aliases, "模块": modules,
               "课前计划（仅供对照）": planned, "相关细分点": points}
    return [
        {"role": "system", "content": (
            "你只整理老师的课后原文，只返回 JSON。没写的栏目留空，不推测、不补写。"
            "课前计划不代表实际讲过。仅使用给出的模块、细分点和学生代号。"
            "拿不准的内容放入 unclear，等待老师确认。"
        )},
        {"role": "user", "content": (
            "返回结构：{\"modules\":[{\"id\":\"模块编号\",\"role\":\"teach|review|test\"}],"
            "\"students\":{\"学生代号\":{\"performance\":\"\",\"weak_points\":[],\"homework_status\":\"\"}},"
            "\"homework\":\"\",\"next_focus\":\"\",\"unclear\":[]}。"
            "每个本课学生都有一项，无原文依据就留空。homework_status 有依据时只填完成、部分完成、未完成或未检查。"
            "\n输入：\n" + json.dumps(payload, ensure_ascii=False)
        )},
    ]
