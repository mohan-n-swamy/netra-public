# Low-Level Design (LLD) & Operations Runbook — Netra — Multimodal Vision PPE, Uniform & SOP Compliance Auditor

This document defines the module responsibilities, environment contract, and operational procedures for `netra-public`.

## 1. Module and File Inventory

| Path | Responsibility |
|---|---|
| `config/rubric.example.yaml & netra/rubric_loader.py` | Declarative cell definitions, weights, and `CANNOT_ASSESS`-aware score calculator |
| `netra/config.py & netra/appearance.py` | Submission contract, SSRF host allowlist, and structured multimodal prompt builder |
| `netra/cost.py & netra/database.py` | Per-run token/USD accounting breaker and idempotent audit storage |
| `netra/eval/backtest.py` | Offline prompt accuracy backtester against human-labeled adjudication sets |
| `frontend/server.py` | Flask web workbench for focused failure review, exceptions, and cohort trends |
| `bin/netra-demo.py & tests/` | Zero-credential CLI demo and automated unit tests |

## 2. Environment Variable Contract

| Variable | Default / Example | Required | Description |
|---|---|---|---|
| `OPENAI_API_KEY` | `sk-...` | Yes | Vision LLM API key (or OpenAI-compatible vLLM/Ollama endpoint) |
| `NETRA_VISION_MODEL` | `gpt-4o` | Yes | Multimodal model identifier used for cell evaluation |
| `NETRA_RUBRIC_YAML` | `./config/rubric.example.yaml` | Yes | Declarative compliance rubric file |
| `NETRA_DAILY_BUDGET_USD` | `15.00` | Yes | Hard daily USD ceiling enforced before each VLM call |
| `MEDIA_URL_ALLOWED_HOSTS` | `media.ops.example.org` | Yes | Comma-separated HTTPS hostnames permitted for signed image downloads |
| `NETRA_DRY_RUN` | `true` | Yes | Score and persist locally without firing external notifications or write-backs |

## 3. Extension Recipe

1. Copy `config/rubric.example.yaml` to `config/rubric.yaml` and define your 4-8 visual compliance checks and weights.
2. Set `MEDIA_URL_ALLOWED_HOSTS` in `.env` to your S3/GCS/CDN domain.
3. Run in `NETRA_DRY_RUN=true` mode alongside human reviewers for 50 submissions to verify >90% cell agreement before automating alerts.

## 4. Operations Runbook

### 1. Run offline rubric & cost-guard unit tests

```bash
pytest -q tests/
```

### 2. Execute dry-run audit batch without downstream side effects

```bash
NETRA_DRY_RUN=true python3 -m netra.audit_run
```

### 3. Backtest rubric changes against labeled fixture set

```bash
python3 -m netra.eval.backtest
```
