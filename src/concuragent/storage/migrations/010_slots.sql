CREATE TABLE job_slots (
 run_id TEXT NOT NULL REFERENCES runs(id),
 snapshot TEXT NOT NULL,
 plan_hash TEXT NOT NULL,
 slot_id TEXT NOT NULL,
 job_id TEXT NOT NULL REFERENCES jobs(id),
 PRIMARY KEY(run_id,snapshot,plan_hash,slot_id)
);
CREATE INDEX slots_job ON job_slots(job_id);
