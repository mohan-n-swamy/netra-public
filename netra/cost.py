"""GPT-4o cost accounting — single source of the per-submission dollar figure.

Rates (OpenAI GPT-4o, as of 2026-06-17, per 1M tokens):
  input (uncached)  $2.50    cached input  $1.25 (50% off)    output  $10.00

EXACT cost needs prompt/completion/cached token counts — captured on the live
VisionResult and (from migration 002) persisted per submission. For HISTORICAL
rows that predate the token columns, only vision_calls survived; use
`estimate_from_calls` and label the figure an estimate, never exact.
"""
from __future__ import annotations

_IN_PER_TOK = 2.50 / 1_000_000
_CACHED_PER_TOK = 1.25 / 1_000_000
_OUT_PER_TOK = 10.00 / 1_000_000


def exact_usd(prompt_tokens: int, completion_tokens: int, cached_tokens: int) -> float:
    """Exact GPT-4o cost. `prompt_tokens` is TOTAL input (incl. cached); the cached
    slice is billed at the discounted rate, the rest at full input rate."""
    cached = min(cached_tokens or 0, prompt_tokens or 0)
    uncached_in = (prompt_tokens or 0) - cached
    return round(uncached_in * _IN_PER_TOK
                 + cached * _CACHED_PER_TOK
                 + (completion_tokens or 0) * _OUT_PER_TOK, 6)


def estimate_from_calls(vision_calls: int, per_call_usd: float) -> float:
    """Approximate cost for historical rows that only stored vision_calls.
    per_call_usd = CONFIG.vision_call_cost_estimate_usd (~$0.02, one clean call)."""
    return round((vision_calls or 0) * per_call_usd, 6)


if __name__ == "__main__":  # one runnable check (lazy-not-negligent floor)
    # clean 1-call submission: ~7300 in (3300 cached) + 250 out
    c = exact_usd(7300, 250, 3300)
    assert 0.014 < c < 0.024, c  # ≈ $0.017–0.021 per CLAUDE.md
    assert exact_usd(0, 0, 0) == 0.0
    assert estimate_from_calls(2, 0.02) == 0.04
    print("cost.py OK", c)
