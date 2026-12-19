"""SQLite 连接、增量初始化与一致性备份；不依赖界面。"""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
from uuid import uuid4
from typing import Iterator

SCHEMA_VERSION = 27


def create_stage_report_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS stage_reports (
        id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
        period_start TEXT NOT NULL, period_end TEXT NOT NULL, facts TEXT NOT NULL,
        draft TEXT NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0 CHECK(confirmed IN (0,1)),
        revision INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        owner_id INTEGER NOT NULL DEFAULT 1, UNIQUE(student_id,period_start,period_end)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS stage_report_history (
        report_id INTEGER NOT NULL REFERENCES stage_reports(id) ON DELETE RESTRICT,
        revision INTEGER NOT NULL, snapshot TEXT NOT NULL, created_at TEXT NOT NULL,
        owner_id INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(report_id, revision)
    )""")


def create_exam_review_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS exam_reviews (
        id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
        title TEXT NOT NULL, exam_date TEXT NOT NULL, facts TEXT NOT NULL, feedback TEXT NOT NULL,
        confirmed INTEGER NOT NULL DEFAULT 0 CHECK(confirmed IN (0,1)), revision INTEGER NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1,
        UNIQUE(student_id,title,exam_date)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS exam_review_history (
        review_id INTEGER NOT NULL REFERENCES exam_reviews(id) ON DELETE RESTRICT, revision INTEGER NOT NULL,
        snapshot TEXT NOT NULL, created_at TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY(review_id,revision)
    )""")


def create_report_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
        kind TEXT NOT NULL CHECK(kind IN ('lesson','weekly')), period_start TEXT NOT NULL, period_end TEXT NOT NULL,
        session_id INTEGER REFERENCES sessions(id) ON DELETE RESTRICT, scope_key TEXT NOT NULL UNIQUE,
        facts TEXT NOT NULL, draft TEXT NOT NULL, final TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL CHECK(status IN ('draft','confirmed')), revision INTEGER NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS voice_samples (
        id INTEGER PRIMARY KEY, text TEXT NOT NULL, contains_real_names INTEGER NOT NULL DEFAULT 0
            CHECK(contains_real_names IN (0,1)), created_at TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    if "kind" not in {row[1] for row in conn.execute("PRAGMA table_info(voice_samples)")}:
        conn.execute("""ALTER TABLE voice_samples ADD COLUMN kind TEXT NOT NULL DEFAULT 'lesson'
                     CHECK(kind IN ('lesson','stage'))""")


def create_session_prep_table(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS session_preps (
        session_id INTEGER PRIMARY KEY REFERENCES sessions(id) ON DELETE RESTRICT,
        blocks TEXT NOT NULL, revision INTEGER NOT NULL, updated_at TEXT NOT NULL,
        owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS paper_question_students (
        paper_id INTEGER NOT NULL, no INTEGER NOT NULL,
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
        owner_id INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(paper_id,no),
        FOREIGN KEY(paper_id,no) REFERENCES paper_questions(paper_id,no) ON DELETE RESTRICT
    )""")

ROUTE_COLUMNS = {
    "routes": "id name module_ids",
    "student_routes": "student_id route_id module_ids revision updated_at",
    "exam_dates": "id student_id title exam_date created_at",
}


def create_route_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS routes (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, module_ids TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS student_routes (
        student_id INTEGER PRIMARY KEY REFERENCES students(id) ON DELETE CASCADE,
        route_id TEXT NOT NULL REFERENCES routes(id) ON DELETE RESTRICT, module_ids TEXT NOT NULL,
        revision INTEGER NOT NULL, updated_at TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS exam_dates (
        id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
        title TEXT NOT NULL, exam_date TEXT NOT NULL, created_at TEXT NOT NULL,
        owner_id INTEGER NOT NULL DEFAULT 1, UNIQUE(student_id,title,exam_date)
    )""")
    # 空模板顺序表示按当前知识树。老师保存个人路线时固定实际顺序。
    conn.execute("INSERT OR IGNORE INTO routes(id,name,module_ids) VALUES ('foundation','初中英语基础路线','[]')")

METHOD_COLUMNS = {
    "teaching_method_cards": "id external_id title role body raw_json source_path source_package_hash status revision created_at updated_at",
    "teaching_method_history": "method_id revision body status reason actor created_at",
    "method_usages": "id job_id task question_id question_revision methods input_hash result created_at",
    "question_review_decisions": "usage_id question_id question_revision action replacement_id replacement_revision reason created_at",
}


def create_method_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS teaching_method_cards (
        id TEXT PRIMARY KEY, external_id TEXT NOT NULL UNIQUE, title TEXT NOT NULL, role TEXT NOT NULL,
        body TEXT NOT NULL, raw_json TEXT NOT NULL, source_path TEXT NOT NULL, source_package_hash TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('draft','approved','disputed','withdrawn')), revision INTEGER NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS teaching_method_history (
        method_id TEXT NOT NULL REFERENCES teaching_method_cards(id), revision INTEGER NOT NULL,
        body TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
        owner_id INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(method_id,revision)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS method_usages (
        id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(id), task TEXT NOT NULL,
        question_id INTEGER NOT NULL REFERENCES questions(id), question_revision INTEGER NOT NULL,
        methods TEXT NOT NULL, input_hash TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL,
        owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_method_usages_question ON method_usages(question_id,id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS question_review_decisions (
        usage_id INTEGER PRIMARY KEY REFERENCES method_usages(id), question_id INTEGER NOT NULL REFERENCES questions(id),
        question_revision INTEGER NOT NULL, action TEXT NOT NULL CHECK(action IN ('keep','edit','archive','replace')),
        replacement_id INTEGER REFERENCES questions(id), replacement_revision INTEGER,
        reason TEXT NOT NULL, created_at TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1
    )""")

SESSION_COLUMNS = {
    "sessions": "id session_date duration_minutes status plan_id lesson_id note archived revision created_at updated_at",
    "session_students": "session_id student_id",
    "session_modules": "session_id module_id role phase",
    "student_modules": "student_id module_id status set_by updated_at",
    "evidence": "id student_id module_id point_id kind ref_table ref_id result happened_on created_at",
    "papers": "id session_id module_id title created_at",
    "paper_questions": "paper_id no question_id",
    "attempts": "id student_id question_id paper_id no correct error_tag session_id happened_on created_at",
}


def create_capture_table(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS captures (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK(kind IN ('lesson_note','student_intro')),
        raw_text TEXT NOT NULL, context TEXT NOT NULL DEFAULT '{}', parsed TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','confirmed','discarded')),
        created_at TEXT NOT NULL, confirmed_at TEXT, owner_id INTEGER NOT NULL DEFAULT 1
    )""")


def create_session_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_date TEXT NOT NULL, duration_minutes INTEGER NOT NULL CHECK(duration_minutes BETWEEN 1 AND 720),
        status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned','prepared','taught','recorded','reported')),
        plan_id INTEGER REFERENCES lesson_plans(id) ON DELETE RESTRICT,
        lesson_id INTEGER REFERENCES lessons(id) ON DELETE RESTRICT,
        note TEXT NOT NULL DEFAULT '', archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
        revision INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS session_students (
        session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE RESTRICT,
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
        owner_id INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(session_id,student_id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS session_modules (
        session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE RESTRICT, module_id TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('teach','review','test')),
        phase TEXT NOT NULL CHECK(phase IN ('planned','actual')),
        owner_id INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(session_id,module_id,role,phase)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS student_modules (
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT, module_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('new','learned','mastered','weak','skipped')),
        set_by TEXT NOT NULL CHECK(set_by IN ('teacher','suggestion')), updated_at TEXT NOT NULL,
        owner_id INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(student_id,module_id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS evidence (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT, module_id TEXT NOT NULL, point_id TEXT,
        kind TEXT NOT NULL CHECK(kind IN ('lesson','attempt','exam','teacher')),
        ref_table TEXT NOT NULL DEFAULT '', ref_id INTEGER, result TEXT NOT NULL,
        happened_on TEXT NOT NULL, created_at TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS papers (
        id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER REFERENCES sessions(id) ON DELETE RESTRICT,
        module_id TEXT, title TEXT NOT NULL, created_at TEXT NOT NULL, owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS paper_questions (
        paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE RESTRICT, no INTEGER NOT NULL CHECK(no>0),
        question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
        snapshot TEXT, owner_id INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(paper_id,no)
    )""")
    if "snapshot" not in {row[1] for row in conn.execute("PRAGMA table_info(paper_questions)")}:
        conn.execute("ALTER TABLE paper_questions ADD COLUMN snapshot TEXT")
    conn.execute("""CREATE TABLE IF NOT EXISTS attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
        question_id INTEGER REFERENCES questions(id) ON DELETE RESTRICT,
        paper_id INTEGER REFERENCES papers(id) ON DELETE RESTRICT, no INTEGER,
        correct INTEGER NOT NULL CHECK(correct IN (0,1)), error_tag TEXT NOT NULL DEFAULT '',
        session_id INTEGER REFERENCES sessions(id) ON DELETE RESTRICT, happened_on TEXT NOT NULL, created_at TEXT NOT NULL,
        owner_id INTEGER NOT NULL DEFAULT 1, FOREIGN KEY(paper_id,no) REFERENCES paper_questions(paper_id,no) ON DELETE RESTRICT
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_session_students_student ON session_students(student_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_sessions_lesson_archived ON sessions(lesson_id,archived)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_evidence_student_module ON evidence(student_id,module_id,happened_on)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_attempts_student_day ON attempts(student_id,happened_on)")


def create_job_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL, params TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','done','failed','cancelled')),
        progress TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
        dedupe_key TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, heartbeat_at TEXT,
        owner_id INTEGER NOT NULL DEFAULT 1
    )""")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_active ON jobs(dedupe_key)
        WHERE dedupe_key <> '' AND status IN ('queued','running')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS worker_state (
        id INTEGER PRIMARY KEY CHECK(id = 1), pid INTEGER, heartbeat_at TEXT,
        owner_id INTEGER NOT NULL DEFAULT 1
    )""")


def create_prep_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS lesson_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL, target_date TEXT NOT NULL,
        duration_minutes INTEGER NOT NULL DEFAULT 120 CHECK(duration_minutes BETWEEN 30 AND 360),
        teaching_mode TEXT NOT NULL DEFAULT 'standard',
        syllabus_unit TEXT NOT NULL DEFAULT '',
        source_lesson_id INTEGER REFERENCES lessons(id) ON DELETE SET NULL,
        prompt_text TEXT NOT NULL DEFAULT '', plan_body TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','ready','completed')),
        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
        revision INTEGER NOT NULL DEFAULT 1, request_token TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS lesson_plan_students (
        plan_id INTEGER NOT NULL REFERENCES lesson_plans(id) ON DELETE CASCADE,
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
        alias_code TEXT NOT NULL, custom_focus TEXT NOT NULL DEFAULT '', snapshot TEXT NOT NULL,
        PRIMARY KEY(plan_id, student_id), UNIQUE(plan_id, alias_code)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_lesson_plans_date ON lesson_plans(target_date, subject)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_lesson_plan_students_student ON lesson_plan_students(student_id)")


def create_question_tables(conn: sqlite3.Connection) -> None:
    # 资料原件在 library/ 目录；数据库只存路径、识别结果和题目。题目作废而不删除。
    conn.execute("""CREATE TABLE IF NOT EXISTS materials (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('real_exam','workbook','handout','ai_batch','other')),
        region TEXT NOT NULL DEFAULT '', year TEXT NOT NULL DEFAULT '', grade TEXT NOT NULL DEFAULT '',
        source_note TEXT NOT NULL DEFAULT '', file_name TEXT NOT NULL DEFAULT '',
        file_hash TEXT NOT NULL UNIQUE, page_count INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','incomplete','confirmed')),
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS material_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        material_id INTEGER NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
        page INTEGER NOT NULL DEFAULT 0, title TEXT NOT NULL DEFAULT '',
        points TEXT NOT NULL DEFAULT '[]', body TEXT NOT NULL, created_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS passages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        material_id INTEGER REFERENCES materials(id) ON DELETE RESTRICT,
        kind TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        material_id INTEGER REFERENCES materials(id) ON DELETE RESTRICT,
        passage_id INTEGER REFERENCES passages(id) ON DELETE RESTRICT,
        no INTEGER,
        qtype TEXT NOT NULL CHECK(qtype IN ('choice','fill','cloze','reading','task','writing')),
        stem TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]', answers TEXT NOT NULL DEFAULT '[]',
        explanation TEXT NOT NULL DEFAULT '',
        difficulty INTEGER NOT NULL DEFAULT 2 CHECK(difficulty BETWEEN 1 AND 3),
        source_kind TEXT NOT NULL CHECK(source_kind IN ('real','workbook','ai_original','teacher')),
        trust TEXT NOT NULL CHECK(trust IN ('printed','teacher','ai_verified','unverified','flagged')),
        verify_info TEXT NOT NULL DEFAULT '', error_tags TEXT NOT NULL DEFAULT '{}',
        fingerprint TEXT NOT NULL UNIQUE,
        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
        revision INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS question_points (
        question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
        point_id TEXT NOT NULL,
        PRIMARY KEY (question_id, point_id)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_question_points_point ON question_points(point_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_questions_material ON questions(material_id, no)")


def create_knowledge_tables(conn: sqlite3.Connection) -> None:
    # 知识点树本身在资源文件里；数据库只存老师的讲解卡及每次保存的历史版本。
    conn.execute("""CREATE TABLE IF NOT EXISTS kp_cards (
        module_id TEXT PRIMARY KEY,
        body TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','confirmed')),
        source TEXT NOT NULL DEFAULT 'teacher' CHECK(source IN ('ai_draft','teacher','ai_edited')),
        review TEXT NOT NULL DEFAULT '',
        revision INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS kp_card_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        module_id TEXT NOT NULL, revision INTEGER NOT NULL,
        body TEXT NOT NULL, status TEXT NOT NULL, source TEXT NOT NULL,
        saved_at TEXT NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_kp_card_history_module ON kp_card_history(module_id, revision)")


def create_teaching_tables(conn: sqlite3.Connection) -> None:
    # 分开存储课堂事实、阶段回顾和分析，避免把推测写回基础档案。
    for table in ("history_reviews", "analysis_reviews"):
        conn.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
            subject TEXT NOT NULL, record_date TEXT NOT NULL,
            body TEXT NOT NULL, snapshot TEXT NOT NULL,
            archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
            revision INTEGER NOT NULL DEFAULT 1,
            request_token TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""")
        conn.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_student ON {table}(student_id, record_date)")
    conn.execute("""CREATE TABLE IF NOT EXISTS lessons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lesson_date TEXT NOT NULL, subject TEXT NOT NULL,
        duration_minutes INTEGER NOT NULL CHECK(duration_minutes BETWEEN 1 AND 720),
        body TEXT NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
        revision INTEGER NOT NULL DEFAULT 1,
        request_token TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS lesson_students (
        lesson_id INTEGER NOT NULL REFERENCES lessons(id) ON DELETE RESTRICT,
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
        body TEXT NOT NULL, snapshot TEXT NOT NULL,
        PRIMARY KEY (lesson_id, student_id)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_lesson_students_student ON lesson_students(student_id)")

@contextmanager
def connection(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
            if conn.in_transaction and conn.total_changes:
                from tutoros.job_progress import preview_control,PreviewCancelled
                control=preview_control.get()
                if control is not None:
                    with control.commit_lock:
                        if control.is_set():
                            raise PreviewCancelled("已取消本次处理。")
                        conn.commit()
    finally:
        conn.close()


def initialize_database(db_path: Path | str) -> None:
    from tutoros.runtime_database import isolated_database
    _initialize_database(isolated_database(db_path))


def _initialize_database(path: Path) -> None:
    from tutoros.subject_migration import migrate_subjects
    from tutoros.subject_library import create_tables as create_subject_library_tables

    path.parent.mkdir(parents=True, exist_ok=True)
    with connection(path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError("数据库版本比当前程序更新，请使用匹配的 TutorOS 版本。")
        if version == SCHEMA_VERSION:
            return
        # v21 replaces three constrained tables without firing cascades on referencing rows.
        # Check all foreign keys in the same transaction before committing.
        conn.execute("PRAGMA foreign_keys = OFF")
        # 网页和后台可能同时首次打开旧库。先取写锁，再确认是否仍需备份及升级。
        conn.execute("BEGIN IMMEDIATE")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version > SCHEMA_VERSION:
            raise RuntimeError("数据库版本比当前程序更新，请使用匹配的 TutorOS 版本。")
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='students'").fetchone()
        if exists and version < SCHEMA_VERSION:
            # SQLite 在线备份保证快照一致；唯一文件名避免覆盖以前的备份。
            import os
            if os.environ.get("TUTOROS_WEB_CORE") == "1":
                from tutoros.portable_update import backup_scope, prune_snapshots
                snapshot = backup_database(path, prefix=f"web-migration-{backup_scope(path)}-v{SCHEMA_VERSION}")
                prune_snapshots(path, keep=snapshot)
            else:
                backup_database(path, prefix=f"before-v{SCHEMA_VERSION}")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS students (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 80),
                grade TEXT NOT NULL CHECK(length(trim(grade)) BETWEEN 1 AND 40),
                subjects TEXT NOT NULL DEFAULT '',
                textbook TEXT NOT NULL DEFAULT '',
                current_scores TEXT NOT NULL DEFAULT '',
                personality TEXT NOT NULL DEFAULT '',
                learning_foundation TEXT NOT NULL DEFAULT '',
                execution_ability TEXT NOT NULL DEFAULT '',
                teaching_preferences TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(students)")}
        if "school_stage" not in columns:
            conn.execute("ALTER TABLE students ADD COLUMN school_stage TEXT NOT NULL DEFAULT ''")
        if "quick_summary" not in columns:
            conn.execute("ALTER TABLE students ADD COLUMN quick_summary TEXT")
        if "revision" not in columns:
            conn.execute("ALTER TABLE students ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS student_subject_profiles (
                student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                school_stage TEXT NOT NULL,
                subject TEXT NOT NULL,
                current_scores TEXT NOT NULL DEFAULT '',
                learning_foundation TEXT NOT NULL DEFAULT '{}',
                notes TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (student_id, school_stage, subject)
            )
        """)
        create_teaching_tables(conn)
        create_prep_tables(conn)
        create_knowledge_tables(conn)
        create_question_tables(conn)
        create_job_tables(conn)
        for table in ("jobs", "lesson_plans"):
            if "hidden_from_trash" not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"""ALTER TABLE {table} ADD COLUMN
                    hidden_from_trash INTEGER NOT NULL DEFAULT 0 CHECK(hidden_from_trash IN (0,1))""")
        create_session_tables(conn)
        create_capture_table(conn)
        create_method_tables(conn)
        create_route_tables(conn)
        create_session_prep_table(conn)
        create_report_tables(conn)
        conn.execute("CREATE INDEX IF NOT EXISTS ix_reports_session_student ON reports(session_id,student_id,kind)")
        conn.execute("""CREATE TABLE IF NOT EXISTS parent_feedback_submissions (
            request_token TEXT PRIMARY KEY,
            student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
            state TEXT NOT NULL CHECK(state IN ('pending','failed')),
            note TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")
        create_exam_review_tables(conn)
        create_stage_report_tables(conn)
        if version < 21:
            migrate_subjects(conn, bool(exists))
        from backend.exam_engine.repository import create_tables as create_exam_tables
        create_exam_tables(conn)
        create_subject_library_tables(conn)
        from tutoros.subject_rules import CHECK_SQL
        conn.execute(CHECK_SQL)
        if not any(row[1] == "retired" for row in conn.execute("PRAGMA table_info(subject_packs)")):
            conn.execute("ALTER TABLE subject_packs ADD COLUMN retired INTEGER NOT NULL DEFAULT 0 CHECK(retired IN (0,1))")
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("学科迁移后的关联检查失败，已保留原数据库及备份。")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def backup_directory(db_path: Path) -> Path:
    directory = db_path.parent / "backups"
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("备份目录必须位于当前工作区，不能使用重定向目录。")
    return directory


def backup_database(db_path: Path | str, *, prefix: str = "manual") -> Path:
    path = Path(db_path)
    if not path.is_file():
        raise ValueError("数据库文件不存在，无法备份。")
    directory = backup_directory(path)
    directory.mkdir(exist_ok=True)
    target = directory / f"{prefix}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid4().hex}.sqlite3"
    staging = target.with_suffix(".tmp")
    try:
        with connection(path) as source, closing(sqlite3.connect(staging)) as destination:
            source.backup(destination)
        staging.replace(target)
    finally:
        staging.unlink(missing_ok=True)
    return target


def verify_backup(backup_path: Path | str, scratch_dir: Path | str) -> dict:
    """只向唯一临时文件恢复快照并检查，不覆盖正式数据库。"""
    path = Path(backup_path).resolve()
    if not path.is_file():
        raise ValueError("所选备份不存在。")
    Path(scratch_dir).mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        version = source.execute("PRAGMA user_version").fetchone()[0]
        if not 1 <= version <= SCHEMA_VERSION:
            raise ValueError("此文件不是支持的 TutorOS 数据库备份。")
        tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"students"} | ({"student_subject_profiles"} if version >= 2 else set())
        if version >= 3:
            required |= {"history_reviews", "analysis_reviews", "lessons", "lesson_students"}
        if version >= 4:
            required |= {"lesson_plans", "lesson_plan_students"}
        if version >= 6:
            required |= {"kp_cards", "kp_card_history"}
        if version >= 7:
            required |= {"materials", "material_notes", "passages", "questions", "question_points"}
        if version >= 8:
            required |= {"jobs", "worker_state"}
        if version >= 9:
            required.update(SESSION_COLUMNS)
        if version >= 10:
            required.add("captures")
        if version >= 11:
            required.update(METHOD_COLUMNS)
        if version >= 12:
            required.update(ROUTE_COLUMNS)
        if version >= 13:
            required.update(("session_preps", "paper_question_students"))
        if version >= 14:
            required.update(("reports", "voice_samples"))
        if version >= 16:
            required.update(("exam_reviews", "exam_review_history"))
        if version >= 17:
            required.update(("stage_reports", "stage_report_history"))
        if version >= 20:
            required.add("parent_feedback_submissions")
        if version >= 21:
            required.update(("subjects", "subject_packs", "student_subjects"))
        if version >= 22:
            required.update(("subject_assets", "subject_asset_points", "subject_memory_cards"))
        if version >= 23:
            required.add("teacher_catalog_points")
        if version >= 24:
            required.update(("exam_documents","exam_document_imports"))
        if version >= 25:
            required.add("subject_rule_overrides")
        if version >= 27:
            required.add("subject_card_assignments")
        if not required <= tables:
            raise ValueError("备份缺少必要的数据表。")
        expected_columns = {
            "students": {"id", "name", "grade", "subjects", "textbook", "current_scores", "personality",
                         "learning_foundation", "execution_ability", "teaching_preferences", "notes", "created_at", "updated_at"},
            "student_subject_profiles": {"student_id", "school_stage", "subject", "current_scores", "learning_foundation", "notes"},
            "history_reviews": {"id", "student_id", "subject", "record_date", "body", "snapshot", "archived", "revision", "request_token", "created_at", "updated_at"},
            "analysis_reviews": {"id", "student_id", "subject", "record_date", "body", "snapshot", "archived", "revision", "request_token", "created_at", "updated_at"},
            "lessons": {"id", "lesson_date", "subject", "duration_minutes", "body", "archived", "revision", "request_token", "created_at", "updated_at"},
            "lesson_students": {"lesson_id", "student_id", "body", "snapshot"},
            "lesson_plans": {"id", "subject", "target_date", "duration_minutes", "teaching_mode", "syllabus_unit", "source_lesson_id", "prompt_text", "plan_body", "status", "archived", "revision", "request_token", "created_at", "updated_at"},
            "lesson_plan_students": {"plan_id", "student_id", "alias_code", "custom_focus", "snapshot"},
            "kp_cards": {"module_id", "body", "status", "source", "review", "revision", "created_at", "updated_at"},
            "kp_card_history": {"id", "module_id", "revision", "body", "status", "source", "saved_at"},
            "materials": {"id", "title", "kind", "file_hash", "status", "created_at", "updated_at"},
            "material_notes": {"id", "material_id", "page", "points", "body"},
            "passages": {"id", "material_id", "kind", "body"},
            "questions": {"id", "material_id", "passage_id", "no", "qtype", "stem", "options", "answers", "trust",
                          "source_kind", "fingerprint", "archived", "revision"},
            "question_points": {"question_id", "point_id"},
            "jobs": {"id", "kind", "params", "status", "progress", "result", "error", "dedupe_key", "created_at",
                     "started_at", "finished_at", "heartbeat_at", "owner_id"},
            "worker_state": {"id", "pid", "heartbeat_at", "owner_id"},
            "captures": {"id", "kind", "raw_text", "context", "parsed", "status", "created_at", "confirmed_at", "owner_id"},
        }
        expected_columns.update({table: set(fields.split()) | {"owner_id"} for table, fields in SESSION_COLUMNS.items()})
        expected_columns["subject_card_assignments"] = {"subject_id","point_id","fingerprint","memory_card_id"}
        if version >= 15:
            expected_columns["paper_questions"].add("snapshot")
        if version >= 18:
            for table in ("jobs", "lesson_plans"):
                expected_columns[table].add("hidden_from_trash")
        expected_columns.update({table: set(fields.split()) | {"owner_id"} for table, fields in METHOD_COLUMNS.items()})
        expected_columns.update({table: set(fields.split()) | {"owner_id"} for table, fields in ROUTE_COLUMNS.items()})
        expected_columns["session_preps"] = {"session_id", "blocks", "revision", "updated_at", "owner_id"}
        expected_columns["paper_question_students"] = {"paper_id", "no", "student_id", "owner_id"}
        expected_columns["reports"] = set("id student_id kind period_start period_end session_id scope_key facts draft final "
                                          "status revision created_at updated_at owner_id".split())
        expected_columns["voice_samples"] = {"id", "text", "contains_real_names", "created_at", "owner_id"}
        if version >= 19:
            expected_columns["voice_samples"].add("kind")
        expected_columns["exam_reviews"] = set("id student_id title exam_date facts feedback confirmed revision created_at updated_at owner_id".split())
        expected_columns["exam_review_history"] = set("review_id revision snapshot created_at owner_id".split())
        expected_columns["stage_reports"] = set("id student_id period_start period_end facts draft confirmed revision created_at updated_at owner_id".split())
        expected_columns["stage_report_history"] = set("report_id revision snapshot created_at owner_id".split())
        if version >= 2:
            expected_columns["students"].add("school_stage")
        if version >= 5:
            expected_columns["students"].add("quick_summary")
        if version >= 20:
            expected_columns["students"].add("revision")
            expected_columns["parent_feedback_submissions"] = {
                "request_token", "student_id", "state", "note", "created_at",
            }
        if version >= 21:
            from tutoros.subject_migration import SUBJECT_TABLES

            for table in SUBJECT_TABLES:
                expected_columns[table].add("subject_id")
            for table in ("questions", "passages"):
                expected_columns[table].add("payload")
            expected_columns["jobs"].add("pack_ref")
            expected_columns["subjects"] = {"id", "name", "pack_id", "pack_version"}
            expected_columns["subject_packs"] = {"id", "version", "subject_id", "manifest_sha256", "manifest", "archive"}
            expected_columns["student_subjects"] = {"student_id", "subject_id"}
        if version >= 22:
            expected_columns["subject_assets"] = set("subject_id asset_id sha256 title origin image created_at".split())
            expected_columns["subject_asset_points"] = set("subject_id asset_id point_id".split())
            expected_columns["subject_memory_cards"] = set("id subject_id point_id front meaning example pitfall created_at".split())
        if version >= 25:
            expected_columns["subject_rule_overrides"] = {"subject_id","base_card_id","custom_notes","block_overrides","check_switches","updated_at"}
        if version >= 26:
            expected_columns["subject_packs"].add("retired")
        if version >= 23:
            expected_columns["teacher_catalog_points"] = {"id", "subject_id", "topic", "name"}
        if version >= 24:
            expected_columns["exam_documents"] = {"source_sha256","subject","ast_json"}
            expected_columns["exam_document_imports"] = {"paper_id","source_sha256","workspace_subject","subject"}
        for table in required:
            columns = {row[1] for row in source.execute(f"PRAGMA table_info({table})")}
            if not expected_columns[table] <= columns:
                raise ValueError("备份数据表缺少必要字段，不能作为完整档案恢复。")
        with tempfile.TemporaryDirectory(prefix="restore-check-", dir=scratch_dir) as folder:
            restored_path = Path(folder) / "restored.sqlite3"
            with closing(sqlite3.connect(restored_path)) as restored:
                source.backup(restored)
                if restored.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or restored.execute("PRAGMA foreign_key_check").fetchall():
                    raise ValueError("备份完整性检查未通过。")
                counts = {table: restored.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                          for table in sorted(required)}
            # 旧备份也在临时副本中验证新版初始化，保证可读性和升级后数量不变。
            _initialize_database(restored_path)
            with connection(restored_path) as upgraded:
                if any(upgraded.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != count for table, count in counts.items()):
                    raise ValueError("临时恢复升级后的记录数量不一致。")
    return {"version": version, "counts": counts}

