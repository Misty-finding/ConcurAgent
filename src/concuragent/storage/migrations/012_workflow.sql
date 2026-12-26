CREATE TABLE workflow_schema_meta (
    run_id TEXT NOT NULL PRIMARY KEY REFERENCES runs(id),
    schema_version INTEGER NOT NULL CHECK(typeof(schema_version) = 'integer' AND schema_version >= 1)
);

CREATE TABLE run_tasks (
    run_id TEXT NOT NULL REFERENCES runs(id),
    task_id TEXT NOT NULL CHECK(task_id <> ''),
    kind TEXT NOT NULL,
    unit_path TEXT NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','running','done','failed','cancelled')),
    checkpoint_ref TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(run_id, task_id)
);

CREATE TABLE task_attempts (
    attempt_id TEXT NOT NULL PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL CHECK(typeof(attempt_no) = 'integer' AND attempt_no > 0),
    status TEXT NOT NULL DEFAULT 'running'
        CHECK(status IN ('running','done','failed','cancelled','unknown')),
    artifact_ref TEXT,
    error_code TEXT,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    FOREIGN KEY(run_id, task_id) REFERENCES run_tasks(run_id, task_id),
    UNIQUE(run_id, task_id, attempt_no),
    CHECK((status = 'running') = (finished_at IS NULL))
);

CREATE TABLE operation_receipts (
    op_id TEXT NOT NULL PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL
        CHECK(kind IN ('app_launch','fixture_reset','worker_trial','cleanup','build','environment_bootstrap')),
    input_hash TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK(state IN ('pending','running','done','failed','unknown','cleanup_pending')),
    result_ref TEXT,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    UNIQUE(run_id, task_id, kind, input_hash)
);

CREATE TABLE workflow_events (
    run_id TEXT NOT NULL REFERENCES runs(id),
    seq INTEGER NOT NULL CHECK(typeof(seq) = 'integer' AND seq > 0),
    ts TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    stage TEXT NOT NULL,
    task_id TEXT NOT NULL,
    type TEXT NOT NULL,
    status TEXT NOT NULL,
    refs TEXT NOT NULL DEFAULT '{}' CHECK(typeof(refs) = 'text' AND json_valid(refs)),
    elapsed_ms INTEGER NOT NULL DEFAULT 0 CHECK(typeof(elapsed_ms) = 'integer' AND elapsed_ms >= 0),
    PRIMARY KEY(run_id, seq)
);

CREATE INDEX operation_receipts_by_run_state ON operation_receipts(run_id, state);
