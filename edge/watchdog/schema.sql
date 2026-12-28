-- Steer outage watchdog: D1 schema (apply with `wrangler d1 execute <db> --remote --file=schema.sql`).
-- Times are integer Unix seconds from the Worker's own clock. No card content is ever stored here.
--
-- Write budget (D1 free tier: 100k rows written/day, index writes included), one host on a 60s beat:
--   beat: nonce insert (+ index) + hosts update      ~3 x 1440 = 4320
--   cron: hosts last_cron_at update                   ~1 x 1440 = 1440
--   cron: expired nonce delete (+ index)              ~2 x 1440 = 2880
--   pushes: a few rows per incident                   negligible
-- Total ~9k rows/day, under 10% of the free quota.

CREATE TABLE IF NOT EXISTS hosts (
  host_id          TEXT PRIMARY KEY,
  boot_id          TEXT NOT NULL,
  last_seq         INTEGER NOT NULL,
  last_sent_at     INTEGER NOT NULL,
  last_beat_at     INTEGER NOT NULL,
  deck_ok          INTEGER NOT NULL CHECK (deck_ok IN (0, 1)),
  deck_fail_since  INTEGER,
  deck_fail_beats  INTEGER NOT NULL DEFAULT 0,
  state            TEXT NOT NULL CHECK (state IN ('up', 'down', 'unhealthy')),
  incident_id      TEXT,
  state_changed_at INTEGER NOT NULL,
  -- Fresh random value per state transition: the CAS token every transition is conditioned on,
  -- and the guard that makes dependent pending_pushes inserts commit only for the winning writer.
  transition_id    TEXT NOT NULL,
  last_cron_at     INTEGER,
  vapid_key_id     TEXT
);

CREATE TABLE IF NOT EXISTS nonces (
  nonce      TEXT PRIMARY KEY,
  expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS nonces_expires_at ON nonces (expires_at);

CREATE TABLE IF NOT EXISTS subscriptions (
  sub_id       TEXT PRIMARY KEY,
  endpoint     TEXT NOT NULL UNIQUE,
  p256dh       TEXT NOT NULL,
  auth         TEXT NOT NULL,
  vapid_key_id TEXT NOT NULL,
  created_at   INTEGER NOT NULL,
  disabled_at  INTEGER
);

CREATE TABLE IF NOT EXISTS pending_pushes (
  push_id         TEXT PRIMARY KEY,
  host_id         TEXT NOT NULL,
  incident_id     TEXT NOT NULL,
  kind            TEXT NOT NULL CHECK (kind IN ('down', 'unhealthy', 'up', 'test')),
  sub_id          TEXT NOT NULL,
  tag             TEXT NOT NULL,
  title           TEXT NOT NULL,
  body            TEXT NOT NULL,
  ttl_sec         INTEGER NOT NULL,
  attempts        INTEGER NOT NULL DEFAULT 0,
  -- NULL once the row is terminal (accepted, superseded, gave up, or subscription gone).
  next_attempt_at INTEGER,
  last_attempt_at INTEGER,
  last_status     INTEGER,
  accepted_at     INTEGER,
  superseded_at   INTEGER,
  failed_at       INTEGER,
  created_at      INTEGER NOT NULL
);
-- One row per outage, kept for the status page and for Steer to show afterwards. started_at is the last time
-- the computer was heard from (or, for 'unhealthy', the first failed check), so the length is the real one.
CREATE TABLE IF NOT EXISTS outages (
  incident_id TEXT PRIMARY KEY,
  host_id     TEXT NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('down', 'unhealthy')),
  started_at  INTEGER NOT NULL,
  ended_at    INTEGER
);
CREATE INDEX IF NOT EXISTS outages_started ON outages (host_id, started_at);

CREATE INDEX IF NOT EXISTS pending_pushes_due ON pending_pushes (accepted_at, superseded_at, next_attempt_at);
CREATE INDEX IF NOT EXISTS pending_pushes_incident ON pending_pushes (host_id, incident_id, sub_id);
CREATE INDEX IF NOT EXISTS pending_pushes_created ON pending_pushes (created_at);
