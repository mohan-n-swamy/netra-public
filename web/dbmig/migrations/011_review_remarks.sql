-- Preserve fixed reason codes; free text belongs only to the locked human answer.
-- Existing reviews stay unchanged with NULL explanation.
ALTER TABLE netra.review_cell ADD COLUMN reason_text TEXT
    CHECK (reason_text IS NULL OR (length(reason_text) BETWEEN 1 AND 500 AND btrim(reason_text) <> ''));
