-- Frozen payload plus append-only delivery outcomes. One snapshot per channel/period/filter.
CREATE TABLE IF NOT EXISTS netra.audit_report_delivery (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    delivery_key TEXT NOT NULL UNIQUE,
    channel_id TEXT NOT NULL CHECK (channel_id = 'C0000000000'),
    summary_text TEXT NOT NULL,
    filename TEXT NOT NULL,
    csv_bytes BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS netra.audit_report_delivery_event (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    delivery_id BIGINT NOT NULL REFERENCES netra.audit_report_delivery(id) ON DELETE RESTRICT,
    state TEXT NOT NULL CHECK (state IN ('UPLOADED','COMPLETING','SENT','FAILED','UNCERTAIN')),
    file_id TEXT,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_report_delivery_latest
    ON netra.audit_report_delivery_event (delivery_id,id DESC);
CREATE TRIGGER audit_report_payload_immutable BEFORE UPDATE OR DELETE ON netra.audit_report_delivery
FOR EACH ROW EXECUTE FUNCTION netra.audit_evidence_immutable();
CREATE TRIGGER audit_report_events_immutable BEFORE UPDATE OR DELETE ON netra.audit_report_delivery_event
FOR EACH ROW EXECUTE FUNCTION netra.audit_evidence_immutable();
