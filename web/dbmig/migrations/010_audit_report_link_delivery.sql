-- Preserve frozen attachment snapshots; new link snapshots record their delivery method.
-- Codes 10xx belong to Slack report delivery: 1000 attachment, 1010 authenticated link.
ALTER TABLE netra.audit_report_delivery
    ADD COLUMN delivery_method_code SMALLINT NOT NULL DEFAULT 1000
    CHECK (delivery_method_code IN (1000, 1010));

-- Null until a chat receipt/readback exists; file delivery continues to use file_id.
ALTER TABLE netra.audit_report_delivery_event
    ADD COLUMN message_ts TEXT;
