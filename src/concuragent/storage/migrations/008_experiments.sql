CREATE TABLE experiments (
  job_id TEXT PRIMARY KEY REFERENCES jobs(id),
  profile TEXT NOT NULL,
  kind TEXT NOT NULL,
  submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE experiment_events (
  seq INTEGER PRIMARY KEY,
  job_id TEXT NOT NULL REFERENCES jobs(id),
  epoch INTEGER NOT NULL,
  node TEXT NOT NULL,
  ts TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX experiment_by_job ON experiment_events(job_id,seq);
