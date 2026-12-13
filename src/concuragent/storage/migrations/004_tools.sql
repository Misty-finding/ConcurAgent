CREATE TABLE calls (
    run_id TEXT NOT NULL REFERENCES runs(id),
    turn INTEGER NOT NULL,
    action_hash TEXT NOT NULL,
    receipt TEXT NOT NULL,
    PRIMARY KEY(run_id, turn)
);
CREATE TABLE artifacts (
    run_id TEXT NOT NULL REFERENCES runs(id),
    digest TEXT NOT NULL,
    size INTEGER NOT NULL,
    PRIMARY KEY(run_id, digest)
);
