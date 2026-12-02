-- Reviewer observations and product feedback are separate from scored verdicts.
CREATE TABLE netra.grooming_issue (
    code TEXT PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]{1,63}$'),
    label TEXT NOT NULL CHECK (length(btrim(label)) BETWEEN 1 AND 160),
    active BOOLEAN NOT NULL DEFAULT true,
    created_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO netra.grooming_issue(code,label,created_by) VALUES
    ('socks_missing','Socks missing','initial taxonomy'),
    ('socks_dirty','Socks dirty','initial taxonomy'),
    ('facial_debris','Visible dirt or food debris on face / facial hair','initial taxonomy'),
    ('hair_unkempt','Hair visibly uncombed / untidy','initial taxonomy');
CREATE TABLE netra.review_observation (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    review_item_id BIGINT NOT NULL REFERENCES netra.review_item(id),
    issue_code TEXT NOT NULL REFERENCES netra.grooming_issue(code),
    issue_label TEXT NOT NULL,
    author TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(review_item_id,issue_code,author)
);
CREATE TABLE netra.review_comment (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    review_item_id BIGINT NOT NULL REFERENCES netra.review_item(id),
    body TEXT NOT NULL CHECK(length(btrim(body)) BETWEEN 1 AND 2000),
    author TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    request_id UUID NOT NULL,
    UNIQUE(author,request_id)
);
CREATE INDEX ON netra.review_comment(review_item_id,created_at);
CREATE INDEX ON netra.review_observation(issue_code,review_item_id);
