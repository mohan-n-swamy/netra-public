-- Apply separately as the VOC CT database owner, never through Netra's migration runner.
-- Narrow read-only view: no employee names, phone numbers, email or training results.
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'voc_control_tower' THEN
        RAISE EXCEPTION 'This script targets the voc_control_tower database only';
    END IF;
END $$;
CREATE SCHEMA IF NOT EXISTS netra_reference;
REVOKE ALL ON SCHEMA netra_reference FROM PUBLIC;
CREATE OR REPLACE VIEW netra_reference.specialist_classification AS
SELECT COALESCE(u.employee_code,m.emp_id) AS employee_code,
       u.department_canonical,u.mple_synced_at AS department_synced_at,
       m.specialist_id,h.hub_name,h.city_code,h.synced_at AS hub_synced_at
FROM training.user_registry u
FULL OUTER JOIN (SELECT specialist_id,emp_id,hub_id FROM specialist.master WHERE is_deleted=FALSE) m
  ON m.emp_id=u.employee_code
LEFT JOIN hub_org.hub h ON h.hub_id=m.hub_id;
REVOKE ALL ON netra_reference.specialist_classification FROM PUBLIC;
GRANT USAGE ON SCHEMA netra_reference TO netra_rbac_ro;
GRANT SELECT ON netra_reference.specialist_classification TO netra_rbac_ro;
COMMENT ON VIEW netra_reference.specialist_classification IS
    'Current TrainingAcademy department and exact Scheduler FieldSpecialist hub reference for Netra. Not historical attribution.';
COMMIT;
