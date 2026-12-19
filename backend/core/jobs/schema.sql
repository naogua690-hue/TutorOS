CREATE TABLE IF NOT EXISTS batch_jobs (
    job_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    max_concurrency INTEGER NOT NULL CHECK(max_concurrency > 0),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','RUNNING','COMPLETED','FAILED','CANCELLED')),
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    total_items INTEGER NOT NULL,
    completed_items INTEGER NOT NULL DEFAULT 0,
    failed_items INTEGER NOT NULL DEFAULT 0,
    cancelled_items INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS job_items (
    job_id TEXT NOT NULL REFERENCES batch_jobs(job_id),
    seq_no INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','RUNNING','COMPLETED','FAILED','CANCELLED')),
    result_json TEXT, retry_count INTEGER NOT NULL DEFAULT 0,
    next_retry_at REAL, crash_recoveries INTEGER NOT NULL DEFAULT 0,
    error_code TEXT, error_message TEXT, raw_response TEXT,
    PRIMARY KEY(job_id, seq_no)
);
CREATE INDEX IF NOT EXISTS idx_job_items_ready ON job_items(status, job_id, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_batch_jobs_active ON batch_jobs(status);
CREATE TABLE IF NOT EXISTS token_usage_logs (
    job_id TEXT NOT NULL, seq_no INTEGER NOT NULL,
    prompt_tokens INTEGER NOT NULL, completion_tokens INTEGER NOT NULL, total_tokens INTEGER NOT NULL,
    model TEXT,
    PRIMARY KEY(job_id,seq_no), FOREIGN KEY(job_id,seq_no) REFERENCES job_items(job_id,seq_no)
);
