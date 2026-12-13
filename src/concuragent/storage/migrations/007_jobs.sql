CREATE TABLE jobs (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id),
  call_id TEXT NOT NULL,
  plan_hash TEXT NOT NULL,
  snapshot TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('queued','active','done','cancelled')),
  epoch INTEGER NOT NULL DEFAULT 0,
  owner TEXT,
  lease_until INTEGER,
  result_ref TEXT,
  UNIQUE(run_id,call_id)
);
CREATE TABLE wakeups (
  job_id TEXT PRIMARY KEY REFERENCES jobs(id),
  run_id TEXT NOT NULL REFERENCES runs(id),
  consumed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX pending_wakeups ON wakeups(run_id,consumed);
