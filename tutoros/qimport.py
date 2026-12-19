"""PDF/图片资料导入：转图片 → deepseek-flash 识别 → 程序校验 → 入库。

只导入公开的题目和讲义资料；学生手写作业不走这里（那是后面的“作答录入”）。
资料上印的答案优先；没有印刷答案的题只能是“未验证”，印刷答案与模型作答不一致的题标为“存疑”。
"""
import base64
import hashlib
import io
import json
from pathlib import Path
import re
import threading
from typing import Callable

from tutoros.autoprep import strip_fence
from tutoros.database import connection
from tutoros.job_progress import check_cancelled, PreviewCancelled
from tutoros.knowledge import list_modules
from tutoros.llm import DeepSeekClient, LLMError
from tutoros.questions import (DuplicateMaterialError, QTYPES, blank_count, find_material_by_hash, save_material, save_notes,
                               save_questions, set_material_status)
from tutoros.questions import validate_question

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "library"
INBOX = LIBRARY / "inbox"
PAGES = LIBRARY / "pages"
IMPORT_MODEL = "deepseek-v4-pro"
CHUNK_PAGES = 10
SECTION_TYPES = ("choice", "fill", "cloze", "reading", "task", "writing", "listening", "other")
KIND_TO_SOURCE = {"real_exam": "real", "workbook": "workbook", "handout": "workbook", "other": "workbook"}
GAP_WORDS = ("缺", "截断", "未显示", "未见")  # 轻微模糊只提示，不算资料缺页


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


PDF_LOCK = threading.Lock()  # pypdfium2 不是线程安全的：两个线程同时转 PDF 会让整个进程崩溃


def pdf_to_jpegs(path: Path, *, scale: float = 1.6, quality: int = 80,
                 selected=None, errors=None) -> list[bytes]:
    import pypdfium2 as pdfium
    with PDF_LOCK:
        pdf = pdfium.PdfDocument(str(path))
        try:
            result = []
            for index in range(len(pdf)):
                if selected is not None and index + 1 not in selected:
                    result.append(b"")
                    continue
                try:
                    buffer = io.BytesIO()
                    pdf[index].render(scale=scale).to_pil().convert("RGB").save(buffer, "JPEG", quality=quality)
                    result.append(buffer.getvalue())
                except Exception as exc:
                    if errors is None:
                        raise
                    errors[index + 1] = f"页面转图失败（{type(exc).__name__}）"
                    result.append(b"")
            return result
        finally:
            pdf.close()


def shift_numbers(text: str, offset: int) -> str:
    return re.sub(r"\d+", lambda m: str(int(m.group()) + offset), text) if offset else text


def shift_page_mentions(text: str, offset: int) -> str:
    """把文字里的“第3页”“第1、2页”“第5-6页”换算成整份资料的页码；“第5题”不动。"""
    if not offset:
        return text
    return re.sub(r"第([\d\s、，,～~\-]+)页", lambda m: "第" + shift_numbers(m.group(1), offset) + "页", text)


def point_catalog() -> str:
    lines = []
    for module in list_modules():
        lines.append(f"{module['id']} {module['name']}（模块级编号，讲义整体属于该模块时可用）")
        lines += [f"  {p['id']} {p['name']}" for p in module["points"]]
    return "\n".join(lines)


def build_prompt(subject="初中英语", catalog=None) -> str:
    return f"""这些图片是同一份{subject}资料（试卷、练习或讲义）的连续页面。请完整识别并整理，只返回一个 JSON 对象。
资料里可能同时有“知识点讲解”和“题目”，请分开处理。

知识点编号表（所有 points 标签只能从这里选）：
{point_catalog() if catalog is None else catalog}

返回格式：
{{"document_title": "资料标题", "region": "地区，如 杭州，没有则空", "year": "年份，如 2025-2026，没有则空", "grade": "年级，如 八年级上，没有则空",
 "knowledge_notes": [{{"page": 1, "title": "条目标题", "points": ["G07.1"], "body": "讲义原文要点，表格用“列1 | 列2”的文字表示"}}],
 "sections": [{{"source": "题目出处，没有则空", "type": "choice|fill|cloze|reading|task|writing|listening|other", "instructions": "题目要求原文",
   "declared_count": 10, "passage": "短文原文，没有则空；空格写成 (1)____ 并保留括号里的提示词", "page_range": "1-2",
   "questions": [{{"no": 1, "stem": "题干", "options": ["选项内容"], "printed_answers": ["资料上印的答案"], "model_answers": ["你独立做出的答案"],
     "points": ["G03.2"], "difficulty": 2, "explanation": "简短中文解析", "error_tags": {{"B": "错因"}}, "confidence": "高|中|低"}}]}}],
 "unreadable": ["看不清、缺页、被截断的地方"]}}

规则：
1. 逐字识别，不改写，不补全看不到的内容；看不清就写进 unreadable，不要猜。
2. 题干里的空格统一写成 ____。语篇里的空格写成 (1)____，括号里的提示词（如 (they)）保留在语篇和题干中。
3. 选择题 options 只写选项内容，不带 A/B 字母；printed_answers 和 model_answers 对选择题写字母，如 ["B"]。
4. 一篇语篇的多个空或小题放在同一个 section，passage 只写一次；每个空是一道题，各有自己的知识点（通常1～2个，最多3个）。
5. printed_answers 只填资料上真正印出来的答案（题后答案、答案页、答案表）；资料没有印答案就给空数组，绝不能把你自己的答案填进去。
6. model_answers 是你独立做出的答案；填空题只有一个空时，多个都正确的写法都列出（如 ["farther","further"]）；一个题干里有多个空时，按空的顺序每空给一个答案。
7. 学生手写的字迹、红笔批改一律忽略。听力题 type=listening，不必拆题。
8. 讲义类内容（规则、表格、口诀、例句）放 knowledge_notes，按主题拆条，每条保留原文全部要点，points 选最相关的 1～3 个编号。
9. error_tags：选择题给每个错误选项代表的错因；填空题给常见错答的错因；没有把握就给空对象。
10. 选项里的“/”（零冠词）或“不填”如果印得模糊，一律写成 /，不要写成数字 1 或字母 l。
11. declared_count 是这一部分题头写明的题数（如“共10小题”），没有则 null。difficulty：1基础 2中等 3提高。
12. 整页无法识别时，在顶层 failed_pages 数组写入本批页码，保留其他页。共享材料或小题被截断时，对该 section 标记 incomplete=true，其他题组照常转录。"""


def _letters(values):
    return [str(v).strip().upper()[:1] for v in values if str(v).strip()]


def _answer_list(values, qtype, *, ordered=False):
    values = values if isinstance(values, list) else ([values] if values else [])
    values = [str(v).strip() for v in values if str(v).strip()]
    if qtype in ("choice", "cloze", "reading"):
        return _letters(values)
    return values if ordered else list(dict.fromkeys(values))


def convert_section(section: dict, valid_points: set, pages_hint: str = "", *, subject_id="english", strict_latex=False) -> tuple[str, dict | None, list[dict], list[dict]]:
    """把模型的一个 section 变成（题型, 语篇, 可入库的题, 被跳过的题）。"""
    qtype = section.get("type") if section.get("type") in SECTION_TYPES else "other"
    if qtype in ("listening", "other"):
        return qtype, None, [], []
    passage = {"kind": QTYPES.get(qtype, qtype), "body": str(section["passage"]).strip()} if str(section.get("passage") or "").strip() else None
    good, skipped = [], []
    for raw in section.get("questions") or []:
        if not isinstance(raw, dict):
            continue
        no = int(raw["no"]) if str(raw.get("no", "")).isdecimal() else None
        ordered = qtype == "fill" and blank_count(str(raw.get("stem") or "")) > 1
        printed = _answer_list(raw.get("printed_answers"), qtype, ordered=ordered)
        modeled = _answer_list(raw.get("model_answers"), qtype, ordered=ordered)
        given = [p for p in (raw.get("points") or []) if isinstance(p, str)]
        points = [p for p in given if p in valid_points]
        if given and not points:
            skipped.append({"no": no, "reason": "模型给的知识点编号不在编号表里：" + "、".join(given[:4]), "stem": str(raw.get("stem") or "")[:80]})
            continue
        candidate = {"no": no, "qtype": qtype, "stem": raw.get("stem"), "options": raw.get("options") or [],
                     "answers": printed or modeled, "points": points, "difficulty": raw.get("difficulty") if raw.get("difficulty") in (1, 2, 3) else 2,
                     "explanation": raw.get("explanation") or "", "error_tags": raw.get("error_tags") if isinstance(raw.get("error_tags"), dict) else {}}
        if strict_latex and isinstance(candidate["options"],list):
            from tutoros.subject_rules import normalize_option
            candidate["options"] = [normalize_option(v) for v in candidate["options"]]
        if qtype in ("task", "writing") and not candidate["answers"]:
            candidate["answers"] = []
        try:
            clean = validate_question(candidate, subject_id=subject_id, valid_points=valid_points if subject_id!="english" else None)
        except ValueError as exc:
            skipped.append({"no": no, "reason": str(exc), "stem": str(raw.get("stem") or "")[:80]})
            continue
        if printed:
            trust = "printed"
            expected = [answer.casefold() for answer in printed]
            actual = [answer.casefold() for answer in modeled]
            disagree = bool(actual) and (expected != actual if ordered else set(expected).isdisjoint(actual))
        else:
            trust, disagree = "unverified", False
        if disagree:
            trust = "flagged"
        info = {"origin": "import", "pages": section.get("page_range") or pages_hint, "model_answers": modeled,
                "printed": bool(printed), "disagree": disagree, "confidence": raw.get("confidence") or ""}
        good.append({**clean, "_trust": trust, "_info": info})
    return qtype, passage, good, skipped


def failed_pages(material):
    """这个导入器创建的资料才允许断点续传，旧资料的来源备注不改写。"""
    try:
        state = json.loads(material.get("source_note") or "{}")
    except (TypeError, ValueError):
        return []
    pages = state.get("pdf_failed_pages") if isinstance(state, dict) else None
    return sorted({n for n in pages if isinstance(n, int) and 1 <= n <= material["page_count"]}) if isinstance(pages, list) else []


def _read_chunk(client, prompt, chunk, report):
    content = [{"type": "text", "text": prompt}] + [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b).decode()}} for b in chunk]
    messages = [{"role": "user", "content": content}]
    for attempt in range(2):
        check_cancelled()
        reply = client.chat(messages, purpose="import_ocr", model=IMPORT_MODEL, max_tokens=60000,
                            temperature=0, timeout=600)
        report["tokens"] += reply.prompt_tokens + reply.completion_tokens
        try:
            if reply.finish_reason == "length":
                raise ValueError("输出被截断")
            data = json.loads(strip_fence(reply.content))
            if not isinstance(data, dict) or not any(key in data for key in ("sections", "knowledge_notes", "unreadable", "failed_pages")):
                raise ValueError("识别结果缺少题目或讲义字段")
            for key in ("sections", "knowledge_notes", "unreadable", "failed_pages"):
                value = data.get(key)
                data[key] = value if isinstance(value, list) else ([value] if value else [])
            return data
        except ValueError as exc:
            if attempt:
                raise
            messages = messages + [{"role": "assistant", "content": reply.content},
                                   {"role": "user", "content": "上一次的 JSON 无法解析：" + str(exc) + "。请返回完整、合法的 JSON。"}]


def _store_section(db_path, section, valid, strict, subject_id, source_kind, report):
    items = section.get("questions") or []
    if isinstance(items, dict):
        items = section["questions"] = [items]
    qtype, passage, good, skipped = convert_section(section, valid, subject_id=subject_id, strict_latex=strict)
    report["skipped"] += skipped
    if qtype == "listening":
        report["listening_sections"] += 1
        return
    declared = str(section.get("declared_count"))
    numbers = sorted(q["no"] for q in good + skipped if q["no"] is not None)
    gaps = []
    label = QTYPES.get(qtype, qtype)
    if any(b != a + 1 for a, b in zip(numbers, numbers[1:])):
        missing = [str(n) for a, b in zip(numbers, numbers[1:]) for n in range(a + 1, min(b, a + 11))]
        gaps.append(f"{label}部分题号不连续：{numbers[0]}～{numbers[-1]} 中" +
                    ("缺 " + "、".join(missing[:10]) if missing else "题号重复"))
    if declared.isdecimal() and int(declared) > len(good) + len(skipped):
        gaps.append(f"{label}部分题头写 {declared} 题，只识别到 {len(good) + len(skipped)} 题")
    report["gaps"] += gaps
    shared = passage or qtype in ("reading", "cloze")
    if shared and (not passage or gaps or len(good) != len(items) or section.get("incomplete") is True):
        report["gaps"].append(f"第{section['page_range']}页{label}共享材料或小题不完整，已单独留待核对。")
        return
    if not good:
        return
    rows = [{**{k: v for k, v in q.items() if not k.startswith("_")}, "trust": q["_trust"], "verify_info": q["_info"]}
            for q in good]
    result = save_questions(db_path, rows, material_id=report["material_id"], passage=passage,
                            require_complete=bool(passage), source_kind=source_kind,
                            subject_id=None if subject_id == "english" else subject_id)
    report["added"] += result["added"]
    report["duplicate"] += result["duplicate"]
    for q in good:
        report["by_trust"][q["_trust"]] = report["by_trust"].get(q["_trust"], 0) + 1


def import_pdf(db_path, client: DeepSeekClient, path: Path, *, kind: str = "real_exam", title: str = "", region: str = "", year: str = "",
               grade: str = "", on_progress: Callable[[str], None] | None = None, keep_pages: bool = True,
               pages_directory: Path | None = None, subject_id="english", retry_failed=False) -> dict:
    """正常批次保留跨页上下文，坏批次拆到单页。成功批次立即入库，续传只处理未完成页。"""
    progress = on_progress or (lambda _: None)
    path = Path(path)
    digest = file_hash(path)
    old = find_material_by_hash(db_path, digest, subject_id=subject_id)
    selected = None
    if old:
        selected = set(failed_pages(old))
        if not retry_failed or not selected:
            raise DuplicateMaterialError(old["id"])
        kind, title = old["kind"], old["title"]
    elif retry_failed:
        raise ValueError("原资料已变化，无法续传，请核对 PDF。")
    progress("正在把 PDF 转成图片…")
    errors = {}
    pages = pdf_to_jpegs(path, selected=selected, errors=errors)
    if not pages:
        raise ValueError("这个 PDF 没有页面。")
    if keep_pages:
        folder = (pages_directory or PAGES) / digest[:16]
        folder.mkdir(parents=True, exist_ok=True)
        for i, data in enumerate(pages, 1):
            if data:
                (folder / f"p{i:02d}.jpg").write_bytes(data)
    if subject_id == "english":
        valid = {p["id"] for m in list_modules() for p in m["points"]} | {m["id"] for m in list_modules()}
        prompt = build_prompt()
    else:
        from tutoros.subject_adapters import catalog
        modules = catalog(db_path, subject_id).get("modules", [])
        valid = {p["id"] for m in modules for p in m["points"]}
        prompt = build_prompt("当前学科", "\n".join(p["id"]+" "+p["name"] for m in modules for p in m["points"]))

    from tutoros.subject_rules import read_rules, RuleCompiler
    config = read_rules(db_path, subject_id)
    prompt += "\n" + RuleCompiler.compile(config, "", [], task="ocr")
    pending = selected or set(range(1, len(pages) + 1))
    report = {"material_id": old["id"] if old else None, "title": title, "pages": len(pages), "added": 0,
              "duplicate": 0, "skipped": [], "by_trust": {}, "notes": 0, "unreadable": [],
              "listening_sections": 0, "tokens": 0, "gaps": [], "cautions": []}

    def checkpoint(data):
        state = json.dumps({"pdf_failed_pages": sorted(pending)}) if pending else ""
        if report["material_id"] is None:
            report["title"] = title or str(data.get("document_title") or "").strip()[:200] or path.stem[:200]
            report["material_id"] = save_material(
                db_path, title=report["title"], kind=kind, file_hash=digest, file_name=path.name,
                region=region or str(data.get("region") or ""), year=year or str(data.get("year") or ""),
                grade=grade or str(data.get("grade") or ""), page_count=len(pages), source_note=state,
                subject_id=subject_id if subject_id != "english" else None)
        else:
            with connection(db_path) as conn:
                conn.execute("UPDATE materials SET source_note=? WHERE id=? AND coalesce(subject_id,'english')=?",
                             (state, report["material_id"], subject_id))

    def process(batch):
        start = batch[0] - 1
        page_range = str(batch[0]) if len(batch) == 1 else f"{batch[0]}～{batch[-1]}"
        progress(f"正在识别第 {page_range} 页（共 {len(pages)} 页）…")
        hint = "\n\n页码一律按本批图片的顺序数，第一张图是第1页。" if len(batch) < len(pages) else ""
        try:
            data = _read_chunk(client, prompt + hint, [pages[n-1] for n in batch], report)
        except PreviewCancelled:
            raise
        except (LLMError, OSError, ValueError, RuntimeError) as exc:
            check_cancelled()
            if len(batch) > 1:
                for number in batch:
                    process([number])
            else:
                errors[batch[0]] = f"识别失败（{type(exc).__name__}）：{str(exc)[:160]}"
            return
        check_cancelled()
        if report["material_id"] is None:
            checkpoint(data)
        failed = {start + int(n) for n in data["failed_pages"] if str(n).isdecimal() and 1 <= int(n) <= len(batch)}
        for n in failed:
            errors[n] = "未识别出页面内容"
        report["unreadable"] += [shift_page_mentions(str(u), start) for u in data["unreadable"]]
        for section in data["sections"]:
            if not isinstance(section, dict):
                report["gaps"].append(f"第{page_range}页有题组格式不完整。")
                continue
            section["page_range"] = shift_numbers(str(section.get("page_range") or ""), start) or page_range
            bounds = [int(n) for n in re.findall(r"\d+", section["page_range"])]
            if bounds and any(min(bounds) <= n <= max(bounds) for n in failed):
                section["incomplete"] = True
            try:
                _store_section(db_path, section, valid, config["check_switches"]["strict_option_latex"],
                               subject_id, KIND_TO_SOURCE[kind], report)
            except (TypeError, ValueError) as exc:
                report["gaps"].append(f"第{section['page_range']}页题组未入库：{exc}")
        notes = []
        for note in data["knowledge_notes"]:
            if isinstance(note, dict) and str(note.get("body") or "").strip():
                page = start + int(note["page"]) if str(note.get("page")).isdecimal() else start + 1
                if page not in failed:
                    notes.append({**note, "page": page})
        if notes:
            try:
                report["notes"] += save_notes(db_path, report["material_id"], notes, valid_points=valid)
            except (TypeError, ValueError) as exc:
                report["gaps"].append(f"第{page_range}页讲解摘录未入库：{exc}")
        pending.difference_update(set(batch) - failed)
        checkpoint(data)

    batches = []
    for n in sorted(pending - errors.keys()):
        if not batches or n != batches[-1][-1] + 1 or len(batches[-1]) == CHUNK_PAGES:
            batches.append([])
        batches[-1].append(n)
    if len(batches) > 1:
        report["cautions"].append(f"这份资料分 {len(batches)} 批识别，批与批交界处（" +
                                  "、".join(f"第{a[-1]}页与第{b[0]}页之间" for a,b in zip(batches, batches[1:])) +
                                  "）请对照原页核对跨页语篇。答案页分批时未能匹配的题保留为未验证。")
    for batch in batches:
        process(batch)
    checkpoint({})
    report["failed_pages"] = sorted(pending)
    report["unreadable"] += [f"第{n}页：{errors[n]}" for n in sorted(errors)]
    note = "；".join(report["gaps"] + report["unreadable"] + report["cautions"])[:1000]
    incomplete = pending or report["gaps"] or any(any(w in u for w in GAP_WORDS) for u in report["unreadable"])
    with connection(db_path) as conn:
        usable = conn.execute("SELECT 1 FROM questions WHERE material_id=? AND archived=0 LIMIT 1",
                              (report["material_id"],)).fetchone()
    # 不让残页把同份资料中完整的题目从全库选题入口一起挡掉。
    report["status"] = "incomplete" if incomplete and not usable else "pending"
    set_material_status(db_path, report["material_id"], report["status"], note, subject_id=subject_id)
    return report


def inbox_files() -> list[Path]:
    INBOX.mkdir(parents=True, exist_ok=True)
    return sorted(p for p in INBOX.iterdir() if p.suffix.lower() == ".pdf" and p.is_file())
