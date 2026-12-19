"""Load only the subject and question-type instructions used by this request."""
import json
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "docs/skills/universal-teaching"
SUBJECTS = frozenset(("english", "chinese", "math", "physics", "chemistry", "biology",
                      "politics", "history", "geography", "zj_science", "zj_social", "generic"))


def resolve_subject(subject_id):
    from tutoros.subjects import subject_key
    if not isinstance(subject_id, str):
        return "generic"
    labels = ("英语", "语文", "数学", "物理", "化学", "生物", "道德与法治", "历史", "地理", "科学", "历史与社会")
    keys = ("english", "chinese", "math", "physics", "chemistry", "biology", "politics", "history", "geography", "zj_science", "zj_social")
    if subject_id in SUBJECTS:
        return subject_id
    names = dict(zip(labels, keys))
    names.update({"政治": "politics", "道法": "politics", "社会": "zj_social", "历史与社会·道法": "zj_social"})
    if subject_id.startswith("subject-"):
        for prefix in ("", "初中", "高中", "小学", "初一", "初二", "初三", "高一", "高二", "高三",
                       "浙江", "浙江初中"):
            for name, key in names.items():
                if subject_key(prefix + name) == subject_id:
                    return key
        return "generic"
    label = re.sub(r"^(?:浙江)?(?:小学|初中|高中|[初高][一二三]|[一二三四五六七八九十]年级)?\s*", "", subject_id.strip())
    return names.get(label, "generic")


@lru_cache(maxsize=12)
def _card(subject):
    return json.loads((ROOT / "subjects" / f"{subject}.json").read_text(encoding="utf-8"))


def ocr_spec(subject_id):
    card = _card(resolve_subject(subject_id))
    return ("识别歪斜文字时按实际行列恢复上下标、分数线和单位，保留条件、表头与空号。"
            "无法辨认的部分标记待核。仅转录，不依据学科常识修订原件。"
            + card["programmatic_checks"][-1])


def programmatic_checks(subject_id):
    return frozenset(_card(resolve_subject(subject_id))["programmatic_checks"])


def subject_spec(subject_id, stage, qtypes):
    subject_id = resolve_subject(subject_id)
    card = _card(subject_id)
    kinds = (qtypes,) if isinstance(qtypes, str) else qtypes
    blueprints = card["qtype_blueprints"]
    selected = dict.fromkeys(blueprints.get(kind, blueprints["solution"]) for kind in kinds)
    stage_rule = {"小学":"使用直观情境和一步数量关系。","初中":"依据已学概念安排从直接应用到两步推理。",
                  "高中":"区分必要条件和充分条件，要求解释模型适用范围。"}.get(stage,"只使用教师指定范围内的概念。")
    checks = {"math":"可计算题提供 verification 原始条件，对等式用 kind=equation、expression、right；计算用 kind=arithmetic、expression。不得提供 expected。",
              "physics":"纯数值计算提供 verification={kind:arithmetic,expression:原始算式}，将单位声明在题干，答案用数值。",
              "chemistry":"要求判断或书写方程式时，将正确项的完整方程式写入 chemical_equation。"}
    return "\n".join([
        (ROOT / "CORE_SPEC.md").read_text(encoding="utf-8"),
        f"学科 {card['meta']['name']}，学段 {str(stage)[:24]}。{stage_rule}",checks.get(subject_id,""),
        *card["domain_invariants"], card["distractor_design"], *selected,
    ])
