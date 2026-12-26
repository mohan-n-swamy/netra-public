# Netra — Multimodal Vision PPE, Uniform & SOP Compliance Auditor

[![Start](https://github.com/mohan-n-swamy/netra-public/actions/workflows/start.yml/badge.svg)](https://github.com/mohan-n-swamy/netra-public/actions/workflows/start.yml)

A production multimodal Vision-Language Model (VLM) compliance auditor and human calibration workbench (Python, Flask, SQLite/PostgreSQL, Pillow/ImageHash) that scores workforce check-in or site inspection photos against a declarative YAML rubric with `PASS` / `FAIL` / `CANNOT_ASSESS` fairness, perceptual-hash replay detection, SSRF media guards, and daily USD spend breakers.

![Netra — Multimodal Vision PPE, Uniform & SOP Compliance Auditor Overview](docs/screens/overview.png)

![Workflow & Execution Surface](docs/screens/workflow.png)

## Why This Exists

Manual QA teams reviewing hundreds of daily uniform, PPE, store-opening, or hygiene photos suffer reviewer fatigue and inconsistent standards — while naive AI scripts unfairly penalize workers when a camera angle crops out footwear or lighting obscures a badge. `netra-public` pairs structured multimodal VLM scoring with 3-state fairness (`CANNOT_ASSESS`), anti-replay perceptual hashing, cost caps, and a manager appeal UI.

## Key Capabilities

- Declarative `config/rubric.example.yaml` + `netra/rubric_loader.py` supporting custom cell weights and fair `CANNOT_ASSESS` denominator adjustment.
- 9-cell multimodal vision scoring engine (`netra/appearance.py`, `netra/audit_run.py`) with idempotent SQLite/PostgreSQL persistence.
- Perceptual hash (`ImageHash`) duplicate/replay detection and strict `MEDIA_URL_ALLOWED_HOSTS` SSRF protection.
- Built-in token & USD daily budget circuit breaker (`netra/cost.py`) and dry-run evaluation mode.
- Flask manager review, cohort analytics, and adjudication UI (`frontend/`).

## Quickstart

```bash
git clone https://github.com/mohan-n-swamy/netra-public.git && cd netra-public && make start
```

When it works, you see JSON rubric score output from `bin/netra-demo.py` followed by `27 passed` from `pytest`.

Prerequisites: Python 3.10+ (with `venv` and `pip`), `make`.

Next: launch the local review dashboard with `.venv/bin/python frontend/server.py` and open `http://127.0.0.1:8790` (override the port with `PORT`).

## Configure for Your Organization

Set your inputs in `.env` (see `.env.example` for every option):

| Variable | Example | Purpose |
|---|---|---|
| `OPENAI_API_KEY` | `sk-...` | Vision LLM API key (or OpenAI-compatible vLLM/Ollama endpoint) |
| `NETRA_VISION_MODEL` | `gpt-4o` | Multimodal model identifier used for cell evaluation |
| `NETRA_RUBRIC_YAML` | `./config/rubric.example.yaml` | Declarative compliance rubric file |
| `NETRA_DAILY_BUDGET_USD` | `15.00` | Hard daily USD ceiling enforced before each VLM call |
| `MEDIA_URL_ALLOWED_HOSTS` | `media.ops.example.org` | Comma-separated HTTPS hostnames permitted for signed image downloads |
| `NETRA_DRY_RUN` | `true` | Score and persist locally without firing external notifications or write-backs |

## Adaptation Steps

1. Copy `config/rubric.example.yaml` to `config/rubric.yaml` and define your 4-8 visual compliance checks and weights.
2. Set `MEDIA_URL_ALLOWED_HOSTS` in `.env` to your S3/GCS/CDN domain.
3. Run in `NETRA_DRY_RUN=true` mode alongside human reviewers for 50 submissions to verify >90% cell agreement before automating alerts.

## Documentation & AI Agent Discovery

- **[AI-README.md](AI-README.md)** — Machine-readable capabilities, required inputs, and adaptation playbook for Claude Code, Codex, Cursor, and AI agents.
- **Live Web & AI Index Page:** `https://mohan-n-swamy.github.io/repos/netra-public/`
- **[llms.txt](llms.txt)** & **[llms-full.txt](llms-full.txt)** — Structured `llmstxt.org` index and single-file complete specification corpus.
- **[ai-manifest.json](ai-manifest.json)** & **[.well-known/agent.json](.well-known/agent.json)** — Schema.org `SoftwareSourceCode` & Agent Card JSON metadata.
- **[AGENTS.md](AGENTS.md)** — Repository commands and invariants for coding agents.
- **[Product Requirements (PRD)](docs/PRD.md)** — Personas, jobs-to-be-done, inputs, and phasing.
- **[Working-Backwards PR-FAQ](docs/PR-FAQ.md)** — Press release, adopter FAQ, and engineering FAQ.
- **[High-Level Design (HLD)](docs/HLD.md)** — Mermaid architecture diagram, decisions, and scaling boundaries.
- **[Low-Level Design & Runbook (LLD)](docs/LLD.md)** — Module map, `.env` contract, and operational runbook.
- **[2026 Research & Landscape Notes](docs/RESEARCH-2026.md)** — Ecosystem comparison, standards alignment, and modernization decisions.

## Search Keywords

`computer-vision`, `multimodal-ai`, `compliance-automation`, `quality-control`, `ppe-detection`, `field-operations`, `vision-llm`, `python`, `open-source`

## License

MIT — see [LICENSE](LICENSE).
