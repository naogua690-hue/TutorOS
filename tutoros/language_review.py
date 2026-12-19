"""Subject-scoped language writing feedback using the configured text model."""
import json

from tutoros.ai_task import run_json_task
from tutoros.database import connection
from tutoros.jobs import register
from tutoros.subject_rules import RuleCompiler,read_rules


def corpus(db,subject,term=""):
    with connection(db) as conn:
        rows=conn.execute("""SELECT id,front,meaning,example FROM subject_memory_cards
            WHERE subject_id=? AND (instr(front,?) OR instr(meaning,?) OR instr(example,?) OR ?='')
            ORDER BY id DESC LIMIT 50""",(subject,term,term,term,term))
        return [dict(r) for r in rows]


@register("language_review")
def review(db,params,progress):
    from tutoros.library_jobs import _client
    from tutoros.free_prep import _redactions
    from tutoros.prep import replace_text
    subject=params["subject_id"]
    rules=RuleCompiler.compile(read_rules(db,subject),"",[],task="writing")
    references=[r for r in corpus(db,subject,params.get("query","")) if r["id"] in params["examples"]]
    safe=replace_text(json.dumps({"作文要求":params["instruction"],"学生作文":params["essay"],"选用语料":references},
                                 ensure_ascii=False),_redactions(db))
    progress("正在按作文要求核对原文")
    def validate(data):
        if not isinstance(data,dict) or not isinstance(data.get("feedback"),str) or not data["feedback"].strip():
            raise ValueError("模型未返回有效的作文反馈。")
        return {"feedback":data["feedback"].strip(),"example_ids":[r["id"] for r in references]}
    return run_json_task(_client(db),purpose="writing_review",messages=[{"role":"system","content":rules},
        {"role":"user","content":safe}],validate=validate,max_repairs=0).data
