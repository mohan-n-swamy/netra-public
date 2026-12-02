"""Live V-gate: prove the rubric prefix actually HITS OpenAI's cache.

The whole ~50% input-token saving rests on one claim: the static rubric prefix
(~2,800 tok) is byte-identical every call, so OpenAI auto-caches it and bills the
cached portion at 50%. The fingerprint test proves the prefix doesn't DRIFT; this
proves the cache actually FIRES — `usage.prompt_tokens_details.cached_tokens > 0`
on a follow-up call.

Run on a host with OPENAI_API_KEY set (the VPS). Needs 2 real submissions' images
(or it pulls today's first attendance submission via the API if a scheduler token
is present). Costs ~2 vision calls (~$0.04). Prints PASS/FAIL.

    .venv/bin/python -m netra.verify_cache --full a.jpg --nails b.jpg
    # or, with a scheduler token in env, pull live images for city_id 7:
    SCHED_TOKEN=eyJ... .venv/bin/python -m netra.verify_cache --city-id 7 --date 2026-06-23
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile

from netra.vision_checker import VisionChecker


def _pull_live_images(city_id: int, date: str, token: str) -> tuple[str, str]:
    from netra.scheduler_client import SchedulerClient

    client = SchedulerClient(token)
    subs = [s for s in client.fetch_attendance(city_id=city_id, date=date)
            if s.full_body_url and s.nails_url]
    if len(subs) < 2:
        sys.exit(f"need ≥2 submissions with both pics; got {len(subs)}")
    d = tempfile.mkdtemp()
    pairs = []
    for i, s in enumerate(subs[:2]):
        f = client.download_doc(s.full_body_url, os.path.join(d, f"full{i}.jpg"))
        n = client.download_doc(s.nails_url, os.path.join(d, f"nails{i}.jpg"))
        pairs.append((f, n))
    return pairs  # type: ignore[return-value]


def main() -> int:
    ap = argparse.ArgumentParser(description="Prove the rubric prefix cache hits")
    ap.add_argument("--full", help="full-body image path (call 1)")
    ap.add_argument("--nails", help="nails image path (call 1)")
    ap.add_argument("--full2", help="full-body image path (call 2; defaults to --full)")
    ap.add_argument("--nails2", help="nails image path (call 2; defaults to --nails)")
    ap.add_argument("--city-id", type=int, help="pull live images instead (needs SCHED_TOKEN)")
    ap.add_argument("--date", help="date for --city-id pull (YYYY-MM-DD)")
    args = ap.parse_args()

    from netra.config import CONFIG
    try:
        CONFIG.openai_key()  # resolves OPENAI_API_KEY or OPENAI_API_KEY_FILE
    except Exception:
        sys.exit("No OpenAI key (OPENAI_API_KEY / OPENAI_API_KEY_FILE) — run on the VPS.")

    if args.city_id:
        token = os.environ.get("SCHED_TOKEN")
        if not token or not args.date:
            sys.exit("--city-id needs SCHED_TOKEN env + --date")
        (f1, n1), (f2, n2) = _pull_live_images(args.city_id, args.date, token)
    else:
        if not (args.full and args.nails):
            sys.exit("provide --full and --nails (or --city-id + --date)")
        f1, n1 = args.full, args.nails
        f2, n2 = args.full2 or args.full, args.nails2 or args.nails

    # Disable the breaker for this probe (set no cap) so it never blocks the V-gate.
    from netra.spend_quota import SpendBreaker
    checker = VisionChecker(breaker=SpendBreaker("/tmp/_verify_cache.db", None, None))

    r1 = checker.score(f1, n1)
    r2 = checker.score(f2, n2)
    print(f"call 1: cached_tokens={r1.cached_tokens}")
    print(f"call 2: cached_tokens={r2.cached_tokens}")

    # The 2nd call must show a cached prefix. (The 1st may already hit if the
    # prefix was warmed by a prior run, so we assert on the 2nd to be safe.)
    if r2.cached_tokens > 0:
        print(f"PASS · prefix cache HIT — {r2.cached_tokens} cached input tokens on call 2 "
              f"(billed at 50%).")
        return 0
    print("FAIL · cached_tokens=0 on call 2 — the prefix is NOT hitting OpenAI's cache. "
          "Check: system message first? prefix byte-identical? ≥1024 tokens?")
    return 1


if __name__ == "__main__":
    sys.exit(main())
