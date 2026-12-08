-- Schema 1: the records database.
-- Applied by the deploy pipeline (and by the tests through FakeD1.exec).
-- Every statement is idempotent so the file can be re-applied safely.

-- Key/value bookkeeping. schema_version tells the Worker which shape it has.
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', '1');

-- A single row a D1 batch() can UPDATE with an optimistic concurrency check:
-- a stale guard makes the batch fail, and D1 rolls the whole batch back.
CREATE TABLE IF NOT EXISTS batch_guard (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  ok INTEGER NOT NULL CHECK (ok = 1)
);
INSERT OR IGNORE INTO batch_guard (id, ok) VALUES (1, 1);

-- Append-only event log. seq is the global order; id groups an event's fields.
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  date TEXT NOT NULL,
  id TEXT NOT NULL,
  type TEXT NOT NULL,
  company TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT '',
  field TEXT NOT NULL DEFAULT '',
  value TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  artifact TEXT NOT NULL DEFAULT '',
  "commit" TEXT NOT NULL DEFAULT '',
  writer TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_date_seq ON events(date, seq);
CREATE INDEX IF NOT EXISTS idx_events_id_date_seq ON events(id, date, seq);

-- One row per job posting. entry_json is the full record; the columns are the
-- fields the dashboard filters and sorts on, kept in sync by the writer.
CREATE TABLE IF NOT EXISTS jobs (
  key TEXT PRIMARY KEY,
  entry_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT '',
  rank_score INTEGER,
  remote_status TEXT NOT NULL DEFAULT '',
  company TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  first_seen TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL,
  deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_rank_score ON jobs(rank_score);
CREATE INDEX IF NOT EXISTS idx_jobs_remote_status ON jobs(remote_status);
CREATE INDEX IF NOT EXISTS idx_jobs_updated_at ON jobs(updated_at);
CREATE INDEX IF NOT EXISTS idx_jobs_deleted_at ON jobs(deleted_at);

-- One row per application role. role_json is the full record; head_seq points
-- at the latest event for the role so a reader can catch up from the log.
CREATE TABLE IF NOT EXISTS roles (
  id TEXT PRIMARY KEY,
  role_json TEXT NOT NULL,
  status TEXT NOT NULL,
  company TEXT NOT NULL,
  role TEXT NOT NULL,
  job_key TEXT NOT NULL DEFAULT '',
  head_seq INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_roles_status ON roles(status);
CREATE INDEX IF NOT EXISTS idx_roles_job_key ON roles(job_key);

-- Small namespaced documents (cursors, settings, cached counts).
CREATE TABLE IF NOT EXISTS kv (
  ns TEXT NOT NULL,
  key TEXT NOT NULL,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (ns, key)
);

-- Artifacts stored in R2, indexed here. owner_kind says what owner_id means.
CREATE TABLE IF NOT EXISTS files (
  r2_key TEXT PRIMARY KEY,
  owner_kind TEXT NOT NULL CHECK (owner_kind IN ('role', 'job', 'global')),
  owner_id TEXT NOT NULL,
  doc TEXT NOT NULL,
  kind TEXT NOT NULL,
  git_path TEXT NOT NULL DEFAULT '',
  sha256 TEXT NOT NULL,
  size INTEGER NOT NULL,
  content_type TEXT NOT NULL,
  source_sha256 TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_owner ON files(owner_kind, owner_id);
