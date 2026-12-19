"""课本附录、写作词表与每课词表快照。"""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import re

from tutoros.syllabus import BOOKS

BOOK_CODES = dict(zip(BOOKS, ("7A", "7B", "8A", "8B", "9A", "9B")))
RESOURCE_DIR = Path(__file__).with_name("resources") / "vocabulary"
SOURCE_LABELS = {"appendix_transcribed": "附录原页转录", "appendix_text_reviewed": "附录文本转录（待原图终校）",
                 "reference_reviewed": "教辅参考选词（非完整附录）", "teacher_supplied": "老师指定词表"}


def normalized_word(text):
    return " ".join(text.strip().replace("’", "'").split()).casefold()


def validate_selection(selection):
    if not isinstance(selection, dict) or type(selection.get("version")) is not int or selection["version"] != 1:
        raise ValueError("本课词表快照无效，请重新选择词表。")
    for key in ("book", "unit_code", "source", "verification"):
        if not isinstance(selection.get(key), str) or not selection[key].strip():
            raise ValueError("本课词表缺少册别、单元或来源说明。")
    if selection["verification"] not in SOURCE_LABELS:
        raise ValueError("词表来源核对状态无效。")
    words = selection.get("words")
    if not isinstance(words, list) or not 1 <= len(words) <= 100:
        raise ValueError("本课请选择1～100个单词或短语。")
    seen = set()
    for word in words:
        if not isinstance(word, dict) or set(word) != {"en", "cn"}:
            raise ValueError("每个词条需要英文 en 和中文 cn。")
        if any(not isinstance(word[k], str) or not word[k].strip() or len(word[k]) > 200 for k in ("en", "cn")):
            raise ValueError("英文和中文释义均须填写，每项最多200字。")
        key = normalized_word(word["en"])
        if key in seen:
            raise ValueError("词表有重复词条：" + word["en"])
        seen.add(key)
    return deepcopy(selection)


def load_unit_vocabulary(book, unit_code):
    code = BOOK_CODES.get(book)
    if not code or not isinstance(unit_code, str) or not unit_code.startswith(code + "-"):
        return None
    path = RESOURCE_DIR / (code + ".json")
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    words = data["units"].get(unit_code)
    if not words:
        return None
    return {"version": 1, "book": book, "unit_code": unit_code,
            "source": data.get("unit_sources", {}).get(unit_code, data["source"]), "verification": data["verification"],
            "edition": data["edition"], "resource_version": data["version"],
            "printed_pages": data["printed_pages"], "notice": data["notice"], "words": words}


def load_writing_vocabulary() -> dict:
    """读取按主题分组的课外写作词表，保留原始层级和搭配。"""
    return json.loads((RESOURCE_DIR / "english_writing.json").read_text(encoding="utf-8"))


def word_sources():
    """按来源保存独立义项；同形词不覆盖，组卷时按来源及次序回查。"""
    data = load_writing_vocabulary()
    sources = {f"自由词/{group}": [{**w, "source": data["title"], "group": group} for w in words]
               for group, words in data["groups"].items()}
    for book, code in BOOK_CODES.items():
        resource = json.loads((RESOURCE_DIR / (code + ".json")).read_text(encoding="utf-8"))
        for unit, words in resource["units"].items():
            source = resource.get("unit_sources", {}).get(unit, resource["source"])
            sources[unit] = [{**w, "source": source, "group": unit, "level": book} for w in words]
    return sources


def resolve_requested_words(requested, pool, *, allow_function_words=False, group=""):
    """Resolve one entry per explicit word, in the teacher's original order."""
    def key(text):
        return normalized_word(re.sub(r"\s*(?:\.{3,}|…+)\s*", "...", text))

    lookup = {}
    for word in pool:
        lookup.setdefault(key(word["en"]), word)
    if allow_function_words:
        data = json.loads((RESOURCE_DIR / "english_function_words.json").read_text(encoding="utf-8"))
        groups = sorted(data["groups"], key=lambda name: not (name in group or name[2:] in group))
        for name in groups:
            for en, cn in data["groups"][name]:
                lookup.setdefault(key(en), {"en": en, "cn": cn, "source": data["source"], "group": name})
    words, absent, seen = [], [], set()
    for name in requested:
        lemma = key(name)
        if lemma in seen:
            continue
        seen.add(lemma)
        if word := lookup.get(lemma):
            words.append(word)
        else:
            absent.append(name)
    return words, absent


def select_vocabulary(record, words):
    """只保存本节课选中的词，保持顺序及来源；历史包不受词库更新影响。"""
    result = deepcopy(record)
    lookup = {word["en"]: word for word in record["words"]}
    try:
        result["words"] = [lookup[en] for en in words]
    except (KeyError, TypeError):
        raise ValueError("所选词条不在本次词表中，请刷新后重选。") from None
    return validate_selection(result)


def parse_custom_vocabulary(text, book, unit_code):
    """每行英文 | 中文；也接受制表符，拒绝静默跳过错误行。"""
    words = []
    for number, line in enumerate(text.strip().splitlines(), 1):
        if not line.strip():
            continue
        pair = re.split(r"\s*[|｜\t]\s*", line.strip(), maxsplit=1)
        if len(pair) != 2 or not all(part.strip() for part in pair):
            raise ValueError(f"词表第{number}行请写成“英文 | 中文释义”。")
        words.append({"en": pair[0].strip(), "cn": pair[1].strip()})
    return validate_selection({"version": 1, "book": book or "专项配套词表", "unit_code": unit_code,
                               "source": "老师本次提供的词表", "verification": "teacher_supplied", "words": words})


def vocabulary_from_metadata(metadata):
    if not isinstance(metadata, str) or not metadata.lstrip().startswith("{"):
        return None
    try:
        value = json.loads(metadata)
    except json.JSONDecodeError:
        raise ValueError("备课配置JSON损坏，请核对后重新保存。") from None
    selection = value.get("vocabulary")
    if selection is None:
        return None
    result = validate_selection(selection)
    unit = value.get("unit", {})
    if not isinstance(unit, dict) or result["book"] != (value.get("book") or "专项配套词表") or result["unit_code"] != unit.get("unit_code"):
        raise ValueError("保存的词表与教材或单元不一致。")
    return result


def align_plan_meanings(body, selection):
    """词卡 meaning 规定原样采用词表 cn，程序已知正确值，直接对齐，不再让模型反复猜。

    只改与本课词表同词的卡片（含英文大小写/撇号写法），返回被改过释义的英文词。
    缺词、多词仍交给 validate_plan_vocabulary 报错，因为那需要模型补写音节和助记。
    """
    if selection is None or not isinstance(body, dict):
        return []
    try:
        cards = body["student_handout"]["part2_new_vocab_and_sentences"]["phonics_drill_cards"]
    except (KeyError, TypeError):
        return []
    if not isinstance(cards, list):
        return []
    expected = {normalized_word(w["en"]): w for w in selection["words"]}
    changed = []
    for card in cards:
        if not isinstance(card, dict) or not isinstance(card.get("word"), str):
            continue
        word = expected.get(normalized_word(card["word"]))
        if word is None:
            continue
        if not isinstance(card.get("meaning"), str) or card["meaning"].strip() != word["cn"].strip():
            changed.append(word["en"])
        card["word"], card["meaning"] = word["en"], word["cn"]
    return changed


def validate_plan_vocabulary(body, selection):
    if selection is None:
        return  # 保留旧包读取能力；界面明确提示旧包没有绑定词表。
    selection = validate_selection(selection)
    expected = {normalized_word(w["en"]): w for w in selection["words"]}
    cards = body["student_handout"]["part2_new_vocab_and_sentences"]["phonics_drill_cards"]
    received = Counter(normalized_word(card["word"]) for card in cards)
    missing = [w["en"] for key, w in expected.items() if key not in received]
    extra = [card["word"] for card in cards if normalized_word(card["word"]) not in expected]
    repeated = [key for key, count in received.items() if count > 1]
    details = []
    for label, values in (("缺少这些本课词", missing), ("多出词表外的词", extra), ("这些词重复出现", repeated)):
        if values:
            details.append(label + "：" + "、".join(values[:10]))
    if details:
        raise ValueError("Part 2 本课词汇卡（phonics_drill_cards）与所选词表不一致——" + "；".join(details) +
                         "。词汇卡必须逐个对应所选词表，一个不多一个不少。")
    wrong = [f"{card['word']} 应为「{expected[normalized_word(card['word'])]['cn']}」，现为「{card['meaning']}」" for card in cards
             if card["meaning"].strip() != expected[normalized_word(card["word"])]["cn"].strip()]
    if wrong:
        raise ValueError("Part 2 本课词汇卡的中文释义（meaning）须与词表一致：" + "；".join(wrong[:10]))


_GRADE_DIGITS = {"七": "7", "7": "7", "初一": "7", "八": "8", "8": "8", "初二": "8", "九": "9", "9": "9", "初三": "9"}
_UNIT_DIGITS = {"1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}
_BOOK_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])([789][AB])(?![A-Za-z0-9])"
    r"|(七|八|九|初[一二三]|[789])\s*(?:年级)?\s*([上下])(?:册)?",
    re.I,
)
_UNIT_EXPR_RE = re.compile(
    r"(?P<full>\b[789][AB]-(?:STARTER|U[1-6])\b)"
    r"|(?P<starter>\bStarter\b)"
    r"|(?:Unit|U)\s*(?P<u_range>[1-6一二三四五六]\s*[-–—~～至到]\s*(?:(?:Unit|U)\s*)?[1-6一二三四五六])"
    r"|(?P<c_range>[1-6一二三四五六]\s*[-–—~～至到]\s*[1-6一二三四五六])\s*单元"
    r"|(?:Unit|U)\s*(?P<u_list>[1-6](?:\s*[,，、和与及]\s*(?:(?:Unit|U)\s*)?[1-6])*)"
    r"|第?\s*(?P<c_list>[1-6一二三四五六](?:\s*[,，、和与及]\s*[1-6一二三四五六])*)\s*单元",
    re.I,
)


def _expand_unit_numbers(text):
    nums = [_UNIT_DIGITS[tok] for tok in re.findall(r"[1-6一二三四五六]", text) if tok in _UNIT_DIGITS]
    if len(nums) == 2 and re.search(r"[-–—~～至到]", text):
        lo, hi = min(nums), max(nums)
        return list(range(lo, hi + 1))
    return nums


def match_vocabulary_from_text(*texts: str) -> dict:
    """从标题、范围、要求等自然语言文本中轻量匹配课本单元词表；未匹配时不报错，返回空结果。"""
    combined = "\n".join(t for t in texts if isinstance(t, str) and t.strip())
    if not combined:
        return {"unit_codes": [], "words": []}
    books = []
    for m in _BOOK_TOKEN_RE.finditer(combined):
        if m[1]:
            books.append((m.start(), m[1].upper()))
        else:
            grade = _GRADE_DIGITS.get(m[2])
            term = "A" if m[3] == "上" else "B"
            if grade:
                books.append((m.start(), f"{grade}{term}"))

    def book_at(pos):
        preceding = [code for start, code in books if start <= pos]
        return preceding[-1] if preceding else (books[0][1] if books else None)

    unit_codes = []
    for m in _UNIT_EXPR_RE.finditer(combined):
        if m.group("full"):
            unit_codes.append(m.group("full").upper())
            continue
        book = book_at(m.start())
        if not book:
            continue
        if m.group("starter"):
            if book == "7A":
                unit_codes.append("7A-STARTER")
            continue
        raw = m.group("u_range") or m.group("c_range") or m.group("u_list") or m.group("c_list") or ""
        for num in _expand_unit_numbers(raw):
            unit_codes.append(f"{book}-U{num}")

    unit_codes = list(dict.fromkeys(unit_codes))
    if not unit_codes:
        return {"unit_codes": [], "words": []}
    cache = {}
    matched_codes, words, seen = [], [], set()
    for code in unit_codes:
        book_code = code.split("-", 1)[0]
        if book_code not in cache:
            path = RESOURCE_DIR / f"{book_code}.json"
            cache[book_code] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        entries = cache[book_code].get("units", {}).get(code)
        if not entries:
            continue
        matched_codes.append(code)
        for w in entries:
            key = normalized_word(w["en"])
            if key in seen:
                continue
            seen.add(key)
            words.append({"en": w["en"], "cn": w["cn"], "unit": code})
    return {"unit_codes": matched_codes, "words": words}
