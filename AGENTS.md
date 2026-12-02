# AGENTS.md — Netra — Multimodal Vision PPE, Uniform & SOP Compliance Auditor

Read this file first before modifying `netra-public`.

## Purpose

A production multimodal Vision-Language Model (VLM) compliance auditor and human calibration workbench (Python, Flask, SQLite/PostgreSQL, Pillow/ImageHash) that scores workforce check-in or site inspection photos against a declarative YAML rubric with `PASS` / `FAIL` / `CANNOT_ASSESS` fairness, perceptual-hash replay detection, SSRF media guards, and daily USD spend breakers.

## Commands

```bash
python3 bin/netra-demo.py               # run zero-credential declarative rubric & fair-score demo
pytest -q tests/
python3 frontend/server.py              # launch local review & cohort dashboard
```

## Module Map

  - `config/rubric.example.yaml & netra/rubric_loader.py`: Declarative cell definitions, weights, and `CANNOT_ASSESS`-aware score calculator
  - `netra/config.py & netra/appearance.py`: Submission contract, SSRF host allowlist, and structured multimodal prompt builder
  - `netra/cost.py & netra/database.py`: Per-run token/USD accounting breaker and idempotent audit storage
  - `netra/eval/backtest.py`: Offline prompt accuracy backtester against human-labeled adjudication sets
  - `frontend/server.py`: Flask web workbench for focused failure review, exceptions, and cohort trends
  - `bin/netra-demo.py & tests/`: Zero-credential CLI demo and automated unit tests

## Invariants

1. Keep all organization names, credentials, domains, and thresholds in `.env` or external config files. Never hardcode company names, host IPs, or secrets in source files.
2. Deterministic business logic belongs in code and lookup tables, not inside LLM prompts.
3. Update `docs/HLD.md`, `docs/LLD.md`, and `.env.example` in the same commit whenever an interface or environment variable changes.
4. Run the repository smoke check and secret scan before opening a pull request.
