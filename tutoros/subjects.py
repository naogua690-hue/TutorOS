"""Stable subject identities shared by profiles, lessons, packs and background jobs."""
from hashlib import sha256
import json
from pathlib import Path

from tutoros.database import connection


ENGLISH = "english"
ENGLISH_PACK = ("wenzhou-junior-english", "1.8")
MATH = "math"
BUNDLED_SKILLS = Path(__file__).resolve().parents[1] / "docs/skills/english-teaching/references"


def subject_key(label):
    label = label.strip()
    if label in {"英语", "English", ENGLISH}:
        return ENGLISH
    if label in {"数学", MATH}:
        return MATH
    return "subject-" + sha256(label.casefold().encode()).hexdigest()[:20]


def scoped_subject_key(label, *, stage="", region="", edition=""):
    parts = [part.strip().casefold() for part in (label, stage, region, edition) if str(part or "").strip()]
    if not parts:
        raise ValueError("学科名称不能为空。")
    return "subject-" + sha256("|".join(parts).encode()).hexdigest()[:20]


def _insert_subject(conn, label, subject_id):
    existing = conn.execute("SELECT id,name FROM subjects WHERE id=? OR name=?", (subject_id, label)).fetchall()
    if any((row["id"], row["name"]) != (subject_id, label) for row in existing):
        raise ValueError("该学科名称或编号已经使用。")
    conn.execute("INSERT OR IGNORE INTO subjects(id,name) VALUES (?,?)", (subject_id, label))


def ensure_subject(conn, label, *, subject_id=None, enable_english=True):
    label = label.strip()
    if not label or len(label) > 40 or "、" in label or not label.isprintable():
        raise ValueError("学科名称须为 1～40 个可显示字符，且不能包含顿号。")
    subject_id = subject_id or subject_key(label)
    if subject_id == ENGLISH:
        label = "英语"
    elif subject_id == MATH:
        label = "数学"
    _insert_subject(conn, label, subject_id)
    if subject_id == ENGLISH and enable_english:
        install_english(conn)
    return subject_id


def install_english(conn):
    _insert_subject(conn, "英语", ENGLISH)
    pack, version = ENGLISH_PACK
    if not conn.execute("SELECT 1 FROM subject_packs WHERE id=? AND version=?", (pack, version)).fetchone():
        paths = sorted(BUNDLED_SKILLS.glob("**/manifest.json"))
        digest = sha256(b"".join(path.read_bytes().replace(b"\r\n", b"\n") for path in paths)).hexdigest()
        manifest = json.dumps({"id": pack, "version": version, "subject_id": ENGLISH, "adapter": ENGLISH})
        conn.execute("""INSERT INTO subject_packs (id,version,subject_id,manifest_sha256,manifest)
                        VALUES (?,?,?,?,?)""", (pack, version, ENGLISH, digest, manifest))
    conn.execute("""UPDATE subjects SET pack_id=?,pack_version=?
                    WHERE id=? AND pack_id IS NULL""", (pack, version, ENGLISH))
    return ENGLISH


def add_subject(db_path, label, *, base_card_id=None):
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT 1 FROM subjects WHERE id=?", (subject_key(label),)).fetchone()
        ident = ensure_subject(conn, label)
        if base_card_id is not None and not existing:
            from tutoros.subject_rules import defaults, write_rules
            write_rules(conn, ident, defaults(base_card_id))
        enroll_matching_profiles(conn, ident, label.strip())
        return ident


def list_subjects(db_path):
    with connection(db_path) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM subjects ORDER BY id<>?,rowid", (ENGLISH,))]


def require_subject(conn, subject_id):
    row = conn.execute("SELECT * FROM subjects WHERE id=?", (subject_id,)).fetchone()
    if row is None:
        raise ValueError("请先选择或导入该学科。")
    return row


def require_membership(conn, student_ids, subject_id):
    # Older callers without explicit context retain the original English workflow.
    require_subject(conn, subject_id)
    for student_id in student_ids:
        if not conn.execute("""SELECT 1 FROM students WHERE id=? AND
            ((?='english' AND trim(subjects)='') OR EXISTS (
                SELECT 1 FROM student_subjects x WHERE x.student_id=students.id AND x.subject_id=?))""",
                            (student_id, subject_id, subject_id)).fetchone():
            raise ValueError("所选学生尚未开通该学科。")


def enroll_matching_profiles(conn, subject_id, label):
    conn.execute("""INSERT OR IGNORE INTO student_subjects(student_id,subject_id)
                    SELECT id,? FROM students WHERE instr('、'||subjects||'、','、'||?||'、')>0""",
                 (subject_id, label))


def sync_student_subjects(conn, student_id, labels, *, register_missing=False):
    selected = {label.strip() for label in labels if label.strip()}
    if register_missing:
        for label in sorted(selected):
            ensure_subject(conn, label)
    elif "英语" in selected:
        install_english(conn)
    ids = {row["id"] for row in conn.execute("SELECT id,name FROM subjects") if row["name"] in selected}
    conn.execute("DELETE FROM student_subjects WHERE student_id=?", (student_id,))
    conn.executemany("INSERT INTO student_subjects(student_id,subject_id) VALUES (?,?)",
                     [(student_id, subject_id) for subject_id in sorted(ids)])


def students_for_subject(db_path, students, subject_id):
    with connection(db_path) as conn:
        ids = {row[0] for row in conn.execute(
            "SELECT student_id FROM student_subjects WHERE subject_id=?", (subject_id,))}
    return [student for student in students if student["id"] in ids
            or subject_id == ENGLISH and not student["subjects"].strip()]
