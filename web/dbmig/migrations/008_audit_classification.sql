-- Current-source lookup recorded at ingestion; never claimed as historical assignment.
ALTER TABLE netra.audit_attendance ADD COLUMN IF NOT EXISTS cohort TEXT NOT NULL DEFAULT 'Unknown'
    CHECK (cohort IN ('At Home','ServiceHub','Other','Unknown'));
ALTER TABLE netra.audit_attendance ADD COLUMN IF NOT EXISTS classification_source TEXT NOT NULL DEFAULT 'unavailable';
ALTER TABLE netra.audit_attendance ADD COLUMN IF NOT EXISTS classification_observed_at TIMESTAMPTZ;
ALTER TABLE netra.audit_attendance ADD COLUMN IF NOT EXISTS classification_error TEXT;
ALTER TABLE netra.audit_attendance ADD COLUMN IF NOT EXISTS department_synced_at TIMESTAMPTZ;
ALTER TABLE netra.audit_attendance ADD COLUMN IF NOT EXISTS hub_source TEXT NOT NULL DEFAULT 'unavailable';
ALTER TABLE netra.audit_attendance ADD COLUMN IF NOT EXISTS hub_synced_at TIMESTAMPTZ;
