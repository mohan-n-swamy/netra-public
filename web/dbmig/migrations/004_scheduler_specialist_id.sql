-- Persist the scheduler's OWN FieldSpecialist id on each submission.
--
-- The penalty write-back API (POST /api/v1/specialist/penalty/) identifies a person by
-- the scheduler attendance `id`, which is NOT emp_id: verified live 2026-07-29,
-- FieldSpecialist id=1768 carries emp_id=2923. Netra previously kept only emp_id, so a
-- confirmed violation could not name the right person on the scheduler side.
--
-- NULLable by design: the legacy sheet source is a different (clinic-keyed) cohort
-- with no scheduler identity, and every row written before this migration predates
-- the field. Rows with NULL cannot be penalized — the write path skips them loudly
-- rather than guessing an id. No backfill: historical review items are not
-- retro-penalized (decision 2026-07-29).
ALTER TABLE netra.submission ADD COLUMN IF NOT EXISTS scheduler_specialist_id INTEGER;

-- The penalty trigger looks a submission up by this id when reconciling what has
-- already been written back; index it so that stays cheap as the table grows.
CREATE INDEX IF NOT EXISTS submission_scheduler_specialist_id_idx
    ON netra.submission (scheduler_specialist_id)
    WHERE scheduler_specialist_id IS NOT NULL;
