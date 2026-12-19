"""Teacher-requested drafts. Send only the selected teaching material."""
import json
from tutoros.ai_task import run_json_task
from tutoros.database import connection
from tutoros.free_prep import _redactions
from tutoros.library_jobs import _client
from tutoros.prep import replace_text
from tutoros.subject_adapters import catalog
from tutoros.subject_packs import active_pack
from tutoros.subjects import require_subject


def draft(db, subject, purpose, instruction, material, validate):
    with connection(db) as conn:
        name = require_subject(conn, subject)["name"]
    scope = catalog(db, subject).get("teaching_scope", {})
    pack = active_pack(db,subject)
    manifest = pack.manifest if pack else {}
    stage = scope.get("学段") or manifest.get("layout",{}).get("stage")
    track = scope.get("轨道") or manifest.get("track")
    if not track:
        track = "理科" if name in ("数学","科学","物理","化学","生物") else "人文" if name in ("社会","历史","地理","英语","语文") else ""
    context = {"学科":name,"学段":stage or "未指定","轨道":track,"教学材料":material}
    content = json.dumps(replace_text(context, _redactions(db)), ensure_ascii=False)
    return run_json_task(_client(db), purpose=purpose, max_repairs=0, timeout=60, max_tokens=3000,
        messages=[{"role":"system","content":"你协助教师备课。只返回 JSON，仅依据教学材料，不推断学生经历或成绩。"+instruction},
                  {"role":"user","content":content}], validate=validate).data
