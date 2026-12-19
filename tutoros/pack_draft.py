"""Turn a teacher's four inputs into a reviewable, data-only starter pack."""
from difflib import get_close_matches
from hashlib import sha256
from io import BytesIO
import json
from time import monotonic
from zipfile import ZIP_DEFLATED, ZipFile

from tutoros.ai_task import run_json_task
from tutoros.jobs import register
from tutoros.pack_audit import PackCall, digest, pack_operation
from tutoros.subject_packs import active_pack, import_pack, install_pack_with_cards
from tutoros.subjects import ENGLISH, MATH, scoped_subject_key, subject_key
from tutoros.teaching import clean_text


STAGES = ("小学", "初中", "高中")
LAYOUTS = dict(zip(STAGES, ("primary_grid", "standard_a4", "dense_a4")))
CONSTITUTION = {
    "profile": "学科画像与复合拆解",
    "cognition": "基础、应用、迁移梯度",
    "materials": "材料筛选",
    "local_exam": "本地考法与设问",
    "misconceptions": "高频易错与干扰项",
    "scoring": "解析与采分",
    "red_lines": "命题红线",
    "templates": "组卷模板使用原则",
}
ROUTES = ("draft", "verify", "session", "export")
QUESTION_TYPES = ("choice", "fill", "solution", "short_answer", "reading", "cloze", "task_reading", "writing", "grammar_fill", "word_fill")
META_SKILL = """你为教师设计可复核的轻学科包，供手工备课、记录和反馈。只输出 JSON。
教材版本与地区仅用于建议章节，不声称核对过官方目录。按学段给出 4–8 个章节，每章 1–4 个知识点。
给 4–6 张方法卡，每张都是教师可执行的备课、诊断、评价或排版方法，少写空话。
答复格式：{"chapters":[{"name":"章名","points":["知识点"]}],
"cards":[{"title":"标题","rule":"具体方法"}],"layout":"小学/初中/高中之一"}。
按输入学段返回 layout，章节和方法卡用中文，无链接或可执行内容。"""


def _body(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode()


def _install(db, manifest, files, *, activate=True, previous=None, initial_cards=()):
    manifest = {**manifest, "files": {name: sha256(content).hexdigest() for name, content in files.items()}}
    archive = BytesIO()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as output:
        output.writestr("manifest.json", _body(manifest))
        for name, content in files.items():
            output.writestr(name, content)
    return install_pack_with_cards(db, archive.getvalue(), activate=activate, previous=previous, initial_cards=initial_cards)


def generation_info(*, region, stage, subject, edition, material="", tier=None, volumes=""):
    stage = clean_text(stage,"学段",40,required=True)
    info = {key: clean_text(value, key, 40, required=True) for key, value in
            {"地区": region, "学科": subject, "教材版本": edition}.items()}
    import re
    chosen = list(dict.fromkeys(x.strip() for x in re.split("[、,，;；\n]",volumes) if x.strip()))
    if tier and not 1 <= len(chosen) <= 2:
        raise ValueError("请选择 1 至 2 册教材。")
    return {"tier":tier,"input": {**info, "学段": stage, **({"册次":chosen} if chosen else {})}, "material": clean_text(material, "教材参考", 12000)}


def _resolve_pack_scope(db, details):
    """Return (subject_id, display_name) isolating cross-stage/edition packs and built-in math/english."""
    from tutoros.database import connection
    raw_name = details["学科"].strip()
    stage = details["学段"].strip()
    region = details["地区"].strip()
    edition = details["教材版本"].strip()
    base_id = subject_key(raw_name)
    needs_scoped = base_id in (ENGLISH, MATH)
    if not needs_scoped:
        existing = active_pack(db, base_id, allow_unregistered=True)
        if existing is not None:
            old_scope = existing.section("catalog", {}).get("teaching_scope") or {}
            old_stage = str(old_scope.get("学段") or existing.manifest.get("layout", {}).get("stage") or "").strip()
            old_edition = str(old_scope.get("教材版本") or "").strip()
            if (old_stage and old_stage != stage) or (old_edition and old_edition != edition):
                needs_scoped = True
    if not needs_scoped:
        return base_id, raw_name
    scoped_id = scoped_subject_key(raw_name, stage=stage, region=region, edition=edition)
    with connection(db) as conn:
        row = conn.execute("SELECT name FROM subjects WHERE id=?", (scoped_id,)).fetchone()
        if row is not None:
            return scoped_id, row["name"]
        used_names = {r["name"] for r in conn.execute("SELECT name FROM subjects")}
    base_label = raw_name if stage in raw_name else f"{stage}{raw_name}"
    if base_label not in used_names:
        return scoped_id, base_label[:40]
    with_edition = f"{base_label}（{edition}）"[:40]
    if with_edition not in used_names:
        return scoped_id, with_edition
    return scoped_id, f"{base_label}·{scoped_id[-6:]}"[:40]


def _named(value, label, limit=100):
    return clean_text(value, label, limit, required=True)


def _required_branches(info):
    subject = info.get("学科","")
    if "浙江" in info.get("地区","") and "社会" in subject and info.get("学段")=="初中":
        required = {"历史":("历史",),"地理":("地理",),"道法":("道法","道德与法治")}
    elif "科学" in subject:
        required = {"物理":("物理",),"化学":("化学",),"生物":("生物",),"地球科学":("地",)}
    elif subject=="语文":
        required = {name:(name,) for name in ("积累","阅读","写作")}
    else:
        return {}
    return required


def _check_coverage(info, modules, books):
    required = _required_branches(info)
    points = {key for rows in books.values() for row in rows for key in row["points"]}
    covered = {module.get("discipline","") for module in modules if any(p["id"] in points for p in module["points"])}
    missing = [name for name,aliases in required.items() if not any(a in d for a in aliases for d in covered)]
    if missing:
        raise ValueError("这份教材目录的单元尚未关联板块考点："+"、".join(missing))


def _profile(reply, info):
    from tutoros.knowledge import SUBJECT_CATEGORIES

    category = reply.get("subject_category")
    if category not in SUBJECT_CATEGORIES:
        raise ValueError("缺少学科大类。")
    branches = reply.get("disciplines")
    if not isinstance(branches, list) or not branches or len(branches) > 12:
        raise ValueError("缺少学科画像或子科。")
    branches = [_named(name, "子科", 40) for name in branches]
    zhejiang_social = "浙江" in info["地区"] and info["学段"] == "初中" and "社会" in info["学科"]
    raw_modules = reply.get("modules")
    if not isinstance(raw_modules, list) or not 3 <= len(raw_modules) <= 80:
        raise ValueError("需要 3 至 40 个知识模块。")
    modules = {}
    point_index = {}
    for raw in raw_modules:
        if not isinstance(raw, dict) or raw.get("discipline") not in branches:
            raise ValueError("知识模块须标注所属子科。")
        name = _named(raw.get("name"), "模块")
        branch = raw["discipline"]
        module_id = "L" + sha256(_body([branch, name])).hexdigest()[:16]
        raw_points = raw.get("points")
        if not isinstance(raw_points, list) or not 1 <= len(raw_points) <= 20 or module_id in modules:
            raise ValueError("模块须有独立名称和考点。")
        points = []
        for raw_point in raw_points:
            point = _named(raw_point, "考点")
            key = module_id + "." + sha256(point.encode()).hexdigest()[:12]
            if any(item["id"] == key for item in points):
                continue
            points.append({"id": key, "name": point})
            point_index.setdefault(point, {})[key] = point
        modules[module_id] = {"id": module_id, "name": name, "discipline": branch, "points": points}
    if set(branches) - {module["discipline"] for module in modules.values()}:
        raise ValueError("每门子科须有对应知识模块。")
    raw_books = reply.get("books")
    if not isinstance(raw_books, dict) or not raw_books:
        raise ValueError("教材目录缺少册次。")
    books = {}
    for raw_book, chapters in raw_books.items():
        book = _named(raw_book, "册次")
        if "待核" in book or not isinstance(chapters, list) or not chapters:
            raise ValueError("每册需要实际的单元目录。")
        units = []
        for chapter in chapters:
            if not isinstance(chapter, dict) or not isinstance(chapter.get("points"), list):
                raise ValueError("教材单元缺少考点。")
            title = _named(chapter.get("title"), "单元")
            names = [_named(point, "单元考点") for point in chapter["points"]]
            if not names:
                raise ValueError("教材单元缺少考点。")
            matched_points = {}
            review_points = []
            known_names = list(point_index.keys())
            for name in names:
                if name in point_index:
                    matched_points.update(point_index[name])
                    continue
                close = get_close_matches(name, known_names, n=1, cutoff=0.55)
                if close:
                    matched_points.update(point_index[close[0]])
                    review_points.append({"name": name, "matched": close[0], "reason": "fuzzy_match"})
                    continue
                # Auto-attach minor paraphrased unit points to the first module so pack generation never aborts on wording drift,
                # but explicitly flag as needs_review so unverified bindings are never reported as verified.
                fallback_mod = next(iter(modules.values()))
                new_key = fallback_mod["id"] + "." + sha256(name.encode()).hexdigest()[:12]
                if not any(item["id"] == new_key for item in fallback_mod["points"]):
                    fallback_mod["points"].append({"id": new_key, "name": name})
                point_index.setdefault(name, {})[new_key] = name
                known_names.append(name)
                matched_points[new_key] = name
                review_points.append({"name": name, "matched": name, "reason": "unmatched_fallback"})
            unit_row = {"title": title, "points": matched_points,
                        "binding_status": "needs_review" if review_points else "verified"}
            if review_points:
                unit_row["review_points"] = review_points
            units.append(unit_row)
        books[book] = units
    if info.get("册次"):
        if set(info["册次"]) - set(books):
            raise ValueError("所选册次的目录尚未补齐。")
        books = {book:books[book] for book in info["册次"]}
    elif zhejiang_social and len(books) < 6:
        raise ValueError("浙江初中社会教材目录须覆盖七至九年级，上下册都有单元。")
    _check_coverage(info, modules.values(), books)
    all_units = [u for rows in books.values() for u in rows]
    binding_summary = {
        "verified_units": sum(1 for u in all_units if u.get("binding_status") == "verified"),
        "needs_review_units": sum(1 for u in all_units if u.get("binding_status") == "needs_review"),
        "fuzzy_matches": sum(1 for u in all_units for rp in u.get("review_points", ()) if rp.get("reason") == "fuzzy_match"),
        "fallback_attachments": sum(1 for u in all_units for rp in u.get("review_points", ()) if rp.get("reason") == "unmatched_fallback"),
    }
    return category, {"modules": list(modules.values()), "books": books, "disciplines": branches,
                      "origin": "AI 教材目录 · 待教师校准", "teaching_scope": info,
                      "binding_summary": binding_summary}


def assessment_settings(raw, *, generated=False):
    if not isinstance(raw, dict):
        raise ValueError("缺少学科设置。")
    constitution, presets, layout = (raw.get(key) for key in ("constitution", "assessments", "layout"))
    if not isinstance(constitution, dict) or set(constitution) != set(CONSTITUTION):
        raise ValueError("请填写完整的八项学科宪法。")
    if generated and isinstance(presets, list):
        presets = {item["name"]: item for item in presets
                   if isinstance(item, dict) and isinstance(item.get("name"), str)}
    template_origin = "模型草稿"
    if generated and (not isinstance(presets, dict) or len(presets) < 2):
        presets = dict(presets) if isinstance(presets, dict) else {}
        for name, minutes, count in (("随堂小测", 15, 5), ("单元练习", 30, 10)):
            presets.setdefault(name, {"minutes": minutes, "sections": [
                {"type": "choice", "count": count, "score": 2, "lines": 0}]})
        template_origin = "含本机补齐的组卷模板，请按教学需要调整"
    if generated and len(presets) > 3:
        presets = dict(list(presets.items())[:3])
    if not isinstance(presets, dict) or not 2 <= len(presets) <= 3:
        raise ValueError("请提供两至三套组卷模板。")
    result = {}
    for name, preset in presets.items():
        sections = preset.get("sections") if isinstance(preset, dict) else None
        if not isinstance(sections, list) or not 1 <= len(sections) <= 8:
            raise ValueError("每套模板须有题型和题量。")
        rows = []
        for section in sections:
            raw_type = section.get("section_type") or section.get("type") if isinstance(section, dict) else None
            if not isinstance(section, dict) or raw_type not in QUESTION_TYPES:
                raise ValueError("请选择受支持的题型。")
            raw_score = section.get("score_each", section.get("score"))
            raw_lines = section.get("lines", 0)
            if (type(section.get("count")) is not int or not 1 <= section["count"] <= 40
                    or not isinstance(raw_score, (int, float)) or isinstance(raw_score, bool) or not 0.5 <= float(raw_score) <= 100
                    or type(raw_lines) is not int or not 0 <= raw_lines <= 30):
                raise ValueError("请核对题量、每题分值和作答留白。")
            score_val = int(raw_score) if float(raw_score).is_integer() else round(float(raw_score), 2)
            row = {"type": raw_type, "count": section["count"], "score": score_val, "lines": raw_lines}
            if isinstance(section.get("title"), str) and section["title"].strip():
                row["title"] = section["title"].strip()[:40]
            rows.append(row)
        if sum(row["count"] for row in rows) > 40:
            raise ValueError("每套卷最多 40 道题。")
        minutes = preset.get("minutes", 20)
        if type(minutes) is not int or not 1 <= minutes <= 180:
            raise ValueError("用时须为 1 至 180 分钟。")
        result[_named(name, "模板名称", 50)] = {"minutes": minutes, "sections": rows}
    settings = {"constitution": {key: _named(constitution[key], label, 1800)
                                  for key, label in CONSTITUTION.items()}, "assessments": result}
    if generated:
        settings["template_origin"] = template_origin
    if not generated:
        if not isinstance(layout, dict) or layout.get("preset") not in LAYOUTS.values():
            raise ValueError("请选择小学、初中或高中排版预设。")
        settings["layout"] = {"preset": layout["preset"], "stage": next(
            stage for stage, preset in LAYOUTS.items() if preset == layout["preset"])}
    return settings


def _methods(raw):
    cards, routes = {}, {}
    for phase in ROUTES:
        phase_cards = raw.get(phase) if isinstance(raw, dict) else None
        if not isinstance(phase_cards, list) or not 2 <= len(phase_cards) <= 3:
            raise ValueError("每个阶段须有 2 至 3 张方法卡。")
        ids = []
        for row in phase_cards:
            if not isinstance(row, dict):
                raise ValueError("方法卡缺少标题或操作方法。")
            ident = f"PC{len(cards) + 1:02}"
            ids.append(ident)
            cards[ident] = {"id": ident, "title": _named(row.get("title"), "方法标题"),
                            "runtime_rule": _named(row.get("rule"), "操作方法", 250),
                            "status": "approved", "layer": "runtime"}
        routes[phase] = {"*": ids}
    return cards, routes


@pack_operation
def professor_pack(db, client, info, progress):
    from tutoros.prep import replace_text
    from tutoros.free_prep import _redactions

    started = monotonic()
    details = info["input"]
    tier = info.get("tier")
    scope, display_name = _resolve_pack_scope(db, details)
    context = {"教师要求": details, "教材参考": replace_text(info["material"], _redactions(db))}

    def ask(purpose, instruction, payload, validate, max_tokens):
        with PackCall(db,client,"pack:"+scope) as audit:
            return run_json_task(audit, purpose=purpose, messages=[
                {"role": "system", "content": instruction},
                {"role": "user", "content": _body(payload).decode()},
            ], validate=validate, compatible=True, max_repairs=1, timeout=180,
                max_tokens=max_tokens, temperature=.2).data

    progress("1/3 学科画像与教材目录")
    from tutoros.book_references import reference_profile
    known = reference_profile(details)
    if info.get("approved_profile"):
        category,catalog = _profile(info["approved_profile"],details)
        catalog["origin"]="AI 目录 · 教师已核对"
    elif known:
        category,catalog = _profile(known,details)
        catalog.update(origin="本机版本目录，考点为教学建议",sources=known["sources"])
    else:
        branches = list(_required_branches(details))
        scope_hint = {"disciplines": branches, "模块分组": "discipline 逐字取自 disciplines，每个板块至少一个模块且每个板块至少一个考点原名被所选单元收录。"} if branches else {}
        profile = ask("subject_pack_profile", """你协助教师编制教学参考。只返回 JSON。
按地区、学科、教材版本与学段列出所有实际开课册次和单元，优先用教师参考材料。
输入有 disciplines 时原样使用这个数组，作为教学板块。否则按地区和学科拆出实际子科。
按独立知识模块组织 3–40 个模块。模块与考点名称须具体，同名考点尽量补上范围。
册次使用可辨认的名称（如七年级上册），每册列全单元，每单元复用模块中的考点原名。
不声称核对过官方来源，不以待核目录代替实际单元；不猜造原文引文。
格式：{"subject_category":"language/stem/humanities 三选一","disciplines":["子科"],"modules":[
{"name":"模块","discipline":"子科","points":["考点"]}],"books":{"册次":[{"title":"单元","points":["考点"]}]}}。""",
        {**context,**scope_hint,"课程范围":"只生成所选册次，册名与输入完全一致，每册列完整单元。"}, lambda result: (result if _profile(result,details) else None), 11000)
        if tier:
            return {"needs_confirmation":True,"profile":profile,"input":details}
        category,catalog = _profile(profile,details)

    units = [(book,i) for book,rows in catalog["books"].items() for i in range(len(rows))]
    if info.get("selected_units") is not None:
        chosen = [tuple(pair) for pair in info["selected_units"]]
        if not chosen or not set(chosen).issubset(units):
            raise ValueError("选定的单元与这份教材目录不一致，请重新选择。")
        units = chosen
    progress("2/3 学科宪法、组卷模板与方法卡")
    def rules(result):
        return assessment_settings(result, generated=True), (({}, {}) if tier == "light" else _methods(result.get("methods")))

    settings, (cards, routes) = ask("subject_pack_rules", f"""为教师制定能直接执行的命题与备课规范，只返回 JSON。
constitution 对象必须有这八个键：{json.dumps(CONSTITUTION, ensure_ascii=False)}，值是中文具体规定。
写出基础/应用/迁移的可观察差异；材料须逐一通过相关性、可信度、可读与公平、可判分。
本地考法缺乏来源时写作备课参考。语言类写语言证据与作答限制，理科写可验算原始条件、公式和单位，
人文类写材料证据、观点与采分点。给适用于本学科的易错词典、干扰项、反例红线。
assessments 是以模板名称为键的 JSON 对象。严格按照这个完整结构设计两套不同的卷：
{{"assessments":{{"单元小测":{{"minutes":15,"sections":[{{"type":"choice","count":5,"score":2,"lines":0}}]}},
"综合练习":{{"minutes":30,"sections":[{{"type":"solution","count":3,"score":5,"lines":4}}]}}}}}}。
题型可选 choice、fill、solution。methods 分 {", ".join(ROUTES)} 四阶段，每阶段数组含 2–3 个
{{"title":"方法卡名","rule":"可执行步骤，60 字内"}}，用于实际出题、盲审、备课和导出。""",
        {"教师要求": details, "学科大类": category, "子科": catalog["disciplines"],
         "方法卡要求": "轻量版直接省略 methods，宪法每项限两句话。" if tier == "light" else "附方法卡。",
         "模块": [module["name"] for module in catalog["modules"]]}, rules, 2500 if tier == "light" else 5700)

    progress("3/3 首批核心知识卡")
    modules = catalog["modules"]
    core = list({module["discipline"]: module for module in reversed(modules)}.values())[:4]
    core += [module for module in modules if module not in core][:min(4, len(modules)) - len(core)]
    if tier:
        core = []
    files = {"catalog.json": _body(catalog), **{f"cards/{key}.json": _body(value) for key, value in cards.items()}}
    manifest = {"schema_version": 1, "id": "professor-" + sha256(_body(details)).hexdigest()[:20],
                "subject_id": scope, "subject_name": display_name, "subject_category": category,
                "version": "3.0+" + sha256(_body([catalog, cards, settings])).hexdigest()[:16],
                "cards": {key: f"cards/{key}.json" for key in cards}, "routes": routes,
                "catalog": "catalog.json", "layout": {"stage": details["学段"], "preset": LAYOUTS.get(details["学段"], "standard_a4")},
                **settings}
    if tier:
        manifest["build_tier"] = tier
        manifest["version"] = "3.0+" + sha256(_body([catalog,cards,settings,tier])).hexdigest()[:16]
        progress("3/3 保存已完成的学科包")
    _install(db, manifest, files)
    from backend.app.services.subject_specs import resolve_subject
    from tutoros.database import connection
    from tutoros.subject_rules import defaults as rule_defaults, write_rules
    with connection(db) as conn:
        if not conn.execute("SELECT 1 FROM subject_rule_overrides WHERE subject_id=?", (scope,)).fetchone():
            write_rules(conn, scope, rule_defaults(resolve_subject(details["学科"])))
    initial_added = 0
    added = {"cards":0,"questions":0,"gaps":[]}
    installed_pack = active_pack(db, scope)
    installed_ref = [installed_pack.manifest["id"], installed_pack.manifest["version"], installed_pack.digest] if installed_pack else None
    if tier in ("standard","deep"):
        from tutoros.pack_slices import fill
        added = fill(db,client,scope,tier,units if tier=="deep" else units[:3],"all",progress,reference=installed_ref)
    elif core:
        from tutoros.pack_slices import _fill_cards, inventory
        chosen={m["id"] for m in core}
        pack=installed_pack
        for row in inventory(db,scope,reference=installed_ref):
            batch=[m for m in row["modules"] if m["id"] in chosen]
            if not batch:
                continue
            identity=digest([scope,pack.digest,row["book"],row["index"],list(row["points"]),[m["id"] for m in batch]])
            initial_added+=_fill_cards(db,client,scope,row,batch,pack,catalog,identity)
            chosen.difference_update(m["id"] for m in batch)
        after={key for row in inventory(db,scope,reference=installed_ref) for key in row["card_ids"]}
        added["gaps"]=[m["name"]+" 待补知识卡" for m in core if m["id"] not in after]
    return {"questions":added["questions"],"gaps":added["gaps"],"incomplete":added.get("incomplete",[]),"subject_id": scope, "elapsed_seconds": monotonic() - started, "modules": len(modules),
            "books": len(catalog["books"]), "methods": len(cards), "cards": initial_added+added["cards"],
            "templates": len(settings["assessments"]), "template_origin":settings["template_origin"]}


@register("subject_pack_slice")
def slice_job(db, params, progress):
    from tutoros.library_jobs import _client
    from tutoros.pack_slices import fill
    return fill(db,_client(db),params["subject_id"],params["tier"],[tuple(row) for row in params["units"]],params["mode"],progress,
                reference=params.get("pack_ref"))


def save_settings(db, subject, reference, body):
    pack = active_pack(db, subject)
    if not pack or not pack.manifest.get("constitution"):
        raise ValueError("这个学科包没有可编辑的学科宪法。")
    manifest = {**pack.manifest, **assessment_settings(body)}
    manifest["version"] = "3.1+" + sha256(_body(manifest)).hexdigest()[:16]
    _install(db, manifest, {name: pack.read(name) for name in pack.manifest["files"]}, previous=reference)
    return manifest["version"]


def recalibrate(db, subject, reference, books):
    pack = active_pack(db,subject)
    if not pack or not pack.manifest.get("constitution"):
        raise ValueError("请先启用带教材目录的学科包。")
    catalog = pack.section("catalog",{})
    point_names = {p["id"]:p["name"] for m in catalog["modules"] for p in m["points"]}
    if not books or not all(isinstance(book,str) and book.strip() and rows for book,rows in books.items()):
        raise ValueError("每册至少保留一个单元。")
    calibrated = {}
    for book,rows in books.items():
        calibrated[book]=[]
        for row in rows:
            points=row.get("points")
            if not isinstance(points,list) or not points or any(p not in point_names for p in points):
                raise ValueError("每个单元须选择本学科目录内的考点。")
            calibrated[book].append({"title":_named(row.get("title"),"单元名称"),"points":{p:point_names[p] for p in points}})
    _check_coverage(catalog.get("teaching_scope",{}),catalog["modules"],calibrated)
    files = {name:pack.read(name) for name in pack.manifest["files"]}
    files[pack.manifest["catalog"]] = _body({**catalog,"books":calibrated,"origin":"教师已校准"})
    manifest = {**pack.manifest,"version":"3.2+"+sha256(files[pack.manifest["catalog"]]+pack.digest.encode()).hexdigest()[:16]}
    _install(db,manifest,files,previous=reference)
    return manifest["version"]


@register("subject_pack")
def professor_job(db, params, progress):
    from tutoros.library_jobs import _client
    return professor_pack(db, _client(db), params, progress)


@pack_operation
def draft_pack(db_path, client, *, region, stage, subject, edition):
    info = {key: clean_text(value, key, 40, required=True) for key, value in
            {"地区": region, "学科": subject, "教材版本": edition}.items()}
    if stage not in STAGES:
        raise ValueError("请选择学段。")
    info["学段"] = stage

    def decode(reply):
        try:
            chapters, cards = reply["chapters"], reply["cards"]
            if not (4 <= len(chapters) <= 8 and 4 <= len(cards) <= 6 and reply["layout"] == stage):
                raise ValueError("轻包须包含 4–8 章、4–6 张方法卡及对应的学段排版档位。")
            modules = []
            for i, chapter in enumerate(chapters, 1):
                points = chapter["points"]
                if not isinstance(points, list) or not 1 <= len(points) <= 4:
                    raise ValueError("每章须包含 1–4 个知识点。")
                modules.append({
                    "id": f"L{i:02}", "name": clean_text(chapter["name"], "章节", 80, required=True),
                    "points": [{"id": f"L{i:02}.{j}", "name": clean_text(point, "知识点", 80, required=True)}
                               for j, point in enumerate(points, 1)],
                })
            methods = [{"id": f"LS{i:02}", "title": clean_text(card["title"], "卡片标题", 80, required=True),
                        "runtime_rule": clean_text(card["rule"], "方法", 250, required=True),
                        "status": "draft", "layer": "kb_archive"}
                       for i, card in enumerate(cards, 1)]
            return modules, methods
        except (KeyError, TypeError):
            raise ValueError("模型返回的学科包结构不完整。") from None

    started = monotonic()
    with PackCall(db_path,client,"draft:"+subject_key(info["学科"])) as audit:
        modules, cards = run_json_task(
            audit, purpose="subject_pack_draft",
            messages=[{"role": "system", "content": META_SKILL}, {"role": "user", "content": _body(info).decode()}],
            validate=decode, max_repairs=0, max_tokens=1800, timeout=25, temperature=.2,
        ).data
    scope = subject_key(info["学科"])
    chapters = [{"title": module["name"], "points": {point["id"]: point["name"] for point in module["points"]}}
                for module in modules]
    catalog = {"modules": modules, "books": {"待核教材目录": chapters}, "origin": "AI 生成 · 待教师核对", "teaching_scope": info}
    files = {"catalog.json": _body(catalog), **{f"cards/{c['id']}.json": _body(c) for c in cards}}
    layout = {"小学": "primary_grid", "初中": "standard_a4", "高中": "dense_a4"}[stage]
    manifest = {"schema_version": 1, "id": "light-" + sha256(_body(info)).hexdigest()[:20],
                "subject_id": scope, "subject_name": info["学科"],
                "version": "1.0+" + sha256(_body([modules, cards])).hexdigest()[:12],
                "files": {name: sha256(body).hexdigest() for name, body in files.items()},
                "cards": {card["id"]: f"cards/{card['id']}.json" for card in cards},
                "catalog": "catalog.json", "layout": {"stage": stage, "preset": layout}}
    archive = BytesIO()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as output:
        output.writestr("manifest.json", _body(manifest))
        for name, content in files.items():
            output.writestr(name, content)
    sid, _ = import_pack(db_path, archive.getvalue())
    return sid, monotonic() - started

def volume_version(db, subject, book, chapters, *, replace=False):
    """Build a new catalog version from the active archive without changing its pointer."""
    from tutoros.database import connection
    from tutoros.subject_packs import active_pack
    from tutoros.subjects import require_subject
    from uuid import uuid5, NAMESPACE_URL
    with connection(db) as conn:
        name = require_subject(conn,subject)["name"]
    pack = active_pack(db, subject)
    if pack and pack.archive is None:
        raise ValueError("内置英语目录已有教材册次。")
    manifest = dict(pack.manifest) if pack else {"schema_version":1,"subject_id":subject,"subject_name":name,
        "id":"volume-"+sha256(subject.encode()).hexdigest()[:16]}
    files = {p:pack.read(p) for p in manifest.get("files",{})}
    catalog = pack.section("catalog",{}) if pack else {}
    modules = catalog.setdefault("modules",[])
    units = []
    def ident(*parts):
        return "V"+uuid5(NAMESPACE_URL,json.dumps([subject,book,*parts],ensure_ascii=False)).hex[:16]
    for chapter in chapters:
        title = clean_text(chapter["title"],"单元名",120,required=True)
        module = next((m for m in modules if m["name"]==title),None)
        if module is None:
            module = {"id":ident(title),"name":title,"points":[]}
            modules.append(module)
        points = {}
        for raw in chapter["points"]:
            label = clean_text(raw,"考点",120,required=True)
            point = next((p for p in module["points"] if p["name"]==label),None)
            if point is None:
                point = {"id":ident(title,label),"name":label}
                module["points"].append(point)
            points[point["id"]] = label
        if not points:
            raise ValueError("单元至少需要一个考点。")
        units.append({"title":title,"points":points})
    if not units:
        raise ValueError("请填写教材目录。")
    books = catalog.setdefault("books",{})
    if books.get(book) and not replace:
        raise ValueError("此册次已有目录，请另填新册次名称。")
    books[book] = units
    if catalog.get("versions"):
        if replace:
            existing = next((version for version in catalog["versions"] if book in version.get("books", {})), None)
            if existing:
                existing["books"][book] = units
        else:
            catalog["versions"].append({"title":"教师补充目录","books":{book:units}})
    path = manifest.get("catalog")
    if not isinstance(path,str):
        path = "catalog.json"
    files[path] = _body(catalog)
    manifest.update(catalog=path,files={p:sha256(b).hexdigest() for p,b in files.items()})
    manifest["version"] = "2.0+"+sha256(_body(manifest)).hexdigest()[:16]
    buf = BytesIO()
    with ZipFile(buf,"w",compression=ZIP_DEFLATED) as out:
        out.writestr("manifest.json",_body(manifest))
        for p,b in files.items():
            out.writestr(p,b)
    import_pack(db,buf.getvalue(),activate=False)
    return {"id":manifest["id"],"version":manifest["version"],"subject_id":subject}
