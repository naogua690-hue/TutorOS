"""Teacher-authored example for checking the math pack and all three Word editions."""
from tutoros.math_pack import DIAGRAM, PACK_ID
from tutoros.questions import get_question, save_questions
from tutoros.subject_packs import active_pack
from tutoros.subjects import MATH


SAMPLE = {
    "qtype": "solution", "stem": "如图，三角形 ABC 中，点 D 是 A 到边 BC 的垂足。",
    "difficulty": 2, "points": ["M02.1"], "options": [],
    "answers": ["（1）BC＝10 cm", "（2）h₁＝24/5 cm"],
    "explanation": "先用勾股定理求斜边，再利用等面积或直角三角形相似求高。",
    "payload": {
        "schema_version": 1, "type_id": "geometry.altitude",
        "content": [
            {"type": "math", "format": "latex",
             "source": r"\angle BAC=90^{\circ},\quad AB=\sqrt{36}\mathrm{cm},\quad AC=\frac{16}{2}\mathrm{cm}"},
            {"type": "image", "asset_id": DIAGRAM, "alt": "A 处为直角，D 在线段 BC 上，AD 垂直于 BC。"},
            {"type": "text", "text": "（1）求斜边 BC 的长。（2 分）"},
            {"type": "text", "text": "（2）用一种方法求下列表达式的值，写出过程。（6 分）"},
            {"type": "math", "format": "latex", "source": r"h_1=|AD|"},
        ],
        "core": "直角三角形三边关系、同一面积的不同表示、直角三角形相似",
        "pitfall": "用 BC 作底时，对应高是 AD。相似法须对齐顶点与对应边。长度取正值并保留单位。",
        "rubric": {"max_points": 8, "methods": [
            {"name": "同一面积的两种表示", "steps": [
                {"id": "length", "points": 2, "criterion": "化简 AB＝6、AC＝8，由勾股得 BC＝10 cm。"},
                {"id": "area", "points": 2, "criterion": "把面积表示为 AB×AC÷2 和 BC×AD÷2，并令二式相等。"},
                {"id": "height", "points": 3, "criterion": "代入并解得 AD＝24/5。"},
                {"id": "unit", "points": 1, "criterion": "按长度取正，写 h₁＝24/5 cm。"},
            ]},
            {"name": "相似三角形的对应边", "steps": [
                {"id": "length", "points": 2, "criterion": "化简两直角边，由勾股得 BC＝10 cm。"},
                {"id": "aa", "points": 2, "criterion": "由 ∠ADB＝∠CAB＝90° 且 B 角相同，判定 △ABD∽△CBA。"},
                {"id": "ratio", "points": 3, "criterion": "列 AD/AC＝AB/BC，代入得 AD＝24/5。"},
                {"id": "unit", "points": 1, "criterion": "按长度取正，写 h₁＝24/5 cm。"},
            ]},
        ]},
    },
}


def installed_math_sample(db_path, reference=None):
    pack = active_pack(db_path, MATH, reference=reference, allow_unregistered=True)
    return bool(pack and pack.manifest["id"] == PACK_ID and DIAGRAM in pack.manifest.get("assets", {}))


def save_math_sample(db_path, *, reference=None):
    if not installed_math_sample(db_path, reference):
        raise ValueError("请先导入浙教版初中数学教师技能包。")
    source = ({**SAMPLE, "payload": {**SAMPLE["payload"], "asset_pack": reference}} if reference else SAMPLE)
    result = save_questions(db_path, [source], source_kind="teacher", trust="teacher", subject_id=MATH)
    if result["ids"]:
        number = result["ids"][0]
    else:
        from tutoros.database import connection
        from tutoros.questions import fingerprint
        pack = active_pack(db_path, MATH, reference=reference)
        payload = {**SAMPLE["payload"], "asset_pack": [pack.manifest["id"], pack.manifest["version"], pack.digest]}
        fp = fingerprint({**SAMPLE, "subject_id": MATH, "payload": payload})
        with connection(db_path) as conn:
            row = conn.execute("SELECT id,archived FROM questions WHERE subject_id=? AND fingerprint=?", (MATH, fp)).fetchone()
        if row is None or row["archived"]:
            raise ValueError("这道样题已作废或图形包已经更换。")
        number = row["id"]
    item = get_question(db_path, number, subject_id=MATH)
    return {"title": "九年级数学 · 直角三角形几何样题", "subject_id": MATH,
            "math_items": [{**item, "points_value": 8}], "sections": {"solution": "解答题"}}
