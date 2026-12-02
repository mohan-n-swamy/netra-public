-- Netra review/calibration schema (Postgres). Owner: netra_app role.
-- Single source of truth for the review webapp. Netra's batch DUAL-WRITES submission
-- + per-cell results here; the daily sampler + reviewer + adjudicator write the rest.
-- Forward-only. Applied via web/db/migrate.py (tracked in netra.schema_migrations).

CREATE SCHEMA IF NOT EXISTS netra;

CREATE TABLE IF NOT EXISTS netra.schema_migrations (
    name        TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One scored submission (mirrors a compliance_results row from the scorer).
CREATE TABLE IF NOT EXISTS netra.submission (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    emp_id          TEXT NOT NULL,
    sub_date        DATE NOT NULL,                 -- audit date
    name            TEXT,
    hub             TEXT,
    city            TEXT,
    gender          TEXT,                          -- male|female|unknown
    source          TEXT NOT NULL DEFAULT 'api',   -- sheet|api
    overall_status  TEXT NOT NULL,                 -- PASS|FAIL|CANNOT_ASSESS
    percentage      REAL,
    vision_calls    INT DEFAULT 0,
    cached_tokens   INT DEFAULT 0,
    cost_usd        NUMERIC(10,5) DEFAULT 0,       -- measured per-submission paid cost
    full_image      BYTEA,                         -- cached bytes (signed URLs expire ~24h)
    nails_image     BYTEA,
    scored_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (emp_id, sub_date)
);
CREATE INDEX IF NOT EXISTS idx_sub_date ON netra.submission (sub_date);
CREATE INDEX IF NOT EXISTS idx_sub_status ON netra.submission (overall_status);

-- Netra's per-cell verdict for a submission (8 vision cells; uploaded is derived elsewhere).
CREATE TABLE IF NOT EXISTS netra.cell_result (
    submission_id   BIGINT NOT NULL REFERENCES netra.submission(id) ON DELETE CASCADE,
    cell            TEXT NOT NULL,                 -- nail_trimmed, clean_shave, ...
    verdict         TEXT NOT NULL,                 -- PASS|FAIL|CANNOT_ASSESS
    reason          TEXT,                          -- Netra's free-text reason (NOT shown to reviewer)
    PRIMARY KEY (submission_id, cell)
);

-- A case routed to the daily review worklist, tagged with WHY (the 4 buckets).
CREATE TABLE IF NOT EXISTS netra.review_item (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    submission_id   BIGINT NOT NULL REFERENCES netra.submission(id) ON DELETE CASCADE,
    bucket          TEXT NOT NULL,                 -- sidelane_penalty|control_pass|indeterminate|historical_drift
    assigned_date   DATE NOT NULL DEFAULT (now() AT TIME ZONE 'Asia/Kolkata')::date,
    status          TEXT NOT NULL DEFAULT 'pending', -- pending|reviewed
    UNIQUE (submission_id)                          -- a submission is sampled into at most one bucket/day
);
CREATE INDEX IF NOT EXISTS idx_ri_status ON netra.review_item (status, assigned_date);

-- The reviewer's BLIND independent verdict per cell (locked once submitted).
CREATE TABLE IF NOT EXISTS netra.review (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    review_item_id  BIGINT NOT NULL REFERENCES netra.review_item(id) ON DELETE CASCADE,
    reviewer_email  TEXT NOT NULL,
    reviewed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (review_item_id)                          -- one settled review per item
);
CREATE TABLE IF NOT EXISTS netra.review_cell (
    review_id       BIGINT NOT NULL REFERENCES netra.review(id) ON DELETE CASCADE,
    cell            TEXT NOT NULL,
    verdict         TEXT NOT NULL,                 -- PASS|FAIL|CANNOT_ASSESS (reviewer's call)
    reason_code     TEXT,                          -- standardized enum (web/reasons.py); NULL for PASS
    PRIMARY KEY (review_id, cell)
);

-- Historical human scores (for Control-2 drift + adjudication). Loaded from the source sheet.
CREATE TABLE IF NOT EXISTS netra.human_score (
    emp_id          TEXT NOT NULL,
    sub_date        DATE NOT NULL,
    cell            TEXT NOT NULL,
    verdict         TEXT NOT NULL,
    PRIMARY KEY (emp_id, sub_date, cell)
);

-- Adjudication: independent third verdict on Netra-vs-human disagreements.
CREATE TABLE IF NOT EXISTS netra.adjudication (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    emp_id          TEXT NOT NULL,
    sub_date        DATE NOT NULL,
    cell            TEXT NOT NULL,
    netra_verdict   TEXT,
    human_verdict   TEXT,
    truth_verdict   TEXT NOT NULL,                 -- adjudicator's independent call
    reason_code     TEXT,
    adjudicator     TEXT NOT NULL,
    adjudicated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (emp_id, sub_date, cell)
);

-- One recorded calibration result per day (the deliverable).
CREATE TABLE IF NOT EXISTS netra.daily_calibration (
    cal_date            DATE PRIMARY KEY,
    volume              INT,                       -- submissions processed
    sidelane_count      INT,                       -- FAIL cases double-reviewed
    reviewed_count      INT,
    agreement_pct       REAL,                      -- reviewer-vs-Netra agreement on reviewed cells
    sidelane_agreement  REAL,                      -- agreement on the FAIL bucket specifically
    false_negative_pct  REAL,                      -- control-1: PASS cases the reviewer flipped to FAIL
    drift_pct           REAL,                      -- control-2: historical cases where reviewer != old human
    cost_usd            NUMERIC(10,4),
    cost_inr            NUMERIC(12,2),             -- cost_usd * 100
    computed_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
