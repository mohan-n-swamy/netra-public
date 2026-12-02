-- Append-only photo + Scheduler-fact snapshots. A submission remains one FieldSpecialist-day.
CREATE TABLE netra.audit_evidence (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    submission_id BIGINT NOT NULL REFERENCES netra.submission(id) ON DELETE RESTRICT,
    rubric_version TEXT,
    request_fingerprint TEXT,
    full_image BYTEA,
    nails_image BYTEA,
    upload_facts JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((rubric_version IS NULL) = (request_fingerprint IS NULL)),
    UNIQUE (submission_id, rubric_version, request_fingerprint, upload_facts)
);
CREATE INDEX audit_evidence_submission ON netra.audit_evidence (submission_id,id DESC);
CREATE TRIGGER audit_evidence_immutable BEFORE UPDATE OR DELETE ON netra.audit_evidence
FOR EACH ROW EXECUTE FUNCTION netra.audit_evidence_immutable();
ALTER TABLE netra.submission ADD COLUMN current_evidence_id BIGINT REFERENCES netra.audit_evidence(id);
ALTER TABLE netra.review_item ADD COLUMN evidence_id BIGINT REFERENCES netra.audit_evidence(id);
ALTER TABLE netra.review_item ADD COLUMN rubric_version TEXT;
ALTER TABLE netra.review_item DROP CONSTRAINT review_item_submission_id_key;
CREATE UNIQUE INDEX review_item_legacy_submission ON netra.review_item (submission_id) WHERE rubric_version IS NULL;
CREATE UNIQUE INDEX review_item_evidence ON netra.review_item (evidence_id) WHERE evidence_id IS NOT NULL;
