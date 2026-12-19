"""Install the additive subject schema and migrate v20 identities in one transaction."""
from tutoros.subjects import ENGLISH, ensure_subject, install_english, sync_student_subjects


NAMED_TABLES = ("student_subject_profiles", "lessons", "lesson_plans", "history_reviews", "analysis_reviews")
SUBJECT_TABLES = (*NAMED_TABLES, "materials", "passages", "questions", "sessions", "jobs", "reports", "voice_samples",
                  "stage_reports", "exam_reviews", "attempts", "evidence", "parent_feedback_submissions")


def _column(conn, table, name, declaration):
    if name not in {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


def _relax_constraint(conn, table, old, new):
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
    if old not in sql:
        return
    temporary = f"new_{table}"
    indexes = [row[0] for row in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,))]
    sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
    columns = ",".join(row["name"] for row in conn.execute(f"PRAGMA table_info({table})"))
    start = sql.index("(")
    conn.execute(f"CREATE TABLE {temporary} " + sql[start:].replace(old, new, 1))
    conn.execute(f"INSERT INTO {temporary} ({columns}) SELECT {columns} FROM {table}")
    conn.execute(f"DROP TABLE {table}")
    conn.execute(f"ALTER TABLE {temporary} RENAME TO {table}")
    if sequence:
        if not conn.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name=?", (sequence[0], table)).rowcount:
            conn.execute("INSERT INTO sqlite_sequence(name,seq) VALUES (?,?)", (table, sequence[0]))
    for index in indexes:
        conn.execute(index)


def migrate_subjects(conn, legacy):
    conn.execute("""CREATE TABLE IF NOT EXISTS subjects (
        id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, pack_id TEXT, pack_version TEXT,
        FOREIGN KEY(pack_id,pack_version) REFERENCES subject_packs(id,version)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS subject_packs (
        id TEXT NOT NULL, version TEXT NOT NULL, subject_id TEXT NOT NULL REFERENCES subjects(id),
        manifest_sha256 TEXT NOT NULL, manifest TEXT NOT NULL, archive BLOB,
        PRIMARY KEY(id,version)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS student_subjects (
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
        subject_id TEXT NOT NULL REFERENCES subjects(id), PRIMARY KEY(student_id,subject_id)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_student_subjects_subject ON student_subjects(subject_id,student_id)")
    # Expand the question enum while preserving IDs and incoming foreign keys.
    _relax_constraint(conn, "questions", "'reading','task','writing')", "'reading','task','writing','solution')")
    # The two compound keys reference the new column, so it must be present in the staging definition.
    for table in SUBJECT_TABLES:
        _column(conn, table, "subject_id", "TEXT REFERENCES subjects(id)")
    for table in ("questions", "passages"):
        _column(conn, table, "payload", "TEXT CHECK(payload IS NULL OR json_valid(payload))")
    _column(conn, "jobs", "pack_ref", "TEXT CHECK(pack_ref IS NULL OR json_valid(pack_ref))")
    _relax_constraint(conn, "stage_reports", "UNIQUE(student_id,period_start,period_end)",
                      "UNIQUE(student_id,period_start,period_end,subject_id)")
    _relax_constraint(conn, "exam_reviews", "UNIQUE(student_id,title,exam_date)",
                      "UNIQUE(student_id,title,exam_date,subject_id)")
    # Legacy material hashes are unique across the single English bank. Keep the actual hash.
    _relax_constraint(conn, "materials", "file_hash TEXT NOT NULL UNIQUE",
                      "file_hash TEXT NOT NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_materials_subject_hash ON materials(coalesce(subject_id,'english'),file_hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_sessions_subject_day ON sessions(subject_id,session_date,id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_questions_subject ON questions(subject_id,archived,id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_reports_subject_student ON reports(subject_id,student_id,id)")
    if not legacy:
        return
    # A pre-v21 database was distributed as the English edition. Even an empty upgraded
    # installation keeps that landing page; newly created databases start without a subject.
    install_english(conn)
    for table in NAMED_TABLES:
        labels = conn.execute(f"SELECT DISTINCT subject FROM {table} WHERE subject_id IS NULL").fetchall()
        for row in labels:
            label = row["subject"]
            if label and label.strip():
                sid = ensure_subject(conn, label)
                conn.execute(f"UPDATE {table} SET subject_id=? WHERE subject=? AND subject_id IS NULL", (sid, label))
    for row in conn.execute("SELECT id,subjects FROM students").fetchall():
        if not conn.execute("SELECT 1 FROM student_subjects WHERE student_id=?", (row["id"],)).fetchone():
            labels = list(filter(str.strip, row["subjects"].split("、")))
            sync_student_subjects(conn, row["id"], labels or ["英语"], register_missing=True)
    conn.execute("""UPDATE sessions SET subject_id=coalesce(
        (SELECT subject_id FROM lessons WHERE id=sessions.lesson_id),
        (SELECT subject_id FROM lesson_plans WHERE id=sessions.plan_id),?)
        WHERE subject_id IS NULL""", (ENGLISH,))
    for table in ("reports", "attempts"):
        conn.execute(f"""UPDATE {table} SET subject_id=coalesce(
            (SELECT subject_id FROM sessions WHERE id={table}.session_id),?) WHERE subject_id IS NULL""", (ENGLISH,))
    for table in ("materials", "passages", "questions", "jobs", "voice_samples", "stage_reports",
                  "exam_reviews", "evidence", "parent_feedback_submissions"):
        conn.execute(f"UPDATE {table} SET subject_id=? WHERE subject_id IS NULL", (ENGLISH,))
