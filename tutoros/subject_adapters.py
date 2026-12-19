"""Select catalog, assessment and skill routing by persisted subject and pack version."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from tutoros.subject_packs import active_pack
from tutoros.subjects import ENGLISH, MATH

_METHOD_SCOPE = ContextVar("tutoros_method_scope", default=None)


@contextmanager
def pinned_cards(subject_id, reference):
    token = _METHOD_SCOPE.set((subject_id, reference))
    try:
        yield
    finally:
        _METHOD_SCOPE.reset(token)


def _pack_catalog(db_path=None, subject_id=ENGLISH, *, reference=None):
    if db_path is not None:
        if pack := active_pack(db_path, subject_id, reference=reference, allow_unregistered=subject_id == ENGLISH):
            if pack.archive is not None:
                return pack.section("catalog", {})
    if subject_id == ENGLISH:
        from tutoros.knowledge import list_modules
        from tutoros.syllabus import list_grade_books, list_units

        return {"modules": list_modules(), "books": {book: list_units(book) for book in list_grade_books()},
                "type_ids": ["choice", "fill", "cloze", "reading", "task", "writing"]}
    return {"modules": [], "books": {}, "type_ids": ["choice", "fill", "solution"]}


def catalog(db_path=None, subject_id=ENGLISH, *, reference=None):
    data = _pack_catalog(db_path, subject_id, reference=reference)
    if db_path is None:
        return data
    from tutoros.database import connection
    with connection(db_path) as conn:
        rows = conn.execute("SELECT id,topic,name FROM teacher_catalog_points WHERE subject_id=? ORDER BY id",
                            (subject_id,)).fetchall()
    topics = {}
    for ident, topic, name in rows:
        module = topics.setdefault(topic, {"id": f"local-module-{ident}", "name": topic, "points": []})
        module["points"].append({"id": f"local-point-{ident}", "name": name})
    return dict(data, modules=[*data.get("modules", []), *topics.values()])


def teaching_context(db_path, subject_id, *, reference=None):
    from backend.app.services.subject_specs import resolve_subject
    from tutoros.database import connection
    from tutoros.subjects import require_subject

    with connection(db_path) as conn:
        name = require_subject(conn, subject_id)["name"]
    pack = active_pack(db_path, subject_id, reference=reference)
    manifest = pack.manifest if pack else {}
    category = manifest.get("subject_category")
    if not category:
        with connection(db_path) as conn:
            base = conn.execute("SELECT base_card_id FROM subject_rule_overrides WHERE subject_id=?",(subject_id,)).fetchone()
        base_card_id = base[0] if base else resolve_subject(name)
        category = ("language" if base_card_id in {"english", "chinese"} else
                    "stem" if base_card_id in {"math", "physics", "chemistry", "biology", "zj_science"} else "humanities")
    return {"subject_name": name, "subject_category": category,
            "scope": (pack.section("catalog", {}).get("teaching_scope") if pack else None) or {"学科": name},
            "constitution": manifest.get("constitution", {}), "layout": manifest.get("layout", {})}


def point_labels(db_path, subject_id=ENGLISH):
    result = {point["id"]: point["name"] for module in catalog(db_path, subject_id).get("modules", [])
              for point in module.get("points", [])}
    if subject_id == MATH and db_path is not None:
        from tutoros.math_pack import PACK_ID
        from tutoros.subject_catalog import math_chapter_points
        current = active_pack(db_path, subject_id)
        if current and current.manifest["id"] == PACK_ID:
            result.update(math_chapter_points())
    return result


@dataclass(frozen=True)
class GenericAssessment:
    presets: dict

    def parse_brief(self, brief, *, minutes=None, grades=()):
        return next((preset for name, preset in self.presets.items()
                     if brief.strip() == name or brief.strip() in preset.get("aliases", ())), None)

    def short_practice(self, brief):
        return None

    def validate_item(self, item):
        return ""

    def draft(self, db_path, client, params, progress):
        from tutoros.general_exam import build
        return build(db_path, client, params, progress, self.presets)

    def swap(self, db_path, paper_id, slot_id, reason_hint, version, swap_job_id, session_id, progress):
        from tutoros.database import connection
        from tutoros.general_exam import replace_slot
        with connection(db_path) as conn:
            subject = conn.execute("SELECT subject_id FROM jobs WHERE id=?", (paper_id,)).fetchone()[0]
        return replace_slot(db_path, subject, paper_id, slot_id, version, swap_job_id, session_id, progress)


class MathAssessment(GenericAssessment):
    def parse_brief(self, brief, *, minutes=None, grades=()):
        from tutoros.math_exam import parse_preset
        return parse_preset(self.presets, brief) or super().parse_brief(brief, minutes=minutes, grades=grades)

    def draft(self, db_path, client, params, progress):
        from tutoros.math_exam import build_exam, exam_format
        return build_exam(db_path, client, params, progress,
                          exam_format(self.presets, params.get("brief"), params.get("math_format")))

    def swap(self, db_path, paper_id, slot_id, reason_hint, version, swap_job_id, session_id, progress):
        from tutoros.math_swap import replace_math_slot
        return replace_math_slot(db_path, paper_id, slot_id, version, swap_job_id, session_id, progress, mode=reason_hint)


@dataclass(frozen=True)
class EnglishAssessment:
    presets: dict = field(default_factory=dict)

    def parse_brief(self, brief, *, minutes=None, grades=()):
        from tutoros.free_exam import exam_spec
        return exam_spec(brief, minutes=minutes, grades=grades)

    def short_practice(self, brief):
        from tutoros.free_short import short_practice_spec
        return short_practice_spec(brief)

    def validate_item(self, item):
        from tutoros.exam_standard import bank_item_problems
        return bank_item_problems(item)

    def draft(self, db_path, client, params, progress):
        from tutoros.free_prep import make_material
        return make_material(db_path, client, params, progress, auto_repair=True)

    def review(self, client, batch, redact, **options):
        from tutoros.free_prep import blind_review
        return blind_review(client, batch, redact, **options)

    def swap(self, db_path, paper_id, slot_id, reason_hint, version, swap_job_id, session_id, progress):
        from tutoros.free_slot_swap import _replace
        return _replace(db_path, paper_id, slot_id, reason_hint, version, swap_job_id, session_id, progress)


def assessment(db_path=None, subject_id=ENGLISH, *, reference=None):
    if subject_id == ENGLISH:
        pack = active_pack(db_path, subject_id, reference=reference, allow_unregistered=reference is None) if db_path is not None else None
        presets = pack.section("assessments", {}) if pack and pack.archive is not None else {}
        return EnglishAssessment(presets)
    pack = active_pack(db_path, subject_id, reference=reference) if db_path is not None else None
    return (MathAssessment if subject_id == MATH else GenericAssessment)(
        pack.section("assessments", {}) if pack else {})


def resolve_cards(db_path, stage, qtypes=(), *, subject_id=ENGLISH, reference=None, short=False, explicit=None):
    current = _METHOD_SCOPE.get() if reference is None and subject_id == ENGLISH else None
    if current:
        subject_id, reference = current
    pack = (active_pack(db_path, subject_id, reference=reference, allow_unregistered=subject_id == ENGLISH)
            if db_path is not None and (not current or reference is not None or subject_id != ENGLISH) else None)
    if stage == "export" and (not pack or not pack.manifest.get("constitution")):
        return []
    if subject_id == ENGLISH and (pack is None or pack.archive is None):
        from tutoros.teaching_methods import _english_stage_context
        return _english_stage_context(db_path, stage, qtypes, short=short, explicit=explicit)
    if pack is None:
        return []
    mapping = pack.manifest.get("routes", {}).get(stage, {})
    card_paths = pack.manifest.get("cards", {})
    count, size = (2, 600) if short else (3, 1200)
    ids = [*(ident for kind in qtypes for ident in mapping.get(kind, ())), *mapping.get("*", ())]
    if explicit:
        explicit = explicit.rsplit(":", 1)[-1]
        ids = [*ids[:count - 1], explicit]
    ids = list(dict.fromkeys(ids))[:count]
    from tutoros.teaching_methods import skill_prompt
    from tutoros.subject_packs import _json

    from tutoros.teaching_methods import _methods_by_external_ids
    overrides = _methods_by_external_ids(db_path, [subject_id + ":" + ident for ident in ids])
    chosen = []
    for ident in ids:
        if ident not in card_paths:
            continue
        card = _json(pack.read(card_paths[ident]))
        if card.get("status") in {"withdrawn", "disputed"} or (card.get("layer") == "kb_archive" and ident != explicit):
            continue
        override = overrides.get(subject_id + ":" + ident)
        if override and override["status"] in ("withdrawn", "disputed"):
            continue
        rule = override["body"]["principle"] if override and override["status"] == "approved" else card.get("runtime_rule")
        if not isinstance(rule, str) or not rule.strip():
            continue
        item = {"id": f"method:{pack.manifest['id']}:{ident}", "version": card.get("version", pack.manifest["version"]),
                "package": pack.manifest["version"], "rule": rule.strip()[:250]}
        if override and override["status"] == "approved":
            item.update(package="local",version=str(override["revision"]))
        if len(skill_prompt([*chosen, item]).encode()) + 48 <= size:
            chosen.append(item)
        elif not chosen:
            while item["rule"] and len(skill_prompt([item]).encode()) + 48 > size:
                item["rule"] = item["rule"][:-1]
            if item["rule"]:
                chosen.append(item)
    return chosen
