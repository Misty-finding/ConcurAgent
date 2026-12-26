CREATE TABLE run_leases (
    run_id TEXT NOT NULL PRIMARY KEY REFERENCES runs(id),
    owner_id TEXT NOT NULL,
    owner_epoch INTEGER NOT NULL CHECK(typeof(owner_epoch) = 'integer' AND owner_epoch >= 1),
    lease_until TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE approval_tickets (
    approval_hash TEXT NOT NULL PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    plan_ref TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected','stale','consumed')),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE cancel_requests (
    run_id TEXT NOT NULL PRIMARY KEY REFERENCES runs(id),
    request_key TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK(state IN ('requested','cleaning','done','cleanup_pending')),
    cleanup_op_id TEXT REFERENCES operation_receipts(op_id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
