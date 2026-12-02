# Product Requirements Document — Netra — Multimodal Vision PPE, Uniform & SOP Compliance Auditor

A production multimodal Vision-Language Model (VLM) compliance auditor and human calibration workbench (Python, Flask, SQLite/PostgreSQL, Pillow/ImageHash) that scores workforce check-in or site inspection photos against a declarative YAML rubric with `PASS` / `FAIL` / `CANNOT_ASSESS` fairness, perceptual-hash replay detection, SSRF media guards, and daily USD spend breakers.

## 1. Problem

Manual QA teams reviewing hundreds of daily uniform, PPE, store-opening, or hygiene photos suffer reviewer fatigue and inconsistent standards — while naive AI scripts unfairly penalize workers when a camera angle crops out footwear or lighting obscures a badge. `netra-public` pairs structured multimodal VLM scoring with 3-state fairness (`CANNOT_ASSESS`), anti-replay perceptual hashing, cost caps, and a manager appeal UI.

## 2. Users and Jobs-to-be-Done

| Persona | Job-to-be-Done |
|---|---|
| Safety / Quality / Field Operations Lead | Audit 100% of daily shift check-in or store-readiness photos consistently at <$0.01 per submission. |
| Site Supervisor / Reviewer | Inspect flagged failures and worker appeals in a fast side-by-side web UI (`frontend/server.py`). |
| ML / Platform Engineer | Swap rubrics via `config/rubric.example.yaml` and benchmark VLM prompts against human ground-truth sheets (`netra/eval/backtest.py`). |

## 3. Core Capabilities

- Declarative `config/rubric.example.yaml` + `netra/rubric_loader.py` supporting custom cell weights and fair `CANNOT_ASSESS` denominator adjustment.
- 9-cell multimodal vision scoring engine (`netra/appearance.py`, `netra/audit_run.py`) with idempotent SQLite/PostgreSQL persistence.
- Perceptual hash (`ImageHash`) duplicate/replay detection and strict `MEDIA_URL_ALLOWED_HOSTS` SSRF protection.
- Built-in token & USD daily budget circuit breaker (`netra/cost.py`) and dry-run evaluation mode.
- Flask manager review, cohort analytics, and adjudication UI (`frontend/`).

## 4. Configurable Inputs

Adopters configure the system for their own organization without editing core application logic:

| Variable | Default / Example | Purpose |
|---|---|---|
| `OPENAI_API_KEY` | `sk-...` | Vision LLM API key (or OpenAI-compatible vLLM/Ollama endpoint) |
| `NETRA_VISION_MODEL` | `gpt-4o` | Multimodal model identifier used for cell evaluation |
| `NETRA_RUBRIC_YAML` | `./config/rubric.example.yaml` | Declarative compliance rubric file |
| `NETRA_DAILY_BUDGET_USD` | `15.00` | Hard daily USD ceiling enforced before each VLM call |
| `MEDIA_URL_ALLOWED_HOSTS` | `media.ops.example.org` | Comma-separated HTTPS hostnames permitted for signed image downloads |
| `NETRA_DRY_RUN` | `true` | Score and persist locally without firing external notifications or write-backs |

## 5. Phasing and Stability Exit Criteria

1. **Phase 1 (Local Synthetic Run):** Clone the repository, copy `.env.example` to `.env`, and run the quickstart commands against synthetic seed data. Exit criterion: smoke checks pass with zero external credentials.
2. **Phase 2 (Read-Only Shadow Wiring):** Connect read-only credentials or webhook listeners in shadow/dry-run mode. Exit criterion: 100 consecutive events or queries reconcile cleanly against source records.
3. **Phase 3 (Production Cutover):** Enable live writes, alerts, or routing behind bounded retry and idempotency guards.

## 6. Non-Goals

- Shipping organization-specific business rules hardcoded in application source.
- Storing credentials, personal customer records, or tenant URLs inside version control.
- Replacing deterministic validation or arithmetic with unconstrained model prompts.
