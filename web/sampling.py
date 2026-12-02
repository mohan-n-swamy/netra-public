"""Daily 4-bucket sampler + calibration math — PURE functions (no DB), so the
domain logic is unit-testable without Postgres.

Buckets (per the calibration design, Mohan 2026-06-26):
  control_pass     — 2%  random sample of all-PASS submissions  (false-negative check)
  sidelane_penalty — 100% of FAIL submissions                   (double-review penalties)
  indeterminate    — 100% of CANNOT_ASSESS submissions          (resolve the can't-calls)
  historical_drift — 1%  random sample of historical human-scored (drift detection)

The prospective appearance sample separately reuses control_pass for full blind
review selected independently of model outcomes; its helper is defined below.

Determinism: sampling uses a seeded hash of (emp_id|date) so a given day samples the
SAME cases on re-run — no Date.now()/random surprises, re-runnable (idempotent).
"""
from __future__ import annotations

import hashlib
from datetime import date

CONTROL_PASS_RATE = 0.02      # 2%
HISTORICAL_RATE = 0.01        # 1%
INDEPENDENT_REVIEW_START = "2026-10-16"
INDEPENDENT_REVIEW_RATE = 0.10
INDEPENDENT_REVIEW_SEED = "netra-independent-20261016-v1"


def _bucket_hash(key: str, seed: str) -> float:
    """Deterministic [0,1) from a key — stable across runs for the same seed (the date)."""
    h = hashlib.sha256(f"{seed}|{key}".encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


def independent_review_sample(emp_id: str, day: str) -> bool:
    """Prospective 10% employee-day sample, selected without any model answer.

    Freeze seed/rate/start for this experiment. Repeated days are not independent
    people; downstream validation splits and sample sizes must group employees.
    """
    if not emp_id or not day or date.fromisoformat(str(day)) < date.fromisoformat(INDEPENDENT_REVIEW_START):
        return False
    return _bucket_hash(f"{emp_id}|{day}", INDEPENDENT_REVIEW_SEED) < INDEPENDENT_REVIEW_RATE


def select_buckets(submissions: list[dict], historical: list[dict], seed: str) -> list[dict]:
    """submissions: [{emp_id, sub_date, overall_status}] for the day.
    historical:  [{emp_id, sub_date}] human-scored pool.
    seed: the day string (deterministic sampling).
    Returns [{emp_id, sub_date, bucket}] — each submission in at most one bucket.
    """
    out = []
    for s in submissions:
        key = f"{s['emp_id']}|{s['sub_date']}"
        st = (s.get("overall_status") or "").upper()
        if st == "FAIL":
            out.append({**s, "bucket": "sidelane_penalty"})
        elif st == "CANNOT_ASSESS":
            out.append({**s, "bucket": "indeterminate"})
        elif st == "PASS":
            if _bucket_hash(key, seed) < CONTROL_PASS_RATE:
                out.append({**s, "bucket": "control_pass"})
        # PASS not sampled → not reviewed
    for h in historical:
        key = f"{h['emp_id']}|{h['sub_date']}"
        if _bucket_hash(key, seed + ":hist") < HISTORICAL_RATE:
            out.append({**h, "bucket": "historical_drift"})
    return out


def agreement(reviewer_cells: list[dict], netra_cells: list[dict]) -> dict:
    """reviewer_cells/netra_cells: [{key(emp,date,cell), verdict}].
    Returns {agree, total, pct} over cells present in BOTH. CANNOT_ASSESS on either
    side counts as a cell that was scored — agreement is exact-verdict-match.
    """
    nmap = {c["key"]: (c["verdict"] or "").upper() for c in netra_cells}
    agree = total = 0
    for rc in reviewer_cells:
        k = rc["key"]
        if k not in nmap:
            continue
        total += 1
        if (rc["verdict"] or "").upper() == nmap[k]:
            agree += 1
    return {"agree": agree, "total": total, "pct": round(100 * agree / total, 1) if total else None}


def daily_calibration(reviewed: list[dict]) -> dict:
    """reviewed: per-cell rows [{bucket, cell, netra, reviewer, human}] for the day.
    Computes the recorded daily metrics. netra/reviewer/human are verdict strings.
    """
    def eq(a, b):
        return a is not None and b is not None and a.upper() == b.upper()

    rv = [r for r in reviewed]
    total = len(rv)
    agree = sum(1 for r in rv if eq(r.get("netra"), r.get("reviewer")))
    side = [r for r in rv if r["bucket"] == "sidelane_penalty"]
    side_agree = sum(1 for r in side if eq(r.get("netra"), r.get("reviewer")))
    # false negative: control-pass cells where Netra said PASS but reviewer said FAIL
    ctrl = [r for r in rv if r["bucket"] == "control_pass"]
    fn = sum(1 for r in ctrl if (r.get("netra") or "").upper() == "PASS" and (r.get("reviewer") or "").upper() == "FAIL")
    # drift: historical cells where reviewer != old human label
    hist = [r for r in rv if r["bucket"] == "historical_drift" and r.get("human")]
    drift = sum(1 for r in hist if not eq(r.get("reviewer"), r.get("human")))
    return {
        "reviewed_count": total,
        "agreement_pct": round(100 * agree / total, 1) if total else None,
        "sidelane_count": len(side),
        "sidelane_agreement": round(100 * side_agree / len(side), 1) if side else None,
        "false_negative_pct": round(100 * fn / len(ctrl), 1) if ctrl else None,
        "drift_pct": round(100 * drift / len(hist), 1) if hist else None,
    }


if __name__ == "__main__":  # one-runnable check — verifies the bucket math + determinism
    subs = ([{"emp_id": f"e{i}", "sub_date": "2026-06-26", "overall_status": "PASS"} for i in range(1000)]
            + [{"emp_id": f"f{i}", "sub_date": "2026-06-26", "overall_status": "FAIL"} for i in range(20)]
            + [{"emp_id": f"c{i}", "sub_date": "2026-06-26", "overall_status": "CANNOT_ASSESS"} for i in range(10)])
    hist = [{"emp_id": f"h{i}", "sub_date": "2026-05-01"} for i in range(500)]
    r1 = select_buckets(subs, hist, "2026-06-26")
    r2 = select_buckets(subs, hist, "2026-06-26")
    assert r1 == r2, "sampling must be deterministic for a given day"
    by = {}
    for x in r1:
        by[x["bucket"]] = by.get(x["bucket"], 0) + 1
    assert by["sidelane_penalty"] == 20, f"all FAILs sidelaned, got {by.get('sidelane_penalty')}"
    assert by["indeterminate"] == 10, "all CANNOT_ASSESS sidelaned"
    assert 5 <= by.get("control_pass", 0) <= 40, f"~2% of 1000 PASS ≈ 20, got {by.get('control_pass')}"
    assert 1 <= by.get("historical_drift", 0) <= 12, f"~1% of 500 ≈ 5, got {by.get('historical_drift')}"
    # agreement
    a = agreement([{"key": "k1", "verdict": "PASS"}, {"key": "k2", "verdict": "FAIL"}],
                  [{"key": "k1", "verdict": "PASS"}, {"key": "k2", "verdict": "PASS"}])
    assert a == {"agree": 1, "total": 2, "pct": 50.0}, a
    print(f"sampling.py OK — buckets {by}; agreement {a['pct']}%")
