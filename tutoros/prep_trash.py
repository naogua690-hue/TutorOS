"""批量清理已作废备课，保留仍有引用的稿件。"""

from tutoros.database import connection
from tutoros.students import timestamp
from tutoros.teaching import RecordConflictError


def _job_is_referenced(conn, job_id):
    return conn.execute("""SELECT
        EXISTS(SELECT 1 FROM method_usages WHERE job_id=?) OR
        EXISTS(SELECT 1 FROM jobs j, json_tree(j.params) ref
               WHERE j.id<>? AND ref.key IN ('revises_job_id', 'job_id', 'root_job_id') AND ref.atom=?) OR
        EXISTS(SELECT 1 FROM session_preps p, json_tree(p.blocks) ref
               WHERE ref.key IN ('job_id', 'cloze_variant_job_id') AND ref.atom=?) OR
        EXISTS(SELECT 1 FROM questions q, json_tree(CASE WHEN json_valid(q.verify_info)
               THEN q.verify_info ELSE '{}' END) ref
               WHERE ref.key IN ('job_id', 'cloze_variant_job_id', 'paper_scope')
               AND CAST(ref.atom AS TEXT)=CAST(? AS TEXT)) OR
        EXISTS(SELECT 1 FROM paper_questions q, json_tree(q.snapshot) ref
               WHERE ref.key IN ('job_id', 'cloze_variant_job_id') AND ref.atom=?)""",
                        (job_id, job_id, job_id, job_id, job_id, job_id)).fetchone()[0]


def _plan_is_referenced(conn, plan_id):
    return conn.execute("""SELECT EXISTS(SELECT 1 FROM sessions WHERE plan_id=?) OR
        EXISTS(SELECT 1 FROM session_preps p, json_tree(p.blocks) ref
               WHERE ref.key='plan_id' AND ref.atom=?)""", (plan_id, plan_id)).fetchone()[0]


def clear_selected_preps(db_path, selected):
    """返回（删除数量，移除但保留追溯数量）。选项有变化时整批回滚。"""
    removed = hidden = 0
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        # 同一批同时选中被引用稿和引用稿时，按确认时的引用关系分类。
        decisions = []
        for source, item_id in dict.fromkeys(selected):
            if source == "job":
                row = conn.execute("""SELECT 1 FROM jobs WHERE id=? AND kind='free_prep'
                    AND json_extract(params,'$.archived_at') IS NOT NULL AND hidden_from_trash=0""",
                                   (item_id,)).fetchone()
                referenced = row and _job_is_referenced(conn, item_id)
            elif source == "plan":
                row = conn.execute("""SELECT 1 FROM lesson_plans WHERE id=? AND archived=1 AND hidden_from_trash=0""",
                                   (item_id,)).fetchone()
                referenced = row and _plan_is_referenced(conn, item_id)
            else:
                raise ValueError("备课来源无效。")
            if not row:
                raise RecordConflictError("所选备课已变化，请刷新后重新选择。")
            decisions.append((source, item_id, referenced))

        for source, item_id, referenced in decisions:
            if referenced:
                if source == "job":
                    conn.execute("UPDATE jobs SET hidden_from_trash=1 WHERE id=?", (item_id,))
                else:
                    conn.execute("""UPDATE lesson_plans SET hidden_from_trash=1, revision=revision+1,
                                 updated_at=? WHERE id=?""", (timestamp(), item_id))
                hidden += 1
            else:
                table = "jobs" if source == "job" else "lesson_plans"
                conn.execute(f"DELETE FROM {table} WHERE id=?", (item_id,))
                removed += 1
    return removed, hidden
