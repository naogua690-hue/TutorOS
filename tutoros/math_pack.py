"""Compatibility adapter for the published Wenzhou teaching archive."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from tutoros.subject_packs import DIGEST, _json


LEGACY_ROOT = "tutoros-math-zj-wenzhou/"
PACK_ID = "tutoros-math-zj-wenzhou"
LEGACY_SCHEMA = "tutoros-teaching-kb-2"
CARDS = {
    "MA01": "draft", "MA02": "draft", "MA03": "draft",
    "MS01": "draft", "MS02": "draft", "MS03": "draft",
    "MQ01": "verify", "MQ02": "verify", "MQ03": "verify",
    "MT01": "session", "MT02": "export",
}
GUIDES = {
    "00_AI必读_交接与使用指南.md", "01_浙教版初中数学知识图谱与命题规范.md",
    "02_Word专业排版与数学印样规范.md", "SKILL.md",
}
DIAGRAM = "right-triangle-altitude"
DIAGRAM_PATH = f"assets/{DIAGRAM}.png"
STANDARD = "浙江统考数学 120 分"
MATH_CATALOG = {
    "type_ids": ["choice", "fill", "solution"],
    "modules": [
        {"id": "M01", "name": "数与代数", "points": [{"id": "M01.1", "name": "实数与代数运算"},
                                                     {"id": "M01.2", "name": "方程、不等式与函数"}]},
        {"id": "M02", "name": "图形与几何", "points": [{"id": "M02.1", "name": "直角三角形与相似"},
                                                       {"id": "M02.2", "name": "平行四边形与圆"}]},
        {"id": "M03", "name": "统计与概率", "points": [{"id": "M03.1", "name": "数据分析与概率"}]},
    ],
}


def normalize_math_pack(bundle, names, source_hash):
    manifest = _json(bundle.read(LEGACY_ROOT + "manifest.json"))
    if (not isinstance(manifest, dict) or manifest.get("schema") != LEGACY_SCHEMA
            or manifest.get("knowledge_version") != "1.0"
            or manifest.get("region") != "浙江温州" or manifest.get("discipline") != "初中数学(浙教版新版)"):
        raise ValueError("原版浙教数学包清单不匹配。")
    cards = {ident: f"cards/{ident}.json" for ident in CARDS}
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != {*cards.values(), "index.json"}:
        raise ValueError("原版数学包清单须登记 11 张方法卡和索引。")
    expected = {LEGACY_ROOT + path for path in ({*files, *GUIDES, "manifest.json", "scripts/verify_manifest.py"})}
    if not {LEGACY_ROOT + path for path in {*files, "manifest.json"}} <= names or not names <= expected:
        raise ValueError("原版数学包含缺失或未识别的条目。")
    contents = {}
    for path, digest in files.items():
        body = bundle.read(LEGACY_ROOT + path)
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest) or sha256(body).hexdigest() != digest:
            raise ValueError(f"原版数学包 SHA-256 不匹配：{path}")
        contents[path] = body

    index = _json(contents["index.json"])
    if not isinstance(index, dict) or index.get("schema") != LEGACY_SCHEMA or index.get("entry_count") != len(CARDS):
        raise ValueError("原版数学卡片索引无效。")
    entries = index.get("entries")
    if not isinstance(entries, list) or len(entries) != len(CARDS):
        raise ValueError("原版数学卡片索引数量不符。")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise ValueError("原版数学方法卡索引项目无效。")
        ident = entry["id"]
        if ident in seen or ident not in cards or entry.get("path") != cards[ident]:
            raise ValueError("原版数学方法卡索引编号或路径无效。")
        seen.add(ident)
        card = _json(contents[cards[ident]])
        keys = ("id", "title", "role", "version", "status", "layer", "stage")
        if (not isinstance(card, dict) or any(card.get(key) != entry.get(key) for key in keys)
                or card.get("role") != ident[1] or card.get("stage") != [CARDS[ident]]
                or card.get("version") != "1.0" or card.get("layer") != "runtime" or card.get("status") != "approved"
                or not isinstance(card.get("runtime_rule"), str) or not card["runtime_rule"].strip()):
            raise ValueError(f"原版数学方法卡元数据不一致：{ident}")

    # The known upstream verifier is never copied or run. Preserve the verified card bytes exactly.
    for path in sorted(GUIDES):
        if LEGACY_ROOT + path in names:
            contents[path] = bundle.read(LEGACY_ROOT + path)
    contents[DIAGRAM_PATH] = (Path(__file__).parent / "resources" / "math" / f"{DIAGRAM}.png").read_bytes()
    draft = {"choice": ["MA01", "MS01"], "fill": ["MA01", "MS01"], "solution": ["MA01", "MA03", "MS02"],
             "algebra": ["MA01", "MS01"], "function": ["MA01", "MS03"], "geometry": ["MA03", "MS02"],
             "statistics": ["MA01", "MA02"]}
    normalized = {
        "schema_version": 1, "id": PACK_ID, "subject_id": "math", "subject_name": "数学", "version": "1.0",
        "source_archive_sha256": source_hash, "source_schema": LEGACY_SCHEMA,
        "files": {path: sha256(body).hexdigest() for path, body in contents.items()},
        "cards": cards, "catalog": MATH_CATALOG,
        "assets": {DIAGRAM: {"path": DIAGRAM_PATH, "origin": "TutorOS 自绘 · Gate 2A"}},
        "routes": {"draft": draft, "swap": draft, "verify": {"*": ["MQ01", "MQ02", "MQ03"]},
                   "session": {"*": ["MT01"]}, "export": {"*": ["MT02"]}},
        "assessments": {STANDARD: {"aliases": ["浙江统考数学", "浙江中考数学", "数学整卷"],
                                   "total": 120, "minutes": 120,
                                   "sections": {"choice": [3] * 10, "fill": [3] * 6,
                                                "solution": [6, 6, 8, 8, 10, 10, 12, 12]}}},
    }
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as output:
        output.writestr("manifest.json", json.dumps(normalized, ensure_ascii=False))
        for path, body in contents.items():
            output.writestr(path, body)
    return stream.getvalue()
