PRAGMA journal_mode=WAL;
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS question_metadata (
    question_id INTEGER PRIMARY KEY REFERENCES questions(id) ON DELETE CASCADE,
    unit_group_id TEXT,
    question_type TEXT,
    difficulty REAL CHECK(difficulty BETWEEN 0 AND 1),
    duration_min REAL CHECK(duration_min >= 0 AND duration_min <= 10000)
);
CREATE INDEX IF NOT EXISTS ix_metadata_group ON question_metadata(unit_group_id,question_id);
CREATE INDEX IF NOT EXISTS ix_metadata_type ON question_metadata(question_type,unit_group_id,question_id);
CREATE TABLE IF NOT EXISTS question_kp_weights (
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    kp_id TEXT NOT NULL,
    weight REAL NOT NULL CHECK(weight BETWEEN 0 AND 1),
    PRIMARY KEY(question_id,kp_id)
);
CREATE INDEX IF NOT EXISTS ix_weights_kp ON question_kp_weights(kp_id,question_id,weight);
CREATE TABLE IF NOT EXISTS question_conflict_pairs (
    unit_a_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    unit_b_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT 'manual',
    CHECK(unit_a_id < unit_b_id),
    PRIMARY KEY(unit_a_id,unit_b_id,source)
);
CREATE INDEX IF NOT EXISTS ix_conflicts_reverse ON question_conflict_pairs(unit_b_id,unit_a_id);
-- A manual edge is unconditional. An ignored marker suppresses only SemHash.
CREATE VIEW IF NOT EXISTS effective_question_conflicts AS
SELECT p.unit_a_id,p.unit_b_id FROM question_conflict_pairs p
WHERE p.source NOT IN ('ignored','semhash') OR
    (p.source='semhash' AND NOT EXISTS (
        SELECT 1 FROM question_conflict_pairs i WHERE i.unit_a_id=p.unit_a_id
        AND i.unit_b_id=p.unit_b_id AND i.source='ignored'));
DELETE FROM question_conflict_pairs AS p WHERE source='semhash' AND EXISTS (
    SELECT 1 FROM question_conflict_pairs i WHERE i.unit_a_id=p.unit_a_id
    AND i.unit_b_id=p.unit_b_id AND i.source='ignored');
CREATE TABLE IF NOT EXISTS student_question_history (
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    used_on TEXT NOT NULL,
    PRIMARY KEY(student_id,used_on,question_id)
);
CREATE INDEX IF NOT EXISTS ix_history_question ON student_question_history(question_id,student_id,used_on);
COMMIT;
