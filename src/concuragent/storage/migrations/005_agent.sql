CREATE TABLE model_calls (
    run_id TEXT NOT NULL REFERENCES pools(run_id),
    turn INTEGER NOT NULL,
    request_id TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    reserved INTEGER NOT NULL CHECK(reserved > 0),
    state TEXT NOT NULL CHECK(state IN ('reserved','sent','unknown','settled','released')),
    actual INTEGER CHECK(actual>=0),
    reply TEXT,
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(run_id,turn)
);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE agent_runs (
    run_id TEXT PRIMARY KEY REFERENCES runs(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    client_key TEXT NOT NULL UNIQUE,
    goal_hash TEXT NOT NULL,
    cancel INTEGER NOT NULL DEFAULT 0,
    deadline REAL NOT NULL
);
CREATE TABLE approvals (
    run_id TEXT NOT NULL REFERENCES runs(id),
    turn INTEGER NOT NULL,
    action_hash TEXT NOT NULL,
    expires REAL NOT NULL,
    decision TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY(run_id,turn)
);
CREATE TABLE facts (
    project TEXT NOT NULL,
    path TEXT NOT NULL,
    digest TEXT NOT NULL,
    body TEXT NOT NULL,
    created REAL NOT NULL,
    PRIMARY KEY (project,path)
);
CREATE INDEX by_session ON agent_runs(session_id);
