CREATE TABLE intake_batches (
    batch_id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    manifest TEXT NOT NULL,
    cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0,1))
);
CREATE TABLE intake_items (
    item_key TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES intake_batches(batch_id),
    ordinal INTEGER NOT NULL,
    module_ref TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    entries TEXT NOT NULL,
    deadline REAL NOT NULL,
    last_error TEXT,
    UNIQUE(batch_id,ordinal)
);
CREATE TABLE intake_rounds (
    item_key TEXT NOT NULL REFERENCES intake_items(item_key),
    round_no INTEGER NOT NULL CHECK(round_no IN (1,2)),
    client_key TEXT NOT NULL UNIQUE,
    request TEXT NOT NULL,
    tokens INTEGER NOT NULL CHECK(tokens>0),
    turns INTEGER NOT NULL CHECK(turns>0),
    prior_ref TEXT,
    plan_ref TEXT,
    run_id TEXT UNIQUE REFERENCES agent_runs(run_id),
    PRIMARY KEY(item_key,round_no),
    CHECK((round_no=2) = (prior_ref IS NOT NULL))
);
