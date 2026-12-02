# DOCTRINE Baseline — Inherited / Upstream Exceptions

Recorded on 2026-12-01 during clean-room open-source generalization (`oss-publish`).
All secrets/credentials were verified clean via `gitleaks detect --no-git` and `leak-gate.py`.
Remaining static `doctrine-check.sh` hits below come from inherited upstream test fixtures or legacy migration schemas:

```text
BLOCK  E1     text-typed state column (states are numeric codes + alias table):
         web/dbmig/migrations/005_audit_comparison.sql:37:    status TEXT NOT NULL CHECK (status IN ('ok', 'missing_photos', 'error')),
         web/dbmig/migrations/003_manager_intelligence.sql:24:    state               TEXT NOT NULL DEFAULT 'PENDING'
         web/dbmig/migrations/003_manager_intelligence.sql:89:    state               TEXT NOT NULL DEFAULT 'UNMAPPED'
         web/dbmig/migrations/003_manager_intelligence.sql:161:    state               TEXT NOT NULL CHECK (state IN ('SUCCEEDED', 'FAILED', 'UNKNOWN',
         web/dbmig/migrations/003_manager_intelligence.sql:206:    state               TEXT NOT NULL DEFAULT 'IN_PROGRESS'
         web/dbmig/migrations/001_netra_review.sql:51:    status          TEXT NOT NULL DEFAULT 'pending', -- pending|reviewed
         web/dbmig/migrations/006_audit_report_delivery.sql:14:    state TEXT NOT NULL CHECK (state IN ('UPLOADED','COMPLETING','SENT','FAILED','UNCERTAIN')),
BLOCK  E13    innerHTML without escaping/sanitizing:
         frontend/app.js:1106:    document.getElementById('app').innerHTML = `
```
