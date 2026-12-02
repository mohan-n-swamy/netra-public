-- 0100 preserves existing independent reviews; 0101 stores only guided attention checks.
ALTER TABLE netra.review ADD COLUMN review_mode SMALLINT NOT NULL DEFAULT 100
    CHECK (review_mode IN (100, 101));
