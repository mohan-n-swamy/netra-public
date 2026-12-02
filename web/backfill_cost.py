"""Backfill submission.cost_usd for historical rows, then recompute daily_calibration.

Pre-migration-002 the scorer wrote cost_usd=0.0 and never stored prompt/completion
tokens, so EXACT recompute is impossible for the past. This estimates each historical
row's cost as vision_calls × CONFIG.vision_call_cost_estimate_usd (~$0.02, one clean
call) — an ESTIMATE, not exact (labelled as such). Only rows with cost_usd = 0 AND
prompt_tokens = 0 (never token-stamped) are touched; token-stamped rows keep their
exact cost. Then re-runs web.calibrate for every affected date so the dashboard's
cost chart + agreement cards pick up the corrected figures.

  NETRA_DATABASE_URL=... python -m web.backfill_cost            # apply
  NETRA_DATABASE_URL=... python -m web.backfill_cost --dry-run  # preview only
"""
from __future__ import annotations

import sys

from netra.config import CONFIG
from netra.cost import estimate_from_calls


def run(dry_run: bool = False) -> dict:
    from web.db import conn
    per_call = CONFIG.vision_call_cost_estimate_usd
    with conn() as c:
        # historical, never-token-stamped rows still reading $0 despite real spend
        rows = c.execute(
            """SELECT id, sub_date, vision_calls FROM netra.submission
               WHERE cost_usd = 0 AND prompt_tokens = 0 AND vision_calls > 0"""
        ).fetchall()
        dates = sorted({str(r["sub_date"]) for r in rows})
        total = 0.0
        for r in rows:
            est = estimate_from_calls(r["vision_calls"], per_call)
            total += est
            if not dry_run:
                c.execute("UPDATE netra.submission SET cost_usd = %s WHERE id = %s", (est, r["id"]))
        # dry-run issues no UPDATEs, so the clean commit persists nothing.
    result = {"rows": len(rows), "dates": dates,
              "estimated_total_usd": round(total, 4), "per_call_usd": per_call,
              "dry_run": dry_run, "basis": "ESTIMATE (vision_calls × per_call); exact impossible pre-002"}
    # recompute calibration per affected date so the dashboard reflects the backfill
    if not dry_run and dates:
        from web.calibrate import run as calibrate
        result["recalibrated"] = [calibrate(d)["cal_date"] for d in dates]
    return result


def main() -> int:
    dry = "--dry-run" in sys.argv[1:]
    import json
    print(json.dumps(run(dry_run=dry), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
