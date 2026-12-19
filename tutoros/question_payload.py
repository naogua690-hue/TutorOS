"""Versioned, local-only data for rich question surfaces and scoring."""
import json
import re


# Frontends can record these layout intents. Essay and primary grids keep their names for later renderers.
ANSWER_SPACE_KINDS = ("choice_grid", "blank_lines", "math_workspace", "essay_grid", "primary_grid")

KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")


def _words(value):
    return isinstance(value, str) and bool(value.strip())


def validate_payload(value, *, needs_solution=False):
    if value is None:
        if needs_solution:
            raise ValueError("解答题需要分步评分方案。")
        return None
    if not isinstance(value, dict) or type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise ValueError("题目扩展字段版本不受支持。")
    if "type_id" in value and (not isinstance(value["type_id"], str) or not KEY.fullmatch(value["type_id"])):
        raise ValueError("题型细分类编号无效。")
    if "asset_pack" in value and (not isinstance(value["asset_pack"], list) or len(value["asset_pack"]) != 3
                                  or not all(_words(item) for item in value["asset_pack"])):
        raise ValueError("图形资产的学科包版本引用无效。")
    blocks = value.get("content", [])
    if not isinstance(blocks, list):
        raise ValueError("题目内容应为文字、公式及本地图形块列表。")
    for block in blocks:
        if not isinstance(block, dict):
            raise ValueError("题目扩展内容块无效。")
        kind = block.get("type")
        if kind == "text" and _words(block.get("text")):
            continue
        if kind == "math" and block.get("format") == "latex" and _words(block.get("source")):
            continue
        if kind == "image" and KEY.fullmatch(str(block.get("asset_id") or "")) and _words(block.get("alt")):
            if not {"src", "path", "url"} & block.keys() and block.get("storage", "pack") in {"pack", "subject_library"}:
                continue
        raise ValueError("题目内容块只能使用文字、LaTeX 或图形资产 ID。")
    if "answer_space" in value and value["answer_space"] not in ANSWER_SPACE_KINDS:
        raise ValueError("题目作答区类型无效。")
    if "answer_spec" in value:
        spec = value["answer_spec"]
        blanks = spec.get("blanks") if isinstance(spec, dict) else None
        if not isinstance(blanks, list) or not blanks or any(
            not isinstance(blank, dict) or not isinstance(blank.get("accepted"), list)
            or not blank["accepted"] or not all(_words(answer) for answer in blank["accepted"]) for blank in blanks
        ):
            raise ValueError("每个填空必须列出可接受答案。")
    if "rubric" in value or needs_solution:
        rubric = value.get("rubric")
        maximum = rubric.get("max_points") if isinstance(rubric, dict) else None
        if type(maximum) is not int or maximum < 1:
            raise ValueError("题目评分须指定正整数满分。")
        methods = rubric.get("methods")
        if not isinstance(methods, list) or not methods:
            raise ValueError("解答题需要至少一种解法及其采分步骤。")
        for method in methods:
            steps = method.get("steps") if isinstance(method, dict) else None
            if not isinstance(steps, list) or not steps or any(
                not isinstance(step, dict) or not _words(step.get("id")) or not _words(step.get("criterion"))
                or type(step.get("points")) is not int or step["points"] < 0 for step in steps
            ):
                raise ValueError("采分步骤需要编号、分值和判分依据。")
            if len({step["id"] for step in steps}) != len(steps) or sum(step["points"] for step in steps) != maximum:
                raise ValueError("每种解法的采分步骤须唯一且合计等于满分。")
    try:
        data = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("题目扩展字段不是有效的 JSON 数据。") from exc
    if len(data.encode()) > 128 * 1024:
        raise ValueError("题目扩展数据过大。")
    return dict(value)
