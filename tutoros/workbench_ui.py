"""轻量教师首页：只汇总已保存记录，不推断排课、出席或教学结论。"""
from datetime import date
import sqlite3

import streamlit as st

from tutoros.database import connection
from tutoros.classroom import pending_points
from tutoros.classroom_ui import open_teaching
from tutoros.course_prep_ui import english_students, open_course_workspace, render_archive_course
from tutoros.free_prep import completed_free_preps
from tutoros.prep_library_ui import job_downloads, render_library
from tutoros.lessons import ACTIVE_LESSON_SQL, get_lesson
from tutoros.knowledge import get_module
from tutoros.prep import get_lesson_plan
from tutoros.prep_ui import open_prep
from tutoros.sessions import STATUS_LABELS
from tutoros.subjects import ENGLISH
from tutoros.teaching_ui import open_editor


def workbench_records(db_path, today=None, *, subject_id=None):
    day = (today or date.today()).isoformat()
    with connection(db_path) as conn:
        scope = (subject_id, subject_id)
        counts = dict(conn.execute("""SELECT status,COUNT(*) FROM lesson_plans WHERE archived=0
            AND (? IS NULL OR coalesce(subject_id,'english')=?) GROUP BY status""", scope))
        drafts = [row[0] for row in conn.execute("""SELECT id FROM lesson_plans
            WHERE archived=0 AND status='draft' AND (? IS NULL OR coalesce(subject_id,'english')=?)
            ORDER BY updated_at DESC,id DESC LIMIT 3""", scope)]
        ready = [row[0] for row in conn.execute("""SELECT id FROM lesson_plans
            WHERE archived=0 AND status='ready' AND (? IS NULL OR coalesce(subject_id,'english')=?)
            ORDER BY (target_date < ?) ASC,
                CASE WHEN target_date >= ? THEN target_date END ASC,
                target_date DESC,id DESC LIMIT 4""", (*scope, day, day))]
        lessons = [row[0] for row in conn.execute(f"""SELECT l.id FROM lessons l
            WHERE {ACTIVE_LESSON_SQL} AND (? IS NULL OR l.subject_id=?
                OR (l.subject_id IS NULL AND l.subject=(SELECT name FROM subjects WHERE id=?)))
            ORDER BY l.lesson_date DESC,l.id DESC LIMIT 3""", (*scope, subject_id))]
    return {"counts": counts, "drafts": [get_lesson_plan(db_path, pid) for pid in drafts],
            "ready": [get_lesson_plan(db_path, pid) for pid in ready],
            "lessons": [get_lesson(db_path, lid) for lid in lessons]}


def navigate(page, student_id=None):
    st.session_state.pop("course_workspace", None)
    st.session_state.pop("independent_prep_job", None)
    st.session_state.pop("creating_student", None)
    st.session_state.pop("prep_knowledge_open", None)
    st.session_state.pop("report_focus_student", None)
    st.session_state.pop("capture_feedback_session", None)
    st.session_state["page"] = page
    st.session_state.pop("prep_view_id", None)
    st.session_state.pop("free_result_id", None)
    if page == "智能备课":
        # “全部备课”应能看到全部记录，不沿用上次的学生/日期筛选。
        for key, value in (("prep_filter_student", None), ("prep_start", None),
                           ("prep_end", None), ("prep_archived", False)):
            st.session_state[key] = value
    if page == "学生档案":
        st.session_state["search"] = ""
        st.session_state["grade_filter"] = "全部年级"
    if student_id is not None:
        st.session_state["student_mobile_detail"] = True
        st.session_state["selected_student"] = student_id
        st.session_state[f"student_section_{student_id}"] = "档案"


def start_prep():
    navigate("智能备课")


def start_lesson():
    navigate("课堂记录")
    open_editor("lesson")


def open_next_action(student_id, target, session_id=None):
    if target in ("下次课", "去备课", "查看已备课"):
        open_course_workspace(student_id, session_id)
    elif target == "家长反馈":
        navigate("学生档案", student_id)
        st.session_state[f"student_section_{student_id}"] = "课堂"
        st.session_state["report_focus_student"] = student_id
        st.session_state["report_session_requested"] = session_id
        st.session_state[f"report_kind_{student_id}"] = "课后反馈"
    else:
        navigate("课堂记录")
        if target == "写课后速记":
            st.session_state["capture_open_session"] = session_id
        elif target == "讲题":
            open_teaching(session_id)
        else:
            st.session_state["session_open_requested"] = session_id


def next_actions(db_path, students, today, *, subject_id=ENGLISH):
    eligible = english_students(students) if subject_id == ENGLISH else students
    if not eligible:
        return []
    by_session = {}
    by_student = {student["id"]: [] for student in eligible}
    with connection(db_path) as conn:
        conn.execute("BEGIN")
        rows = conn.execute("""SELECT s.*,x.student_id,
            json_extract(ls.body,'$.attendance')='出席' AS attended, r.status AS report_status
            FROM sessions s JOIN session_students x ON x.session_id=s.id
            LEFT JOIN lessons l ON l.id=s.lesson_id
            LEFT JOIN lesson_students ls ON ls.lesson_id=l.id AND ls.student_id=x.student_id
            LEFT JOIN reports r ON r.session_id=s.id AND r.student_id=x.student_id AND r.kind='lesson'
            WHERE s.archived=0 AND (s.lesson_id IS NULL OR l.archived=0)
              AND coalesce(s.subject_id,'english')=?
              AND (?='english' OR EXISTS (SELECT 1 FROM student_subjects memberships
                WHERE memberships.student_id=x.student_id AND memberships.subject_id=s.subject_id))
            ORDER BY s.session_date DESC,s.id DESC,x.student_id""", (subject_id, subject_id))
        for row in rows:
            sid, student_id = row["id"], row["student_id"]
            if sid not in by_session:
                session = dict(row)
                for key in ("student_id", "attended", "report_status"):
                    del session[key]
                by_session[sid] = {**session, "student_ids": [], "modules": []}
            session = by_session[sid]
            session["student_ids"].append(student_id)
            if student_id in by_student:
                by_student[student_id].append((session, row["attended"], row["report_status"]))
        for row in conn.execute("""SELECT m.session_id,m.module_id,m.role,m.phase FROM session_modules m
            JOIN sessions s ON s.id=m.session_id LEFT JOIN lessons l ON l.id=s.lesson_id
            WHERE s.archived=0 AND (s.lesson_id IS NULL OR l.archived=0)
              AND coalesce(s.subject_id,'english')=?
              AND EXISTS (SELECT 1 FROM session_students x WHERE x.session_id=s.id)
            ORDER BY m.phase,m.module_id,m.role""", (subject_id,)):
            if row["session_id"] in by_session:
                by_session[row["session_id"]]["modules"].append(
                    {key: row[key] for key in ("module_id", "role", "phase")})
    results = []
    for student in eligible:
        sessions = by_student[student["id"]]
        active = [s for s, _, _ in reversed(sessions) if s["status"] in ("planned", "prepared")]
        upcoming = next((s for s in active if s["session_date"] >= today), None)
        captures = [s for s, attended, _ in sessions if s["status"] == "taught" and not attended]
        recorded = next((s for s, attended, _ in sessions if attended), None)
        feedback = [s for s, attended, report in sessions if attended and report != "confirmed"
                    and s["status"] in ("taught", "recorded")]
        if upcoming and upcoming["status"] == "prepared" and upcoming["session_date"] == today:
            session, action = upcoming, "讲题"
        elif captures:
            session, action = captures[0], "写课后速记"
        elif feedback:
            session, action = feedback[0], "家长反馈"
        elif upcoming:
            session, action = upcoming, "去备课" if upcoming["status"] == "planned" else "查看已备课"
        else:
            session, action = None, "下次课"
        relevant = session or recorded
        phase = "actual" if relevant and relevant["status"] in ("recorded", "reported") else "planned"
        modules = [(get_module(mid)["name"] if subject_id == ENGLISH else mid) for mid in dict.fromkeys(
            m["module_id"] for m in (relevant["modules"] if relevant else []) if m["phase"] == phase)]
        results.append({"student": student, "action": action, "session": session, "modules": modules,
                        "followups": [(target, item) for target, items in
                                      (("写课后速记", captures), ("家长反馈", feedback))
                                      for item in items if item is not session],
                        "upcoming": upcoming, "active": active, "last_class": recorded["session_date"] if recorded else None})
    return results


def _render_next_actions(db_path, students, today, jobs, plans):
    rows = next_actions(db_path, students, today.isoformat())
    if not rows:
        return set(), set()
    names = {s["id"]: s["name"] for s in students}
    by_session = {job["session_id"]:job for job in jobs if job["adopted"] and job["state"] == "待授课"}
    shown, used_jobs, used_plans = set(), set(), set()
    st.subheader("下一步")
    with st.container(border=True, key="tutor_card_next_actions"):
        for row in rows:
            student, session = row["student"], row["session"]
            session_id = session["id"] if session else None
            action = row["action"]
            shared = session and action in ("讲题", "写课后速记", "去备课", "查看已备课")
            already_shown = shared and session_id in shown
            followups = [(target, item) for target, item in row["followups"]
                         if target == "家长反馈" or item["id"] not in shown]
            if already_shown and len(row["active"]) <= 1 and not followups:
                continue
            if shared:
                shown.add(session_id)
            left, right = st.columns([3, 1], vertical_alignment="center")
            left.text("、".join(names[i] for i in session["student_ids"])
                      if shared and not already_shown else f"{student['name']} · {student['grade']}")
            if row["modules"]:
                left.caption("、".join(row["modules"]))
            if session:
                left.caption(session["session_date"])
            if row["active"]:
                upcoming = row["upcoming"]
                schedule = f"{len(row['active'])} 节已排课"
                if upcoming:
                    schedule += f" · 最近 {upcoming['session_date']}"
                if overdue := sum(item["session_date"] < today.isoformat() for item in row["active"]):
                    schedule += f" · {overdue} 节已过日期"
                with left.popover(schedule, key=f"home_schedule_{student['id']}"):
                    for item in row["active"]:
                        sid = item["id"]
                        people = "、".join(names.get(person, f"#{person}") for person in item["student_ids"])
                        label = f"{item['session_date']} · {people} · #{sid}"
                        st.write(label + f" · {STATUS_LABELS[item['status']]}")
                        with st.container(horizontal=True):
                            st.button("去备课" if item["status"] == "planned" else "查看备课",
                                      key=f"home_schedule_open_{student['id']}_{sid}", on_click=open_course_workspace,
                                      args=(student["id"], sid))
                            render_archive_course(db_path, item, label, key=f"home_schedule_archive_{student['id']}_{sid}")
            if action == "下次课":
                details = []
                if row["last_class"]:
                    details.append(f"上次上课 {row['last_class']}")
                if points := pending_points(db_path, student["id"]):
                    details.append(f"{len(points)} 个待巩固点")
                if details:
                    left.caption(" · ".join(details))
            if not already_shown:
                right.button("安排下次课" if action == "下次课" else action, key=f"home_next_{student['id']}", on_click=open_next_action,
                             args=(student["id"], action, session_id))
            for target, item in followups:
                right.button(f"{target} · {item['session_date']} · #{item['id']}", type="tertiary",
                             key=f"home_followup_{student['id']}_{item['id']}", on_click=open_next_action,
                             args=(student["id"], target, item["id"]))
                if target == "写课后速记":
                    shown.add(item["id"])
            if shared and session_id in by_session and by_session[session_id]["id"] not in used_jobs:
                job = by_session[session_id]
                left.text(job["title"] or job["brief"])
                with left.container(horizontal=True):
                    job_downloads(db_path, job, f"home_session_{session_id}", names)
                used_jobs.add(job["id"])
            if (shared and session.get("plan_id") in plans and plans[session["plan_id"]]["status"] == "ready"
                    and session["plan_id"] not in used_plans):
                from tutoros.prep_library_ui import plan_downloads
                with left.container(horizontal=True):
                    plan_downloads(db_path, plans[session["plan_id"]], home=True)
                used_plans.add(session["plan_id"])
    return used_jobs, used_plans


def open_plan(db_path, plan_id):
    try:
        plan = get_lesson_plan(db_path, plan_id)
        if plan["archived"]:
            raise ValueError("这份备课包已作废，请在全部备课中查看。")
    except (ValueError, LookupError, sqlite3.Error, OSError) as exc:
        st.session_state["home_error"] = str(exc)
        return
    navigate("智能备课")
    if plan["status"] == "draft":
        open_prep(plan=plan)
    else:
        st.session_state["prep_detail_origin"] = "教师工作台"
        st.session_state["prep_view_id"] = plan_id


def open_lesson_day(day, subject):
    navigate("课堂记录")
    st.session_state["lesson_list_requested"] = True
    st.session_state["lesson_history_requested"] = True
    for key, value in (("lesson_filter_start", date.fromisoformat(day)), ("lesson_filter_end", date.fromisoformat(day)),
                       ("lesson_filter_subject", subject), ("lesson_filter_student", None),
                       ("lesson_show_archived", False)):
        st.session_state[key] = value


def render_workbench(db_path, students, *, subject_id=None):
    today = date.today()
    weekday = "一二三四五六日"[today.weekday()]
    st.caption(f"{today:%Y年%m月%d日} · 星期{weekday}")
    if error := st.session_state.pop("home_error", None):
        st.error(error)
    jobs = completed_free_preps(db_path, include_failed=True, subject_id=subject_id)
    names = {s["id"]:s["name"] for s in students}
    from tutoros.reports_ui import render_quick_feedback

    render_quick_feedback(db_path, students, subject_id=subject_id)
    if not students:
        st.caption("暂无学生")
        st.button("新建备课", key="home_new_prep", type="primary", on_click=start_prep)
        st.button("建立第一份学生档案", key="home_first_student",
                  on_click=navigate, args=("新增学生",))
        render_library(db_path, jobs, [], names, prefix="home_free", home=True)
        return

    actions = st.columns(3)
    actions[0].button("新建备课", key="home_new_prep", type="primary", on_click=start_prep)
    actions[1].button("记录课堂", key="home_new_lesson", on_click=start_lesson)
    actions[2].button("学生档案", key="home_students", on_click=navigate, args=("学生档案",))
    records = workbench_records(db_path, subject_id=subject_id)
    plans = {plan["id"]:plan for plan in records["ready"] + records["drafts"]}
    used_jobs, used_plans = _render_next_actions(db_path, students, today, jobs, plans)
    render_library(db_path, [j for j in jobs if j["id"] not in used_jobs],
                   [p for i,p in plans.items() if i not in used_plans], names, prefix="home_free", home=True)
    if plans or jobs:
        st.button("全部备课", key="home_all_prep", on_click=navigate, args=("智能备课",))

    if records["lessons"]:
        st.subheader("最近课堂")
        for lesson in records["lessons"]:
            names = " / ".join(f"{p['snapshot']['name']} #{sid}" for sid, p in lesson["participants"].items())
            label = f"{lesson['lesson_date']} · {names} · {lesson['subject']}"
            if lesson["duration_minutes"] != 1 or lesson["body"].get("source") != "工作台一句话速记":
                label += f" · {lesson['duration_minutes']} 分钟"
            st.button(label, key=f"home_lesson_{lesson['id']}", on_click=open_lesson_day,
                      args=(lesson["lesson_date"], lesson["subject"]))
