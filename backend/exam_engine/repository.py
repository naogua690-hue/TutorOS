"""Store each unique source once and keep imports scoped to their workbench."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3
from uuid import uuid4
from .ast_schema import ExamDocumentAST, SubjectType


def create_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS exam_documents (
        source_sha256 TEXT PRIMARY KEY, subject TEXT NOT NULL, ast_json TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS exam_document_imports (
        paper_id TEXT PRIMARY KEY, source_sha256 TEXT NOT NULL REFERENCES exam_documents,
        workspace_subject TEXT NOT NULL, subject TEXT NOT NULL,
        UNIQUE(source_sha256, workspace_subject)
    )""")


class ExamRepository:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode=WAL")
            create_tables(conn)

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def save(self, ast, source_sha256, workspace_subject=None, *, resume=False):
        if not re.fullmatch("[0-9a-f]{64}", source_sha256):
            raise ValueError("试卷指纹无效")
        subject = ast.metadata.subject
        scope = workspace_subject or subject
        with closing(self.connect()) as conn, conn:
            conn.execute(
                "INSERT OR IGNORE INTO exam_documents VALUES(?,?,?)",
                (source_sha256, subject, ast.model_dump_json()),
            )
            if any(section.questions for section in ast.sections):
                existing = conn.execute(
                    "SELECT ast_json FROM exam_documents WHERE source_sha256=?",
                    (source_sha256,),
                ).fetchone()
                previous = ExamDocumentAST.model_validate_json(existing[0])
                if resume or not any(section.questions for section in previous.sections):
                    conn.execute(
                        "UPDATE exam_documents SET ast_json=? WHERE source_sha256=?",
                        (ast.model_dump_json(), source_sha256),
                    )
            conn.execute(
                "INSERT OR IGNORE INTO exam_document_imports VALUES(?,?,?,?)",
                (uuid4().hex, source_sha256, scope, subject),
            )
            return conn.execute(
                "SELECT paper_id FROM exam_document_imports WHERE source_sha256=? AND workspace_subject=?",
                (source_sha256, scope),
            ).fetchone()[0]

    def get(self, paper_id, workspace_subject=None):
        with closing(self.connect()) as conn:
            row = conn.execute(
                """SELECT d.ast_json,i.subject,i.workspace_subject FROM exam_document_imports i
                JOIN exam_documents d USING(source_sha256) WHERE i.paper_id=?""",
                (paper_id,),
            ).fetchone()
        if row is None or (
            workspace_subject is not None and row[2] != workspace_subject
        ):
            return None
        ast = ExamDocumentAST.model_validate_json(row[0])
        ast.metadata.subject = SubjectType(row[1])
        return ast
