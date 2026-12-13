CREATE TABLE pools (
    run_id TEXT PRIMARY KEY REFERENCES runs(id),
    token_limit INTEGER NOT NULL CHECK(token_limit >= 0),
    turn_limit INTEGER NOT NULL CHECK(turn_limit >= 0)
);
CREATE TABLE requests (
    run_id TEXT NOT NULL REFERENCES pools(run_id),
    turn INTEGER NOT NULL,
    reserved INTEGER NOT NULL CHECK(reserved > 0),
    charged INTEGER CHECK(charged >= 0 AND charged <= reserved),
    response TEXT,
    PRIMARY KEY (run_id, turn)
);
