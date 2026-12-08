-- schema.sql — Headroom Ledger state. SQLite 3.38+ (needs strict tables).
-- Spec reference: §8.3.
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ─────────────────────────────────────────────────────────────────────────
-- Registry of known entry IDs. Hand-maintained. The harness asserts that
-- every entry a model returns appears here, so a typo in an entry_id
-- cannot silently create a duplicate entry with no history.
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS entry_registry (
    entry_id        TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    category        TEXT NOT NULL
                      CHECK (category IN ('headroom', 'dark_instrumentation')),
    module          TEXT NOT NULL,       -- 'opportunities/prefix_placement.py'
    canonical_unit  TEXT,                -- NULL for dark entries
    first_defined   TEXT NOT NULL,       -- ISO date the model was written
    retired_on      TEXT,                -- set if the MODEL is removed, not if
                                         -- the opportunity closes
    notes           TEXT
) STRICT;

INSERT OR IGNORE INTO entry_registry
    (entry_id, title, category, module, canonical_unit, first_defined) VALUES
 ('HL-001-prefix-placement',  'Prefix cache placement',
  'headroom', 'opportunities/prefix_placement.py',    'tokens/day',    '2026-11-12'),
 ('HL-002-prefill-kv-imbalance','Prefill KV imbalance',
  'headroom', 'opportunities/prefill_kv_imbalance.py','effective_pods','2026-11-12'),
 ('HL-003-request-waste',     'Request waste (evicted/cancelled)',
  'headroom', 'opportunities/request_waste.py',       'requests/day',  '2026-11-12'),
 -- canonical_unit is requests/day, not tokens/day: the expiry COUNT is the
 -- only measured quantity in this entry, so it is the headline (§5.4).
 ('HL-004-nixl-expiry',       'NIXL KV expiry forcing re-prefills',
  'headroom', 'opportunities/nixl_expiry.py',         'requests/day',  '2026-11-12'),
 ('HL-005-mfu-dark',          'MFU counters scraped but never increment',
  'dark_instrumentation','opportunities/dark_instrumentation.py',NULL,'2026-11-12'),
 ('HL-005-predictor-dark',    'Latency predictor metric family absent',
  'dark_instrumentation','opportunities/dark_instrumentation.py',NULL,'2026-11-12'),
 ('HL-005-dcgm-unused',       'DCGM deployed, emitting, and unused',
  'dark_instrumentation','opportunities/dark_instrumentation.py',NULL,'2026-11-12');

-- ─────────────────────────────────────────────────────────────────────────
-- One row per EXECUTION. NOT unique per window and NOT unique per date:
-- the calling agent may run this five times in an afternoon and that is
-- allowed. `window_coverage` is the window-keyed table that aging and
-- close-out read. `run` is provenance only.
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS run (
    run_id              INTEGER PRIMARY KEY AUTOINCREMENT,

    -- Window keying. Derived from query_end, NOT from started_at (§8.2.1).
    window_index        INTEGER NOT NULL,  -- floor(query_end_epoch / window_secs)
    window_hours        INTEGER NOT NULL DEFAULT 24,
    window_id           TEXT    NOT NULL,  -- 'W24-20261112', denormalized
    query_end           TEXT    NOT NULL,  -- ISO 8601 UTC, the PINNED timestamp
                                           -- every query in this run used
    window_start        TEXT    NOT NULL,  -- ISO 8601 UTC, inclusive
    window_end          TEXT    NOT NULL,  -- ISO 8601 UTC, exclusive

    -- Process facts. Deliberately separate from the window facts above, so
    -- nobody mistakes "when the process ran" for "which data it read".
    started_at          TEXT    NOT NULL,  -- ISO 8601 UTC
    finished_at         TEXT,
    invoked_by          TEXT,              -- free text from --invoked-by.
                                           -- Provenance only; nothing branches on it.

    mode                TEXT    NOT NULL
                          CHECK (mode IN ('tokens_only','tokens_and_dollars')),
    lookback_hours      INTEGER NOT NULL DEFAULT 24,   -- headline query lookback
    guard_window_days   INTEGER NOT NULL DEFAULT 7,

    -- Provenance that lets you attribute a number change to a cause.
    code_version        TEXT NOT NULL,   -- version of the package directory
    cost_model_hash     TEXT NOT NULL,   -- sha256 of cost_model.yaml
    epp_scope           TEXT NOT NULL,   -- the active EPP's selector, from cluster.yaml
    prom_url            TEXT NOT NULL,

    -- Run-level data-trust flags.
    stale_endpoints_max REAL,            -- llm_d_epp_flow_control_stale_endpoints
    data_trust          TEXT NOT NULL DEFAULT 'ok'
                          CHECK (data_trust IN ('ok','degraded','untrusted')),
    data_trust_reason   TEXT,
    tier_cap            TEXT             -- if set, no entry may exceed this tier
                          CHECK (tier_cap IN ('measured','modeled','speculative')),

    status              TEXT NOT NULL DEFAULT 'running'
                          CHECK (status IN ('running','ok','failed','aborted')),
    error               TEXT,

    -- The window id must actually encode the window length, so a window id
    -- minted under a different window_hours can never be mistaken for this
    -- one (§8.2.1).
    CHECK (window_id LIKE 'W' || window_hours || '-%')
) STRICT;

CREATE INDEX IF NOT EXISTS idx_run_window
    ON run(window_hours, window_index DESC, run_id DESC);
CREATE INDEX IF NOT EXISTS idx_run_started ON run(started_at DESC);

-- ─────────────────────────────────────────────────────────────────────────
-- WINDOW COVERAGE. One row per observation window, materialized — including
-- windows nobody ran. This is the table aging and close-out read, and the
-- reason a gap can never masquerade as a clean window.
--
-- A `gap` row exists because `state.py` back-fills every window between the
-- last recorded one and the current one on each run (§8.2.2). "We never
-- looked" is a stored fact here, not an absence to be inferred.
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS window_coverage (
    window_index    INTEGER NOT NULL,
    window_hours    INTEGER NOT NULL,
    window_id       TEXT    NOT NULL,
    window_start    TEXT    NOT NULL,
    window_end      TEXT    NOT NULL,

    state           TEXT    NOT NULL CHECK (state IN (
                        'data',          -- a trusted run landed here
                        'gap',           -- nobody ran. NOT a zero.
                        'contaminated'   -- a run landed, data not trustworthy.
                                         -- Treated as a gap for aging/close-out.
                    )),
    state_reason    TEXT,

    -- The run that established `state`. NULL for a gap, by construction.
    run_id          INTEGER REFERENCES run(run_id),
    run_count       INTEGER NOT NULL DEFAULT 0,   -- how many runs landed here.
                                                  -- >1 is fine; it still counts
                                                  -- ONCE for aging/close-out.
    superseded_count INTEGER NOT NULL DEFAULT 0,  -- how many were overwritten

    data_trust      TEXT CHECK (data_trust IN ('ok','degraded','untrusted')),
    recorded_at     TEXT NOT NULL,

    -- THE CONSTRAINT THAT MAKES DOUBLE-COUNTING UNREPRESENTABLE.
    -- One row per (window, window_hours). Not one per run.
    PRIMARY KEY (window_hours, window_index),

    -- A gap has no run; anything else must have one.
    CHECK ((state = 'gap' AND run_id IS NULL AND run_count = 0)
        OR (state != 'gap' AND run_id IS NOT NULL AND run_count >= 1)),
    CHECK (window_id LIKE 'W' || window_hours || '-%')
) STRICT;

CREATE INDEX IF NOT EXISTS idx_coverage_state
    ON window_coverage(window_hours, state, window_index DESC);

-- ─────────────────────────────────────────────────────────────────────────
-- The living state of each entry. ONE row per entry_id, updated in place.
-- This is the table you query to answer "what is open right now?"
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS entry_state (
    entry_id            TEXT PRIMARY KEY
                          REFERENCES entry_registry(entry_id),
    status              TEXT NOT NULL
                          CHECK (status IN ('open','closed','suppressed','dark')),

    -- How confident we are that `status` is the right label right now.
    -- SEPARATE from status on purpose: a week of nobody running the tool
    -- must not relabel an open entry as closed or as anything else. It only
    -- makes our judgement weaker. See §8.2.4.
    judgement           TEXT NOT NULL DEFAULT 'sufficient_coverage'
                          CHECK (judgement IN
                                 ('sufficient_coverage','insufficient_coverage')),

    -- Lifecycle, keyed on observation windows (§8.2.1). Every *_window
    -- column is a window index, not a date and not a run id.
    first_seen_window   INTEGER NOT NULL,   -- window it first opened in
    last_data_window    INTEGER NOT NULL,   -- last DATA window where it was
                                            -- open with a number
    last_eval_window    INTEGER NOT NULL,   -- last DATA window that evaluated
                                            -- it at all (incl. dark)
    closed_window       INTEGER,
    close_reason        TEXT,
    reopened_count      INTEGER NOT NULL DEFAULT 0,
    last_reopened_window INTEGER,

    -- Human-readable mirrors of the four above. Denormalized for reports;
    -- nothing computes from them.
    first_seen_window_id TEXT NOT NULL,
    first_seen_at        TEXT NOT NULL,     -- window_start of first_seen_window

    -- AGING. Counted in observation windows, never in days and never in runs.
    --
    --   age_windows          = current_window_index - first_seen_window.
    --                          Elapsed windows, including gaps. A problem does
    --                          not get younger because nobody looked.
    --   observed_windows     = count of DATA windows where it was evaluated.
    --                          This is the EVIDENCE count. Gaps and
    --                          contaminated windows never increment it.
    --   consecutive_data_windows_open  = run of DATA windows open, broken
    --                          only by a DATA window that was below the
    --                          close threshold. A gap does NOT break it.
    --   consecutive_data_windows_below = run of DATA windows below the close
    --                          threshold. A gap does NOT extend it and does
    --                          NOT reset it; it is simply skipped (§8.6).
    age_windows                     INTEGER NOT NULL DEFAULT 0,
    observed_windows                INTEGER NOT NULL DEFAULT 0,
    gap_windows_since_first_seen    INTEGER NOT NULL DEFAULT 0,
    consecutive_data_windows_open   INTEGER NOT NULL DEFAULT 0,
    consecutive_data_windows_below  INTEGER NOT NULL DEFAULT 0,

    -- Current headline figures, denormalized for fast reads.
    current_value       REAL,
    current_unit        TEXT,
    current_tier        TEXT
                          CHECK (current_tier IN
                                 ('measured','modeled','speculative')),
    current_rank        INTEGER,
    current_score       REAL,

    -- Baseline: the value when the entry first opened (or last reopened).
    -- This is what "down 40%" is measured against.
    baseline_value      REAL,
    baseline_window     INTEGER,

    -- Peak, so a closed entry still records how big it once was.
    peak_value          REAL,
    peak_window         INTEGER,

    updated_at          TEXT NOT NULL,     -- wall clock, provenance only

    -- Invariants. You cannot have more evidence than elapsed time, and the
    -- below-threshold run cannot be longer than the evidence it sits in.
    CHECK (observed_windows <= age_windows + 1),
    CHECK (consecutive_data_windows_below <= observed_windows),
    CHECK (consecutive_data_windows_open <= observed_windows),
    -- A closed entry must say when and why.
    CHECK (status != 'closed'
           OR (closed_window IS NOT NULL AND close_reason IS NOT NULL))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_entry_state_status
    ON entry_state(status, current_score DESC);

-- ─────────────────────────────────────────────────────────────────────────
-- RE-MEASUREMENT HISTORY. One row per (window, entry) — NOT one per run.
-- This is the trend source and the thing aging and close-out read.
--
-- Because it is window-keyed, a second run in the same window does not add
-- a row. It either replaces the row (last write wins, §8.2.3) or is
-- rejected as an overwrite with worse data. The replaced row is copied to
-- `measurement_superseded` first, so nothing is ever lost.
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS measurement (
    measurement_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER NOT NULL REFERENCES run(run_id),
    entry_id        TEXT    NOT NULL REFERENCES entry_registry(entry_id),

    -- Window keying, from run.query_end (§8.2.1).
    window_index    INTEGER NOT NULL,
    window_hours    INTEGER NOT NULL,
    window_id       TEXT    NOT NULL,
    query_end       TEXT    NOT NULL,         -- pinned eval timestamp
    write_count     INTEGER NOT NULL DEFAULT 1,  -- how many runs have written
                                                 -- this window+entry. For
                                                 -- reporting only; aging reads
                                                 -- the row, not this number.

    -- The number, in its canonical unit. NULL means dark or suppressed —
    -- and the CHECK below makes "dark with a number" impossible to store.
    value           REAL,
    unit            TEXT,
    tier            TEXT CHECK (tier IN ('measured','modeled','speculative')),

    -- Secondary units, as JSON: {"gpu_seconds/day": 6270, "usd/day": 4.18}
    -- plus a parallel tier map. Stored as JSON because the set of units
    -- varies by entry and by mode.
    secondary_json  TEXT,
    tier_map_json   TEXT,

    -- Ranking at the time of measurement.
    rank            INTEGER,
    score           REAL,

    -- Why this measurement is what it is.
    outcome         TEXT NOT NULL
                      CHECK (outcome IN
                             ('measured','dark','suppressed','error')),
    outcome_reason  TEXT,

    -- Shown work, so any historical number can be re-derived.
    arithmetic_json TEXT,     -- [{expr, substituted, result, unit}, ...]
    assumptions_json TEXT,    -- [{key, value, unit, source, confidence}, ...]
    guards_json     TEXT,     -- [{metric, state, detail, blocks_entry}, ...]
    queries_json    TEXT,     -- [{name, promql, window}, ...]
    caveats_json    TEXT,
    discount_applied REAL,
    model_version   TEXT NOT NULL,

    -- Hard invariant: a dark measurement cannot carry a number.
    CHECK (outcome != 'dark' OR (value IS NULL AND unit IS NULL)),
    -- And a measured one must.
    CHECK (outcome != 'measured' OR (value IS NOT NULL AND unit IS NOT NULL)),

    -- THE CONSTRAINT THAT MAKES SAME-WINDOW DOUBLE-COUNTING IMPOSSIBLE.
    -- Not a convention, not a code check, not a comment. The schema will
    -- refuse the second insert. §8.2.3 explains why we chose this over
    -- letting both rows exist and de-duplicating on read.
    UNIQUE (window_hours, window_index, entry_id),

    CHECK (window_id LIKE 'W' || window_hours || '-%')
) STRICT;

CREATE INDEX IF NOT EXISTS idx_measurement_entry_window
    ON measurement(entry_id, window_hours, window_index DESC);
CREATE INDEX IF NOT EXISTS idx_measurement_run
    ON measurement(run_id);

-- ─────────────────────────────────────────────────────────────────────────
-- SUPERSEDED MEASUREMENTS. APPEND-ONLY. Never updated, never pruned before
-- `measurement` is (§13.3).
--
-- When a later run in the SAME window replaces a measurement — the normal
-- and intended case being "I re-ran it with a corrected constant" — the old
-- row lands here. Last write wins for the trend; nothing is lost for the
-- audit. `superseded_reason` records what changed, which is how you tell a
-- constants fix from a cluster change (§8.9).
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS measurement_superseded (
    superseded_id     INTEGER PRIMARY KEY AUTOINCREMENT,

    -- Identity of the measurement that was replaced.
    old_run_id        INTEGER NOT NULL REFERENCES run(run_id),
    new_run_id        INTEGER NOT NULL REFERENCES run(run_id),
    entry_id          TEXT    NOT NULL REFERENCES entry_registry(entry_id),
    window_index      INTEGER NOT NULL,
    window_hours      INTEGER NOT NULL,
    window_id         TEXT    NOT NULL,

    -- The old numbers and the old shown work, verbatim.
    old_value         REAL,
    old_unit          TEXT,
    old_tier          TEXT,
    old_outcome       TEXT    NOT NULL,
    old_arithmetic_json TEXT,
    old_assumptions_json TEXT,
    old_cost_model_hash TEXT,
    old_model_version TEXT,

    -- Why it was replaced. Set by state.py from the run provenance diff.
    superseded_reason TEXT NOT NULL CHECK (superseded_reason IN (
                          'cost_model_changed',   -- corrected constant. The
                                                  -- legitimate overwrite case.
                          'code_version_changed',
                          'model_version_changed',
                          'data_trust_improved',  -- contaminated -> data
                          'rerun_same_inputs'     -- nothing changed; honest
                                                  -- re-run. Still overwrites.
                      )),
    superseded_detail TEXT,
    superseded_at     TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_superseded_entry
    ON measurement_superseded(entry_id, window_hours, window_index DESC);

-- ─────────────────────────────────────────────────────────────────────────
-- Lifecycle events. Human-readable history of what happened to an entry.
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS entry_event (
    event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id     TEXT    NOT NULL REFERENCES entry_registry(entry_id),
    run_id       INTEGER NOT NULL REFERENCES run(run_id),

    -- Which observation window the event belongs to. Unlike `measurement`
    -- this is NOT unique per window: an entry can legitimately gain two
    -- events in one window (e.g. 'measurement_superseded' then
    -- 'tier_changed') and we want both in the history.
    window_index INTEGER NOT NULL,
    window_hours INTEGER NOT NULL,
    window_id    TEXT    NOT NULL,
    occurred_at  TEXT    NOT NULL,   -- wall clock, provenance only

    event_type   TEXT    NOT NULL CHECK (event_type IN (
                      'opened', 'closed', 'reopened', 'went_dark',
                      'came_back_from_dark', 'suppressed', 'unsuppressed',
                      'tier_changed', 'value_jumped', 'model_version_changed',
                      'cost_model_changed', 'pinned_constant_stale',
                      -- window-keying events
                      'measurement_superseded',   -- a re-run replaced a row
                      'overwrite_refused',        -- worse data was rejected
                      'coverage_insufficient',    -- judgement went thin
                      'coverage_restored',
                      'window_gap_recorded',      -- back-filled a gap
                      'window_contaminated'       -- scrape outage, §9.5
                   )),
    from_value   REAL,
    to_value     REAL,
    from_tier    TEXT,
    to_tier      TEXT,
    detail       TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_entry_event_entry
    ON entry_event(entry_id, window_hours, window_index DESC, event_id DESC);

-- ─────────────────────────────────────────────────────────────────────────
-- Dark instrumentation detail. Separate table because it has no numbers
-- and a different shape. Normalizing it into `measurement` would require
-- nullable value columns everywhere and invite a fabricated zero.
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS dark_observation (
    dark_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER NOT NULL REFERENCES run(run_id),
    entry_id        TEXT    NOT NULL REFERENCES entry_registry(entry_id),

    -- Window-keyed like `measurement`, for the same reason: five runs in one
    -- afternoon are one observation that the metric is still dark.
    window_index    INTEGER NOT NULL,
    window_hours    INTEGER NOT NULL,
    window_id       TEXT    NOT NULL,
    query_end       TEXT    NOT NULL,

    detection_mode  TEXT NOT NULL CHECK (detection_mode IN (
                        'absent',            -- absent_over_time == 1
                        'scraped_but_flat',  -- series exist, increase == 0
                        'present_unused'     -- data is there; nobody reads it
                     )),
    series_count    INTEGER,       -- one per server for MFU, per GPU for DCGM, 0 for absent
    increase_7d     REAL,          -- 0.0 for MFU; NULL when absent
    absent_over_7d  INTEGER CHECK (absent_over_7d IN (0, 1)),
    detection_query TEXT NOT NULL,

    metrics_json    TEXT NOT NULL, -- the metric names involved
    fix             TEXT,
    fix_kind        TEXT CHECK (fix_kind IN
                        ('vllm_flag','epp_config','dashboard','none')),
    cost_of_fix     TEXT,
    blocked_entry_id TEXT REFERENCES entry_registry(entry_id),

    -- There is NO value column here, by design. A fabricated recoverable
    -- number is not representable in this table. Window keying did not add
    -- one and must never add one (§14.5 asserts this against the live
    -- schema, not against this document).

    UNIQUE (window_hours, window_index, entry_id),
    CHECK (window_id LIKE 'W' || window_hours || '-%')
) STRICT;

CREATE INDEX IF NOT EXISTS idx_dark_entry
    ON dark_observation(entry_id, window_hours, window_index DESC);

-- ─────────────────────────────────────────────────────────────────────────
-- Pinned-constant tracking. Catches staleness and silent config drift.
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS pinned_constant_check (
    check_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        INTEGER NOT NULL REFERENCES run(run_id),
    key           TEXT    NOT NULL,          -- 'engine_ttl'
    value_json    TEXT    NOT NULL,
    verified_on   TEXT    NOT NULL,          -- date a HUMAN last checked it
    -- This one stays in DAYS on purpose. It measures how long ago a person
    -- looked at a cluster config the tool is forbidden to read (§5.4). That
    -- is wall-clock staleness of human knowledge, not an observation of the
    -- cluster, so observation windows are the wrong unit for it.
    age_days      INTEGER NOT NULL,
    is_stale      INTEGER NOT NULL CHECK (is_stale IN (0, 1)),
    used_by_json  TEXT    NOT NULL,
    UNIQUE (run_id, key)
) STRICT;

-- ─────────────────────────────────────────────────────────────────────────
-- Convenience views.
-- ─────────────────────────────────────────────────────────────────────────

-- The ranked ledger as of the latest state update.
CREATE VIEW IF NOT EXISTS v_open_ledger AS
SELECT s.entry_id, r.title, s.current_value, s.current_unit, s.current_tier,
       s.current_rank, s.current_score,
       s.age_windows, s.observed_windows, s.judgement,
       s.baseline_value,
       CASE WHEN s.baseline_value IS NULL OR s.baseline_value = 0 THEN NULL
            ELSE (s.current_value - s.baseline_value) / s.baseline_value
       END AS change_vs_baseline
FROM entry_state s
JOIN entry_registry r USING (entry_id)
WHERE s.status = 'open'
ORDER BY s.current_score DESC;

-- Trend over the last 14 observation windows. Note what this does NOT do:
-- it does not use date('now'). The cut-off is a window index relative to
-- the newest window we actually have, so a two-week pause in invocation
-- shows you the last 14 windows WITH DATA rather than an empty result.
CREATE VIEW IF NOT EXISTS v_entry_trend AS
SELECT m.entry_id, m.window_id, m.window_index, m.window_hours,
       m.query_end, m.value, m.unit, m.tier, m.rank
FROM measurement m
WHERE m.outcome = 'measured'
  AND m.window_index > (
        SELECT MAX(window_index) - 14
        FROM window_coverage
        WHERE window_hours = m.window_hours
          AND state = 'data'
      )
ORDER BY m.entry_id, m.window_index;

-- Every window in the trend range, including the ones nobody ran. LEFT JOIN
-- from coverage, so a gap appears as a row with a NULL value. A consumer
-- that plots this cannot silently draw a gap as a drop to zero.
CREATE VIEW IF NOT EXISTS v_entry_trend_with_gaps AS
SELECT c.window_id, c.window_index, c.window_hours, c.state,
       m.entry_id, m.value, m.unit, m.tier
FROM window_coverage c
LEFT JOIN measurement m
       ON m.window_index = c.window_index
      AND m.window_hours = c.window_hours
      AND m.outcome = 'measured'
WHERE c.window_index > (
        SELECT MAX(window_index) - 14
        FROM window_coverage
        WHERE window_hours = c.window_hours AND state = 'data'
      )
ORDER BY m.entry_id, c.window_index;

-- Current dark instrumentation, as of the newest DATA window.
CREATE VIEW IF NOT EXISTS v_dark_now AS
SELECT d.entry_id, r.title, d.window_id, d.detection_mode, d.series_count,
       d.increase_7d, d.fix, d.fix_kind, d.cost_of_fix, d.blocked_entry_id
FROM dark_observation d
JOIN entry_registry r USING (entry_id)
WHERE (d.window_hours, d.window_index) = (
        SELECT window_hours, MAX(window_index)
        FROM window_coverage
        WHERE state = 'data'
        GROUP BY window_hours
        ORDER BY window_hours
        LIMIT 1
      );

-- Coverage health. What `status` (§13.4) reads, and the only place that
-- decides whether coverage is thin.
CREATE VIEW IF NOT EXISTS v_coverage_recent AS
SELECT window_hours,
       SUM(state = 'data')         AS data_windows,
       SUM(state = 'gap')          AS gap_windows,
       SUM(state = 'contaminated') AS contaminated_windows,
       MAX(window_index)           AS newest_window,
       MIN(window_index)           AS oldest_window
FROM (
    SELECT window_hours, state, window_index
    FROM window_coverage
    ORDER BY window_hours, window_index DESC
    LIMIT 7                     -- COVERAGE_LOOKBACK_WINDOWS (§8.2.4)
)
GROUP BY window_hours;
