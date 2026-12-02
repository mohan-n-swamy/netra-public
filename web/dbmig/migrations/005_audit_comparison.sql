-- Current Scheduler snapshot; submitted document facts are independent of image retrieval.
CREATE TABLE IF NOT EXISTS netra.audit_attendance (
    emp_id TEXT NOT NULL,
    audit_date DATE NOT NULL,
    scheduler_specialist_id INTEGER,
    name TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL,
    hub TEXT NOT NULL DEFAULT 'Unknown',
    pre_attendance_given BOOLEAN,
    shift_attendance_given BOOLEAN,
    presence_status TEXT NOT NULL CHECK (presence_status IN ('present', 'absent', 'unknown')),
    full_uploaded BOOLEAN NOT NULL,
    nails_uploaded BOOLEAN NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (emp_id, audit_date)
);
CREATE INDEX IF NOT EXISTS audit_attendance_date ON netra.audit_attendance (audit_date, city);

-- Empty successful fetches and failed fetches also need evidence.
CREATE TABLE IF NOT EXISTS netra.audit_source_fetch (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    audit_date DATE NOT NULL,
    city TEXT NOT NULL,
    succeeded BOOLEAN NOT NULL,
    returned_count INTEGER NOT NULL CHECK (returned_count >= 0),
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Each provider attempt is retained, including paid errors/retries. Never upsert an attempt.
CREATE TABLE IF NOT EXISTS netra.model_audit (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    submission_id BIGINT NOT NULL REFERENCES netra.submission(id) ON DELETE RESTRICT,
    model TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'missing_photos', 'error')),
    answers JSONB NOT NULL,
    overall_status TEXT NOT NULL CHECK (overall_status IN ('PASS', 'FAIL', 'CANNOT_ASSESS')),
    review_required BOOLEAN NOT NULL,
    api_called BOOLEAN NOT NULL,
    usage_known BOOLEAN NOT NULL,
    usage JSONB NOT NULL,
    cost_usd NUMERIC(18,10) NOT NULL CHECK (cost_usd >= 0),
    latency_ms INTEGER NOT NULL CHECK (latency_ms >= 0),
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS model_audit_submission ON netra.model_audit (submission_id, id DESC);
CREATE INDEX IF NOT EXISTS model_audit_created ON netra.model_audit (created_at);

CREATE OR REPLACE FUNCTION netra.audit_evidence_immutable()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit attempts are immutable; append a new attempt';
END $$;
CREATE TRIGGER model_audit_immutable BEFORE UPDATE OR DELETE ON netra.model_audit
FOR EACH ROW EXECUTE FUNCTION netra.audit_evidence_immutable();
CREATE TRIGGER audit_source_fetch_immutable BEFORE UPDATE OR DELETE ON netra.audit_source_fetch
FOR EACH ROW EXECUTE FUNCTION netra.audit_evidence_immutable();

-- Historical eight-cell reviews deliberately have no new-grid snapshot identity.
ALTER TABLE netra.review ADD COLUMN IF NOT EXISTS rubric_version TEXT;
ALTER TABLE netra.review ADD COLUMN IF NOT EXISTS request_fingerprint TEXT;
