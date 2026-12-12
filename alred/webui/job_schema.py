"""Durable acceptance independent of browser sessions."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES users(id), project TEXT REFERENCES scopes(id),
 request_key TEXT NOT NULL, request_hash TEXT NOT NULL, payload TEXT NOT NULL,
 state TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, updated REAL NOT NULL,
 claim_hash TEXT, manager TEXT, worker TEXT, result TEXT, error TEXT,
 expires_at REAL, purge_pending INTEGER NOT NULL DEFAULT 0, purged_at REAL,
 UNIQUE(actor,project,request_key)
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state,created);
CREATE UNIQUE INDEX IF NOT EXISTS temporary_request ON jobs(actor,request_key) WHERE project IS NULL;
CREATE TABLE IF NOT EXISTS temporary_inputs (
 id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES users(id), created REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS temporary_input_expiry ON temporary_inputs(expires_at);
CREATE INDEX IF NOT EXISTS job_expiry ON jobs(expires_at) WHERE project IS NULL;

"""
