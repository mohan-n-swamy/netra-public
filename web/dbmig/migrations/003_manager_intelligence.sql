-- Manager Intelligence read-model inputs. Forward-only; no existing review data is rewritten.
-- Writers for these ledgers are intentionally separate from the read-only Intelligence route.

-- One Scheduler city attempt in an all-city run. A missing city row is observable data, not zero.
CREATE TABLE IF NOT EXISTS netra.ingestion_run (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scheduled_for       TIMESTAMPTZ NOT NULL,
    scope               TEXT NOT NULL CHECK (scope IN ('ALL_CITIES', 'MANUAL_CITY')),
    source              TEXT NOT NULL DEFAULT 'api',
    started_at          TIMESTAMPTZ,
    finished_at         TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ingestion_run_scope_scheduled
    ON netra.ingestion_run (scope, scheduled_for DESC);

CREATE TABLE IF NOT EXISTS netra.ingestion_run_city (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id              BIGINT NOT NULL REFERENCES netra.ingestion_run(id) ON DELETE RESTRICT,
    scheduled_for       TIMESTAMPTZ NOT NULL,
    city                TEXT NOT NULL,
    city_id             INTEGER NOT NULL,
    source              TEXT NOT NULL DEFAULT 'api',
    state               TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (state IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED')),
    started_at          TIMESTAMPTZ,
    finished_at         TIMESTAMPTZ,
    source_returned     INTEGER NOT NULL DEFAULT 0 CHECK (source_returned >= 0),
    new_cases           INTEGER NOT NULL DEFAULT 0 CHECK (new_cases >= 0),
    already_known       INTEGER NOT NULL DEFAULT 0 CHECK (already_known >= 0),
    source_rejected     INTEGER NOT NULL DEFAULT 0 CHECK (source_rejected >= 0),
    scored_pass         INTEGER NOT NULL DEFAULT 0 CHECK (scored_pass >= 0),
    scored_fail         INTEGER NOT NULL DEFAULT 0 CHECK (scored_fail >= 0),
    true_indeterminate  INTEGER NOT NULL DEFAULT 0 CHECK (true_indeterminate >= 0),
    deferred            INTEGER NOT NULL DEFAULT 0 CHECK (deferred >= 0),
    processing_failed   INTEGER NOT NULL DEFAULT 0 CHECK (processing_failed >= 0),
    retries             INTEGER NOT NULL DEFAULT 0 CHECK (retries >= 0),
    cost_usd            NUMERIC(12,5) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
    error_code          TEXT,
    error_detail        TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, city_id)
);
CREATE INDEX IF NOT EXISTS idx_ingestion_run_city_scheduled
    ON netra.ingestion_run_city (scheduled_for DESC, city_id);

-- One candidate Scheduler write per locked daily Reviewer FAIL field. R&R has no relation to this table.
CREATE TABLE IF NOT EXISTS netra.penalty_mapping (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cell                TEXT NOT NULL,
    reason_code         TEXT NOT NULL,
    scheduler_type_id   INTEGER NOT NULL,
    mapping_version     TEXT NOT NULL,
    effective_from      DATE NOT NULL,
    effective_to        DATE,
    confirmed_at        TIMESTAMPTZ NOT NULL,
    CHECK (effective_to IS NULL OR effective_to >= effective_from),
    UNIQUE (cell, reason_code, mapping_version)
);
-- A date must resolve to exactly one confirmed mapping; versions never overlap.
CREATE EXTENSION IF NOT EXISTS btree_gist;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname='penalty_mapping_no_effective_overlap'
          AND conrelid='netra.penalty_mapping'::regclass
    ) THEN
        ALTER TABLE netra.penalty_mapping ADD CONSTRAINT penalty_mapping_no_effective_overlap
            EXCLUDE USING gist (
                cell WITH =,
                reason_code WITH =,
                daterange(effective_from, COALESCE(effective_to + 1, 'infinity'::date), '[)') WITH &&
            );
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS netra.penalty_proposal (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    review_id           BIGINT NOT NULL REFERENCES netra.review(id) ON DELETE RESTRICT,
    cell                TEXT NOT NULL,
    scheduler_specialist_id TEXT NOT NULL,
    submission_date     DATE NOT NULL,
    reason_code         TEXT NOT NULL,
    mapping_id          BIGINT REFERENCES netra.penalty_mapping(id) ON DELETE RESTRICT,
    scheduler_type_id   INTEGER,
    mapping_version     TEXT,
    confirmed_at        TIMESTAMPTZ,
    state               TEXT NOT NULL DEFAULT 'UNMAPPED'
                        CHECK (state IN ('UNMAPPED', 'POST_PENDING', 'POSTING', 'SUCCEEDED',
                                         'FAILED', 'UNKNOWN', 'VOIDED', 'IDENTITY_DATE_MISMATCH',
                                         'POST_VERIFY_MISMATCH')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (review_id, cell),
    CHECK ((state = 'UNMAPPED' AND mapping_id IS NULL AND scheduler_type_id IS NULL AND mapping_version IS NULL
            AND confirmed_at IS NULL)
           OR (state <> 'UNMAPPED' AND mapping_id IS NOT NULL AND scheduler_type_id IS NOT NULL AND mapping_version IS NOT NULL
               AND confirmed_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_penalty_proposal_state
    ON netra.penalty_proposal (state, submission_date DESC);

-- A proposal must be a locked daily Reviewer FAIL for the same FieldSpecialist/date; no free-text identity.
CREATE OR REPLACE FUNCTION netra.assert_penalty_proposal_locked_fail()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE expected_emp TEXT; expected_date DATE; expected_verdict TEXT;
DECLARE mapped_type INTEGER; mapped_version TEXT; mapped_confirmed TIMESTAMPTZ;
BEGIN
    -- Proposal updates and Scheduler attempts share this transaction lock. It prevents a
    -- terminal write from committing alongside a concurrent VOIDED/mapping change.
    IF TG_OP='UPDATE' THEN
        PERFORM pg_advisory_xact_lock(OLD.id);
    END IF;
    SELECT s.emp_id, s.sub_date, rc.verdict INTO expected_emp, expected_date, expected_verdict
    FROM netra.review r
    JOIN netra.review_item ri ON ri.id=r.review_item_id
    JOIN netra.submission s ON s.id=ri.submission_id
    JOIN netra.review_cell rc ON rc.review_id=r.id AND rc.cell=NEW.cell
    WHERE r.id=NEW.review_id;
    IF NOT FOUND OR upper(expected_verdict) <> 'FAIL' THEN
        RAISE EXCEPTION 'penalty proposal requires a locked Reviewer FAIL cell';
    END IF;
    IF NEW.scheduler_specialist_id <> expected_emp OR NEW.submission_date <> expected_date THEN
        RAISE EXCEPTION 'penalty proposal FieldSpecialist/date must match its locked review';
    END IF;
    IF NEW.state <> 'UNMAPPED' THEN
        SELECT scheduler_type_id, mapping_version, confirmed_at
          INTO mapped_type, mapped_version, mapped_confirmed
          FROM netra.penalty_mapping
         WHERE id=NEW.mapping_id AND cell=NEW.cell AND reason_code=NEW.reason_code
           AND effective_from <= NEW.submission_date
           AND (effective_to IS NULL OR effective_to >= NEW.submission_date);
        IF NOT FOUND OR mapped_confirmed IS NULL OR NEW.scheduler_type_id <> mapped_type
           OR NEW.mapping_version <> mapped_version OR NEW.confirmed_at <> mapped_confirmed THEN
            RAISE EXCEPTION 'penalty proposal requires a confirmed effective mapping record';
        END IF;
    END IF;
    IF NEW.state='SUCCEEDED' AND NOT EXISTS (
        SELECT 1 FROM netra.penalty_write w WHERE w.proposal_id=NEW.id AND w.state='SUCCEEDED'
    ) THEN
        RAISE EXCEPTION 'a successful proposal requires immutable successful write evidence';
    END IF;
    IF TG_OP='UPDATE' AND EXISTS (
        SELECT 1 FROM netra.penalty_write w WHERE w.proposal_id=OLD.id AND w.state='SUCCEEDED'
    ) AND (NEW.state <> 'SUCCEEDED' OR NEW.mapping_id IS DISTINCT FROM OLD.mapping_id
           OR NEW.scheduler_type_id IS DISTINCT FROM OLD.scheduler_type_id
           OR NEW.mapping_version IS DISTINCT FROM OLD.mapping_version) THEN
        RAISE EXCEPTION 'a proposal with successful write evidence is immutable';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER penalty_proposal_locked_fail_guard
BEFORE INSERT OR UPDATE ON netra.penalty_proposal
FOR EACH ROW EXECUTE FUNCTION netra.assert_penalty_proposal_locked_fail();

-- Every Scheduler POST attempt is immutable evidence. The route only reads this ledger.
CREATE TABLE IF NOT EXISTS netra.penalty_write (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    proposal_id         BIGINT NOT NULL REFERENCES netra.penalty_proposal(id) ON DELETE RESTRICT,
    attempt             INTEGER NOT NULL CHECK (attempt > 0),
    state               TEXT NOT NULL CHECK (state IN ('SUCCEEDED', 'FAILED', 'UNKNOWN',
                                                        'IDENTITY_DATE_MISMATCH',
                                                        'POST_VERIFY_MISMATCH')),
    remote_penalty_id   TEXT,
    precheck_detail     TEXT,
    error_detail        TEXT,
    started_at          TIMESTAMPTZ,
    finished_at         TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (proposal_id, attempt)
);
CREATE INDEX IF NOT EXISTS idx_penalty_write_proposal ON netra.penalty_write (proposal_id, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS one_successful_penalty_write_per_proposal
    ON netra.penalty_write (proposal_id) WHERE state='SUCCEEDED';

CREATE OR REPLACE FUNCTION netra.assert_penalty_write_confirmed()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(NEW.proposal_id);
    IF NOT EXISTS (
        SELECT 1 FROM netra.penalty_proposal p
        WHERE p.id=NEW.proposal_id AND p.state='POSTING' AND p.scheduler_type_id IS NOT NULL
          AND p.mapping_version IS NOT NULL AND p.confirmed_at IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'penalty write requires a confirmed mapped locked Reviewer FAIL proposal';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER penalty_write_confirmed_guard
BEFORE INSERT OR UPDATE ON netra.penalty_write
FOR EACH ROW EXECUTE FUNCTION netra.assert_penalty_write_confirmed();

CREATE OR REPLACE FUNCTION netra.assert_penalty_write_immutable()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'penalty write evidence is immutable; append a new attempt instead';
END $$;
CREATE TRIGGER penalty_write_immutable_guard
BEFORE UPDATE OR DELETE ON netra.penalty_write
FOR EACH ROW EXECUTE FUNCTION netra.assert_penalty_write_immutable();

-- A monthly measurement study. No foreign key connects R&R to penalty proposal/write tables.
CREATE TABLE IF NOT EXISTS netra.rnr_study (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    study_month         DATE NOT NULL UNIQUE,
    state               TEXT NOT NULL DEFAULT 'IN_PROGRESS'
                        CHECK (state IN ('IN_PROGRESS', 'LOCKED', 'INVALID')),
    invalid_reason      TEXT,
    revealed_at         TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS netra.rnr_case (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    study_id            BIGINT NOT NULL REFERENCES netra.rnr_study(id) ON DELETE CASCADE,
    submission_id       BIGINT NOT NULL REFERENCES netra.submission(id) ON DELETE RESTRICT,
    cohort              TEXT NOT NULL CHECK (cohort IN ('FULL_PASS', 'AGREEMENT', 'DISAGREEMENT')),
    reviewer_locked_at  TIMESTAMPTZ,
    reviewer_email      TEXT,
    adjudicator_locked_at TIMESTAMPTZ,
    adjudicator_email   TEXT,
    replacement_reason  TEXT,
    UNIQUE (study_id, submission_id),
    CHECK (reviewer_email IS NULL OR adjudicator_email IS NULL
           OR lower(reviewer_email) <> lower(adjudicator_email))
);
CREATE INDEX IF NOT EXISTS idx_rnr_case_study ON netra.rnr_case (study_id, cohort);

CREATE TABLE IF NOT EXISTS netra.rnr_mark (
    rnr_case_id         BIGINT NOT NULL REFERENCES netra.rnr_case(id) ON DELETE CASCADE,
    role                TEXT NOT NULL CHECK (role IN ('reviewer', 'adjudicator')),
    cell                TEXT NOT NULL,
    verdict             TEXT NOT NULL CHECK (verdict IN ('PASS', 'FAIL')),
    reason_code         TEXT,
    marked_by           TEXT NOT NULL,
    marked_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (rnr_case_id, role, cell)
);

-- A study can reveal only with the locked 33/33/34 PASS/FAIL-only evidence. Marks/cases become
-- immutable afterwards, so a rendered monthly result cannot shrink or change on refresh.
CREATE OR REPLACE FUNCTION netra.rnr_case_is_eligible(case_id BIGINT)
RETURNS BOOLEAN LANGUAGE plpgsql AS $$
DECLARE selected_cohort TEXT; selected_submission BIGINT;
BEGIN
    SELECT cohort, submission_id INTO selected_cohort, selected_submission
      FROM netra.rnr_case WHERE id=case_id;
    IF NOT FOUND OR (SELECT count(*) FROM netra.cell_result
                     WHERE submission_id=selected_submission AND verdict IN ('PASS','FAIL')) <> 8 THEN
        RETURN FALSE;
    END IF;
    IF selected_cohort='FULL_PASS' THEN
        RETURN NOT EXISTS (SELECT 1 FROM netra.cell_result
                           WHERE submission_id=selected_submission AND verdict <> 'PASS');
    END IF;
    -- One complete daily reviewer baseline is required. Do not assemble eight cells from
    -- partial or separate reviews before putting a case in an R&R disagreement cohort.
    IF selected_cohort='AGREEMENT' THEN
        RETURN EXISTS (
            SELECT 1 FROM netra.review_item ri JOIN netra.review rv ON rv.review_item_id=ri.id
            WHERE ri.submission_id=selected_submission
              AND EXISTS (SELECT 1 FROM netra.cell_result WHERE submission_id=selected_submission AND verdict='FAIL')
              AND NOT EXISTS (
                SELECT 1 FROM netra.cell_result n
                LEFT JOIN netra.review_cell rc ON rc.review_id=rv.id AND rc.cell=n.cell
                WHERE n.submission_id=selected_submission
                  AND (n.verdict NOT IN ('PASS','FAIL') OR rc.verdict IS NULL
                       OR rc.verdict NOT IN ('PASS','FAIL') OR n.verdict <> rc.verdict)
              )
        );
    END IF;
    RETURN EXISTS (
        SELECT 1 FROM netra.review_item ri JOIN netra.review rv ON rv.review_item_id=ri.id
        WHERE ri.submission_id=selected_submission
          AND EXISTS (SELECT 1 FROM netra.cell_result WHERE submission_id=selected_submission AND verdict='FAIL')
          AND EXISTS (
            SELECT 1 FROM netra.cell_result n
            JOIN netra.review_cell rc ON rc.review_id=rv.id AND rc.cell=n.cell
            WHERE n.submission_id=selected_submission AND n.verdict <> rc.verdict
          )
          AND NOT EXISTS (
            SELECT 1 FROM netra.cell_result n
            LEFT JOIN netra.review_cell rc ON rc.review_id=rv.id AND rc.cell=n.cell
            WHERE n.submission_id=selected_submission
              AND (n.verdict NOT IN ('PASS','FAIL') OR rc.verdict IS NULL
                   OR rc.verdict NOT IN ('PASS','FAIL'))
          )
    );
END $$;

CREATE OR REPLACE FUNCTION netra.assert_rnr_study_lock()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    -- Case/mark triggers take this same study lock, so the exact evidence seen here cannot
    -- be changed by a concurrent transaction after validation but before LOCKED commits.
    PERFORM pg_advisory_xact_lock(NEW.id);
    IF TG_OP='UPDATE' AND OLD.state='LOCKED' AND NEW.state <> 'LOCKED' THEN
        RAISE EXCEPTION 'a locked R&R study cannot be reopened in place';
    END IF;
    IF TG_OP='UPDATE' AND OLD.state='LOCKED' AND NEW.revealed_at IS DISTINCT FROM OLD.revealed_at THEN
        RAISE EXCEPTION 'a locked R&R reveal timestamp is immutable';
    END IF;
    IF NEW.state='LOCKED' AND (TG_OP='INSERT' OR OLD.state <> 'LOCKED') THEN
        IF NEW.revealed_at IS NULL THEN
            RAISE EXCEPTION 'locked R&R study requires revealed_at';
        END IF;
        IF (SELECT count(*) FROM netra.rnr_case WHERE study_id=NEW.id) <> 100
           OR (SELECT count(*) FROM netra.rnr_case WHERE study_id=NEW.id AND cohort='FULL_PASS') <> 33
           OR (SELECT count(*) FROM netra.rnr_case WHERE study_id=NEW.id AND cohort='AGREEMENT') <> 33
           OR (SELECT count(*) FROM netra.rnr_case WHERE study_id=NEW.id AND cohort='DISAGREEMENT') <> 34 THEN
            RAISE EXCEPTION 'locked R&R study requires exact 33/33/34 case quotas';
        END IF;
        IF EXISTS (
            SELECT 1 FROM netra.rnr_case c
            WHERE c.study_id=NEW.id
              AND (c.reviewer_locked_at IS NULL OR c.adjudicator_locked_at IS NULL
                   OR c.reviewer_email IS NULL OR c.adjudicator_email IS NULL
                   OR lower(c.reviewer_email)=lower(c.adjudicator_email)
                   OR (SELECT count(*) FROM netra.cell_result n
                       WHERE n.submission_id=c.submission_id AND n.verdict IN ('PASS','FAIL')) <> 8
                   OR (SELECT count(*) FROM netra.rnr_mark m
                       JOIN netra.cell_result n ON n.submission_id=c.submission_id AND n.cell=m.cell
                       WHERE m.rnr_case_id=c.id AND m.verdict IN ('PASS','FAIL')) <> 16
                   OR EXISTS (SELECT 1 FROM netra.rnr_mark m WHERE m.rnr_case_id=c.id
                              AND ((m.role='reviewer' AND lower(m.marked_by) <> lower(c.reviewer_email))
                                OR (m.role='adjudicator' AND lower(m.marked_by) <> lower(c.adjudicator_email))))
                   OR NOT netra.rnr_case_is_eligible(c.id))
        ) THEN
            RAISE EXCEPTION 'locked R&R study requires both roles and eight PASS/FAIL marks per role';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER rnr_study_lock_guard
BEFORE INSERT OR UPDATE ON netra.rnr_study
FOR EACH ROW EXECUTE FUNCTION netra.assert_rnr_study_lock();

CREATE OR REPLACE FUNCTION netra.assert_rnr_study_delete()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(OLD.id);
    IF OLD.state='LOCKED' THEN
        RAISE EXCEPTION 'a locked R&R study is immutable audit evidence and cannot be deleted';
    END IF;
    RETURN OLD;
END $$;
CREATE TRIGGER rnr_study_delete_guard
BEFORE DELETE ON netra.rnr_study
FOR EACH ROW EXECUTE FUNCTION netra.assert_rnr_study_delete();

CREATE OR REPLACE FUNCTION netra.assert_rnr_mutable()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE study BIGINT; expected_actor TEXT; selected_submission BIGINT;
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        RAISE EXCEPTION 'submitted R&R marks are immutable; corrections require an audited reopen';
    END IF;
    IF TG_OP='DELETE' THEN
        SELECT study_id INTO study FROM netra.rnr_case WHERE id=OLD.rnr_case_id;
    ELSE
        SELECT study_id INTO study FROM netra.rnr_case WHERE id=NEW.rnr_case_id;
    END IF;
    PERFORM pg_advisory_xact_lock(study);
    IF EXISTS (SELECT 1 FROM netra.rnr_study WHERE id=study AND state='LOCKED') THEN
        RAISE EXCEPTION 'marks in a locked R&R study are immutable';
    END IF;
    IF TG_OP <> 'DELETE' THEN
        SELECT c.submission_id,
               CASE NEW.role WHEN 'reviewer' THEN c.reviewer_email ELSE c.adjudicator_email END
          INTO selected_submission, expected_actor FROM netra.rnr_case c WHERE c.id=NEW.rnr_case_id;
        IF expected_actor IS NULL OR lower(NEW.marked_by) <> lower(expected_actor) THEN
            RAISE EXCEPTION 'R&R mark author must equal the locked role identity';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM netra.cell_result WHERE submission_id=selected_submission
                       AND cell=NEW.cell AND verdict IN ('PASS','FAIL')) THEN
            RAISE EXCEPTION 'R&R mark must target an eligible Netra PASS/FAIL field';
        END IF;
    END IF;
    IF TG_OP='DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER rnr_mark_mutable_guard
BEFORE INSERT OR UPDATE OR DELETE ON netra.rnr_mark
FOR EACH ROW EXECUTE FUNCTION netra.assert_rnr_mutable();

CREATE OR REPLACE FUNCTION netra.assert_rnr_case_mutable()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='UPDATE' AND NEW.study_id <> OLD.study_id THEN
        RAISE EXCEPTION 'an R&R case cannot move between studies';
    END IF;
    IF TG_OP='DELETE' THEN
        PERFORM pg_advisory_xact_lock(OLD.study_id);
        IF EXISTS (SELECT 1 FROM netra.rnr_study WHERE id=OLD.study_id AND state='LOCKED') THEN
            RAISE EXCEPTION 'cases in a locked R&R study are immutable';
        END IF;
    ELSE
        PERFORM pg_advisory_xact_lock(NEW.study_id);
        IF EXISTS (SELECT 1 FROM netra.rnr_study WHERE id=NEW.study_id AND state='LOCKED') THEN
            RAISE EXCEPTION 'cases in a locked R&R study are immutable';
        END IF;
    END IF;
    IF TG_OP='DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER rnr_case_mutable_guard
BEFORE INSERT OR UPDATE OR DELETE ON netra.rnr_case
FOR EACH ROW EXECUTE FUNCTION netra.assert_rnr_case_mutable();

-- Credit facts are source-labelled. An estimate cannot become verified by display code.
CREATE TABLE IF NOT EXISTS netra.credit_snapshot (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    captured_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_state        TEXT NOT NULL CHECK (source_state IN ('verified', 'estimated', 'stale', 'exhausted')),
    source_detail       TEXT NOT NULL,
    remaining_usd       NUMERIC(12,5),
    month_cost_usd      NUMERIC(12,5),
    daily_burn_usd      NUMERIC(12,5),
    model               TEXT,
    CHECK (remaining_usd IS NULL OR remaining_usd >= 0),
    CHECK (month_cost_usd IS NULL OR month_cost_usd >= 0),
    CHECK (daily_burn_usd IS NULL OR daily_burn_usd >= 0)
);
CREATE INDEX IF NOT EXISTS idx_credit_snapshot_captured ON netra.credit_snapshot (captured_at DESC);
