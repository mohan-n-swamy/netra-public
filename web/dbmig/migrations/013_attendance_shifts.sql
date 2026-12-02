-- Exact dated Scheduler attendance[].shift_label; never inferred from clock times.
ALTER TABLE netra.audit_attendance
    ADD COLUMN shifts TEXT[] NOT NULL DEFAULT ARRAY['Unknown']::text[],
    ADD COLUMN shift_source TEXT NOT NULL DEFAULT 'unavailable',
    ADD COLUMN shift_observed_at TIMESTAMPTZ,
    ADD CONSTRAINT audit_attendance_shifts CHECK (
        cardinality(shifts)>0 AND shifts <@ ARRAY['S1','S2','S3','P1','P2','Unknown']::text[]);
