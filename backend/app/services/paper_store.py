import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from tutoros.database import backup_database

MIGRATION = Path(__file__).resolve().parents[2] / "db/migrations/p1_3_paper_engine.sql"


@contextmanager
def connection(database):
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn


def migrate(database):
    with connection(database) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='effective_question_conflicts'").fetchone():
            backup_database(database, prefix="before-p1-3")
        conn.executescript(MIGRATION.read_text(encoding="utf-8"))


def ignore_auto_conflict(database, left, right):
    a, b = sorted((left, right))
    with connection(database) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        same_subject = conn.execute(
            """SELECT count(*)=2 AND count(DISTINCT coalesce(subject_id,'english'))=1
               FROM questions WHERE id IN (?,?)""", (a, b)
        ).fetchone()[0]
        if not same_subject:
            raise ValueError("请选择同学科的两道不同题目。")
        conn.execute("INSERT OR IGNORE INTO question_conflict_pairs VALUES (?,?,'ignored')", (a, b))
        conn.execute("DELETE FROM question_conflict_pairs WHERE unit_a_id=? AND unit_b_id=? AND source='semhash'", (a, b))
        return bool(conn.execute(
            "SELECT 1 FROM effective_question_conflicts WHERE unit_a_id=? AND unit_b_id=?", (a, b)
        ).fetchone())
