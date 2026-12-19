"""Shared checks and Word downloads for saved teaching materials."""

import json
from tutoros.database import connection
from tutoros.free_documents import read_available_items, standalone_files
from tutoros.free_exam import resolve_reading_slots
from tutoros.free_prep import free_prep_version, require_free_export_ready
from tutoros.docx_export import export_docx
from tutoros.prep import get_lesson_plan
from tutoros.session_prep import get_prep, prepare_word
from tutoros.sessions import get_session


def checked_material(db_path, data, params):
    from tutoros.free_exam import attach_exam_themes
    from tutoros.free_student_paper import check_standalone_theme, independent_request

    material = data["material"]
    if data.get("quality_findings"):
        material["quality_findings"] = data["quality_findings"]
    brief = params.get("brief", "")
    attach_exam_themes(material, brief)
    refs = [
        ref
        for chapter in material["chapters"]
        for block in chapter["blocks"]
        for ref in block.get("questions", [])
    ]
    with connection(db_path) as conn:
        conn.execute("BEGIN")
        questions = {q["id"]: q for q in read_available_items(conn, refs)}
    for chapter in material["chapters"]:
        for block in chapter["blocks"]:
            if block.get("id") == "reading":
                resolve_reading_slots(
                    block,
                    [
                        questions[ref["id"]]
                        for ref in block["questions"]
                        if ref["id"] in questions
                    ],
                    brief=brief,
                )
    material["unavailable_question_ids"] = sorted(
        {r["id"] for r in refs} - questions.keys()
    )
    if not material.get("exam_spec") and (
        material.get("independent_written") or independent_request(brief)
    ):
        check_standalone_theme(material, brief, questions)
    from tutoros.free_prep import require_free_export_ready

    errors = {}
    for audience in ("student", "teacher"):
        try:
            require_free_export_ready(material, by_id=questions, audience=audience)
        except ValueError as exc:
            errors[audience] = str(exc)
    material["release_errors"] = errors
    if errors:
        material["current_release_error"] = next(iter(errors.values()))
    else:
        material.pop("current_release_error", None)
    return material


def saved_prep_download(
    db_path, source, item_id, audience, *, revision=None, person=None, layout_material=None, expected_result=None
):
    if source == "plan":
        plan = get_lesson_plan(db_path, item_id)
        if (
            plan["archived"]
            or plan["status"] == "draft"
            or plan["revision"] != revision
        ):
            raise ValueError("这份稿件已变更，请重新打开备课。")
        return export_docx(plan, audience)
    with connection(db_path) as conn:
        row = free_prep_version(conn, item_id)
        if not row or row["status"] != "done" or row["replacement_id"]:
            raise ValueError("当前稿件已变化，请返回列表打开最新稿。")
        if expected_result is not None and row["result"] != expected_result:
            raise ValueError("稿件已变化，请重新打开。")
        params, data = json.loads(row["params"]), json.loads(row["result"])
        ids = params.get("students", [])
        if person not in (ids or [None]):
            raise ValueError("所选学生与备课对象不符。")
        student = conn.execute(
            "SELECT name FROM students WHERE id=?", (person,)
        ).fetchone()
        if person is not None and student is None:
            raise ValueError("原备课的学生档案已变化。")
    if layout_material is not None:
        data["material"] = layout_material
    material = checked_material(db_path, data, params)
    require_free_export_ready(
        material, audience="teacher" if audience == "teacher_quick" else audience
    )
    if sid := params.get("session_id"):
        prep = get_prep(db_path, sid)
        session = get_session(db_path, sid)
        if (
            not prep
            or prep["blocks"].get("job_id") != item_id
            or prep["revision"] != revision
            or session["status"] != "prepared"
            or session["archived"]
        ):
            raise ValueError("本课备课已变化，请重新打开。")
        return prepare_word(
            db_path,
            sid,
            prep_revision=revision,
            print_layout=(layout_material or {}).get("print_layout"),
            student_ids=[person],
            audiences=(audience,),
        )[person][1][audience]
    if not data.get("confirmed_at"):
        raise ValueError("请先确认这份备课。")
    anchor = params.get("anchor", {})
    return standalone_files(
        db_path,
        material,
        name=student["name"] if student else "",
        date=anchor.get("日期", ""),
        minutes=anchor.get("分钟"),
        audiences=(audience,),
    )[audience]
