# High-Level Design (HLD) — Netra — Multimodal Vision PPE, Uniform & SOP Compliance Auditor

A production multimodal Vision-Language Model (VLM) compliance auditor and human calibration workbench (Python, Flask, SQLite/PostgreSQL, Pillow/ImageHash) that scores workforce check-in or site inspection photos against a declarative YAML rubric with `PASS` / `FAIL` / `CANNOT_ASSESS` fairness, perceptual-hash replay detection, SSRF media guards, and daily USD spend breakers.

## 1. System Topology

```mermaid
flowchart LR
    Photos["Shift / Site Photos"] --> Guard["SSRF Host Allowlist + pHash Check"]
    Guard --> Budget["Daily USD Spend Breaker"]
    Budget --> VLM["Multimodal VLM Scorer"]
    Rubric["config/rubric.example.yaml"] --> VLM
    VLM -->|"PASS / FAIL / CANNOT_ASSESS"| DB["SQLite / PostgreSQL Audit Store"]
    DB --> UI["Flask Review & Calibration UI"]
```

## 2. Architectural Decisions and Rejected Alternatives

| Decision | Why It Holds | Rejected Alternative |
|---|---|---|
| Three-state `PASS` / `FAIL` / `CANNOT_ASSESS` verdicts | Prevents cropped or dim photos from generating false-positive worker penalties; tracks `CANNOT_ASSESS` separately for camera coaching. | Binary pass/fail forcing guesses on occluded items |
| Declarative YAML rubric + fixed JSON output contract | Lets warehouses (hard hat/vest/boots), kitchens (hairnet/gloves/apron), and field fleets share the exact same scorer and UI. | Rewriting prompts and DB columns per industry |
| Pre-request USD spend breaker (`netra/cost.py`) | Caps worst-case daily API spend deterministically even during retry storms or batch backfills. | Relying solely on monthly cloud billing alerts |

## 3. Data Flow and Failure Boundaries

1. **Configuration Boundary:** Startup validates `.env` variables and declarative config schemas before accepting traffic or running scheduled jobs.
2. **Adapter Boundary:** External services (databases, chat channels, HRMS, warehouses, or LLM providers) sit behind explicit adapter modules so failures stay isolated and testable with local mocks.
3. **Observability and Audit:** State transitions and job executions emit structured logs and deterministic status records rather than mutating state silently.

## 4. Scaling Notes

- **1x to 10x load:** Single-node Docker Compose or process supervisor handles standard team workloads with indexed database queries and bounded worker concurrency.
- **First bottleneck at 10x+:** High-frequency webhook or batch ingestion queues; mitigate by separating the stateless HTTP receiver from background worker processes sharing Redis or PostgreSQL locks.
