CREATE TABLE timeline (
    run_id TEXT NOT NULL REFERENCES runs(id),
    seq INTEGER NOT NULL,
    actor TEXT NOT NULL,
    source_seq INTEGER NOT NULL,
    at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY(run_id,seq),
    UNIQUE(run_id,actor,source_seq)
);
CREATE TRIGGER timeline_agent AFTER INSERT ON events BEGIN
    INSERT INTO timeline(run_id,seq,actor,source_seq)
    SELECT NEW.run_id,coalesce(max(seq),0)+1,'agent',NEW.seq FROM timeline WHERE run_id=NEW.run_id;
END;
CREATE TRIGGER timeline_worker AFTER INSERT ON experiment_events BEGIN
    INSERT INTO timeline(run_id,seq,actor,source_seq)
    SELECT j.run_id,coalesce((SELECT max(seq) FROM timeline WHERE run_id=j.run_id),0)+1,'worker',NEW.seq
    FROM jobs j WHERE id=NEW.job_id;
END;
CREATE TABLE fact_versions (
    project TEXT NOT NULL, path TEXT NOT NULL, digest TEXT NOT NULL,
    body TEXT NOT NULL, created REAL NOT NULL,
    PRIMARY KEY(project,path,digest,body)
);
INSERT INTO fact_versions SELECT * FROM facts;
