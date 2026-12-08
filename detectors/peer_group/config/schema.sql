-- schema.sql — Peer-Group Analyzer state, schema version 2
-- Schema version 2 re-keys persistence from calendar days to observation windows.
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('version', '2');

-- One row per observation window. THE table that defines coverage.
-- A window with status='gap' is an explicit record that no run covered it.
-- A missing row inside the trailing lookback is a bug, not a gap: the run
-- materializes gap rows before scoring (spec 6.3).
CREATE TABLE IF NOT EXISTS window_coverage (
    window_id       TEXT    PRIMARY KEY,      -- 'w86400-20769'
    window_idx      INTEGER NOT NULL,         -- floor(epoch / window_seconds)
    window_seconds  INTEGER NOT NULL,         -- window length, part of the key space
    window_start    TEXT    NOT NULL,         -- ISO8601 UTC, inclusive
    window_end      TEXT    NOT NULL,         -- ISO8601 UTC, exclusive
    status          TEXT    NOT NULL,         -- data | gap
    run_id          INTEGER REFERENCES runs(run_id) ON DELETE SET NULL,
    pods_scored     INTEGER NOT NULL DEFAULT 0,
    note            TEXT,
    CHECK (status IN ('data', 'gap')),
    CHECK (status = 'gap' OR run_id IS NOT NULL),
    UNIQUE (window_seconds, window_idx)
);

CREATE INDEX IF NOT EXISTS idx_window_idx
    ON window_coverage (window_seconds, window_idx, status);

-- One row per analyzer execution. MANY runs may map to ONE window; only the
-- first to complete owns that window (spec 6.2). Runs are an audit log, not the
-- key space for persistence.
CREATE TABLE IF NOT EXISTS runs (
    run_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    window_id           TEXT    NOT NULL,        -- derived from query_ts, spec 6.1
    query_ts            INTEGER NOT NULL,        -- pinned Prometheus eval epoch
    started_at          TEXT    NOT NULL,        -- ISO8601 UTC, process start
    finished_at         TEXT,
    prom_url            TEXT    NOT NULL,
    package_version     TEXT    NOT NULL,
    invoked_by          TEXT,                    -- free text: agent id, 'human', CI job
    pods_discovered     INTEGER NOT NULL DEFAULT 0,
    groups_scored       INTEGER NOT NULL DEFAULT 0,
    telemetry_suspect   INTEGER NOT NULL DEFAULT 0,  -- 0/1, from stale_endpoints gate
    census_drift        INTEGER NOT NULL DEFAULT 0,  -- 0/1
    windows_with_data   INTEGER NOT NULL DEFAULT 0,  -- trailing-7 count at run time
    window_outcome      TEXT    NOT NULL DEFAULT 'claimed',
                        -- claimed   : this run owns window_id and wrote scores
                        -- duplicate : window already had data; scores NOT written
                        -- forced    : --force replaced an existing window
                        -- failed    : nothing written
    status              TEXT    NOT NULL DEFAULT 'running',
                        -- running | ok | partial | failed
    notes               TEXT,
    CHECK (window_outcome IN ('claimed','duplicate','forced','failed'))
);

CREATE INDEX IF NOT EXISTS idx_runs_window ON runs (window_id, started_at);

-- One row per (window, pod, metric, group). The main table.
-- The primary key is what makes same-window double-counting impossible: a second
-- run in the same window cannot insert a second row, so it cannot inflate the
-- persistence count. This is a schema guarantee, not a convention.
CREATE TABLE IF NOT EXISTS scores (
    window_id         TEXT    NOT NULL REFERENCES window_coverage(window_id)
                              ON DELETE CASCADE,
    run_id            INTEGER NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    pod               TEXT    NOT NULL,
    role              TEXT    NOT NULL,          -- prefill | decode | unknown
    node              TEXT,
    gpu_model         TEXT,
    metric            TEXT    NOT NULL,
    group_key         TEXT    NOT NULL,          -- e.g. 'role=prefill'
    group_n           INTEGER NOT NULL,
    membership_hash   TEXT    NOT NULL,          -- sha256[:16] of sorted pod names
    value             REAL,                      -- NULL if missing
    group_median      REAL,
    group_mad         REAL,
    sigma_hat         REAL,
    z_robust          REAL,                      -- NULL when score_mode != 'robust_z'
    abs_deviation     REAL,
    score_mode        TEXT    NOT NULL,
                      -- robust_z | mad_zero_absolute | absolute_floor
                      -- | absolute_span | self_7w | cross_role | skipped
    is_outlier        INTEGER NOT NULL DEFAULT 0,  -- 0/1, threshold crossed in window
    is_watch          INTEGER NOT NULL DEFAULT 0,  -- 0/1, crossed Z_WATCH only
    majority_affected INTEGER NOT NULL DEFAULT 0,  -- 0/1
    scrape_coverage   REAL,                      -- from avg_over_time(up[WIN])
    skip_reason       TEXT,                      -- group_too_small, coverage_below_90pct, ...
    PRIMARY KEY (window_id, pod, metric, group_key)
);

CREATE INDEX IF NOT EXISTS idx_scores_persist
    ON scores (pod, metric, group_key, window_id);
CREATE INDEX IF NOT EXISTS idx_scores_outlier
    ON scores (window_id, is_outlier) WHERE is_outlier = 1;
CREATE INDEX IF NOT EXISTS idx_scores_window
    ON scores (window_id);

-- Group-level summary. Lets a later layer trend the median itself, which is the
-- one thing peer-group scoring is blind to (spec 1.3).
CREATE TABLE IF NOT EXISTS group_stats (
    window_id         TEXT    NOT NULL REFERENCES window_coverage(window_id)
                              ON DELETE CASCADE,
    metric            TEXT    NOT NULL,
    group_key         TEXT    NOT NULL,
    group_n           INTEGER NOT NULL,
    membership_hash   TEXT    NOT NULL,
    median            REAL,
    mad               REAL,
    sigma_hat         REAL,
    min_value         REAL,
    max_value         REAL,
    spread_ratio      REAL,     -- max / clamp_min(min, tiny); NULL if min == 0
    affected_fraction REAL,
    data_status       TEXT NOT NULL,  -- live | absent | zero_locked | unknown | skipped
    PRIMARY KEY (window_id, metric, group_key)
);

-- Findings that actually passed the persistence gate and were reported.
CREATE TABLE IF NOT EXISTS findings (
    finding_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    window_id           TEXT    NOT NULL REFERENCES window_coverage(window_id)
                                ON DELETE CASCADE,
    fingerprint         TEXT    NOT NULL, -- sha256[:16] of pod|metric|group_key|type
    pod                 TEXT,             -- NULL for group-level findings
    metric              TEXT    NOT NULL,
    group_key           TEXT    NOT NULL,
    finding_type        TEXT    NOT NULL,
                        -- peer_outlier | absolute_floor_breach | majority_affected
                        -- | missing_series | mad_zero_divergence | span_outlier
    verdict             TEXT    NOT NULL, -- HEADROOM | INCIDENT | WATCH | DATA_SUSPECT
    z_robust            REAL,
    windows_outlying_7  INTEGER NOT NULL, -- outlying windows WITH DATA, trailing 7
    windows_with_data_7 INTEGER NOT NULL, -- windows with data, trailing 7
    windows_gap_7       INTEGER NOT NULL, -- explicit gaps, trailing 7
    persistence_verdict TEXT    NOT NULL,
                        -- PERSISTENT | NOT_PERSISTENT | INSUFFICIENT_COVERAGE
    coverage_text       TEXT    NOT NULL, -- e.g. '2 of last 3 windows, 1 gap'
    first_seen_window   TEXT    NOT NULL,
    rank_score          REAL    NOT NULL, -- persistence-weighted, spec 6.8
    confidence          TEXT    NOT NULL, -- high | medium | low | none
    reported            INTEGER NOT NULL DEFAULT 0,  -- 0/1, survived the gate
    CHECK (windows_outlying_7 <= windows_with_data_7),
    CHECK (windows_with_data_7 + windows_gap_7 <= 7),
    CHECK (persistence_verdict IN
           ('PERSISTENT','NOT_PERSISTENT','INSUFFICIENT_COVERAGE')),
    UNIQUE (window_id, fingerprint)
);

CREATE INDEX IF NOT EXISTS idx_findings_fp ON findings (fingerprint, window_id);

-- Operator suppressions. Known-and-accepted things that must not be re-reported.
-- Pre-seeded with the EPP leader-election case so nobody "fixes" it. Spare
-- (shadow) EPPs need no row: the traffic check and the EPP scope leave them
-- out, by the roles in cluster.yaml, never by a name written here.
CREATE TABLE IF NOT EXISTS suppressions (
    pattern       TEXT PRIMARY KEY,   -- glob on 'pod|metric|group_key'
    reason        TEXT NOT NULL,
    added_by      TEXT NOT NULL,
    added_at      TEXT NOT NULL,
    expires_at    TEXT                -- NULL = permanent
);
INSERT OR IGNORE INTO suppressions(pattern, reason, added_by, added_at, expires_at)
VALUES
 ('*|replica_count|*',
  '0/1 replicas on spare EPPs is intentional leader election, not breakage.',
  'spec-2-peer-group', '2026-10-01', NULL);
