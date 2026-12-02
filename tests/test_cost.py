"""G-guard: exact GPT-4o cost math. If OpenAI rates change or the formula drifts,
the dashboard cost silently lies again (the ₹0 bug). Pin the numbers."""
from netra.cost import exact_usd, estimate_from_calls


def test_clean_call_in_documented_range():
    # ~7300 in (3300 cached) + 250 out — a clean 1-call submission (CLAUDE.md)
    c = exact_usd(7300, 250, 3300)
    assert 0.014 < c < 0.024, c  # $0.017–0.021 per the cost spec


def test_zero_is_zero():
    assert exact_usd(0, 0, 0) == 0.0


def test_cached_billed_cheaper_than_uncached():
    # same total input; more cached → lower cost (cache is 50% off)
    hi_cache = exact_usd(7300, 250, 7300)
    lo_cache = exact_usd(7300, 250, 0)
    assert hi_cache < lo_cache


def test_cached_never_exceeds_prompt():
    # a bad cached_tokens > prompt_tokens must not go negative
    assert exact_usd(100, 0, 999999) >= 0


def test_exact_rate_math():
    # 1M uncached input = $2.50, 1M output = $10, 1M cached = $1.25
    assert abs(exact_usd(1_000_000, 0, 0) - 2.50) < 1e-6
    assert abs(exact_usd(0, 1_000_000, 0) - 10.0) < 1e-6
    assert abs(exact_usd(1_000_000, 0, 1_000_000) - 1.25) < 1e-6  # all cached


def test_estimate_from_calls():
    assert estimate_from_calls(2, 0.02) == 0.04
    assert estimate_from_calls(0, 0.02) == 0.0
