"""Penalty-based accuracy eval — Netra vs human, the >=98% gate (home cohort).

Ground truth = scheduler grooming penalties (penalty_client). For each
(FieldSpecialist, date): a grooming penalty of type T = human FAIL on cell T; no penalty
= human PASS. Compare to Netra's stored cell verdicts → per-cell + overall
agreement, with a coverage guard (98% on 3 compared rows is not success).

This NEVER asserts the gate — it MEASURES and prints, per the project rule. A
human reads the verdict.

Run on a host with the scheduler token in the store + Netra results already in
the DB for the dates (run the audit first, or use scored days):

    .venv/bin/python -m netra.penalty_eval --city-id 7 --dates 2026-06-21,2026-06-22,2026-06-23
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict

import requests

from netra.config import CONFIG, VISION_CELLS
from netra.database import connect
from netra.penalty_client import PenaltyClient
from netra.token_store import TokenStore

GOAL_PCT = 98.0
MIN_COVERAGE_PCT = 95.0

# Cells the penalty system can express a human verdict on. (uploaded is sheet/
# attendance-derived, not penalized; shoe_polished has no distinct penalty type.)
_COMPARABLE_CELLS = [c for c in VISION_CELLS if c in {
    "nail_trimmed", "hair_groomed", "clean_shave", "neat_uf",
    "uf_ironed", "jewellery", "shoes_type",
}]


def _roster(token: str, city_id: int, date: str) -> dict[str, str]:
    """scheduler id -> emp_id, for joining penalties(id) to Netra results(emp_id)."""
    r = requests.get(
        f"{CONFIG.scheduler_api_base}/api/v1/task/dashboard/attendance",
        params={"city_id": city_id, "start_date": date, "end_date": date, "att_type": 1},
        headers={"Authorization": f"Bearer {token}",
                 "Origin": "https://scheduler.ops.example.org",
                 "Referer": "https://scheduler.ops.example.org/"},
        timeout=30,
    )
    r.raise_for_status()
    return {str(v["id"]): str(v["emp_id"]) for v in r.json().values()}


def _netra_cells(db_path: str, emp_id: str, date: str) -> dict | None:
    """Netra's stored cell verdicts for (emp_id, date), or None if not scored."""
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT cells_json, overall_status FROM compliance_results "
            "WHERE employee_id=? AND submission_date=?",
            (emp_id, date),
        ).fetchone()
    if not row:
        return None
    return json.loads(row["cells_json"])


def evaluate(token: str, city_id: int, dates: list[str], db_path: str) -> dict:
    pc = PenaltyClient(token)

    # match counts per cell: agree / disagree, plus coverage
    cell_agree = defaultdict(int)
    cell_total = defaultdict(int)
    compared_rows = 0
    netra_missing = 0
    human_cannot = 0
    per_day = {}

    for date in dates:
        id_to_emp = _roster(token, city_id, date)
        sched_ids = list(id_to_emp.keys())
        verdicts = pc.verdicts_for_range(sched_ids, date, date)

        day_agree = day_total = 0
        for sid, emp_id in id_to_emp.items():
            human = verdicts.get((sid, date))
            netra = _netra_cells(db_path, emp_id, date)
            if netra is None:
                netra_missing += 1
                continue
            if human and human.cannot_assess:
                human_cannot += 1
                continue
            human_fails = human.failed_cells if human else set()
            compared_rows += 1
            for cell in _COMPARABLE_CELLS:
                nv = netra.get(cell)
                if nv == "CANNOT_ASSESS" or nv is None:
                    continue  # not a confident Netra verdict — excluded from agreement
                human_verdict = "FAIL" if cell in human_fails else "PASS"
                cell_total[cell] += 1
                day_total += 1
                if nv == human_verdict:
                    cell_agree[cell] += 1
                    day_agree += 1
        per_day[date] = (day_agree, day_total)

    total_compared = sum(cell_total.values())
    total_agree = sum(cell_agree.values())
    overall = 100.0 * total_agree / total_compared if total_compared else 0.0
    return {
        "overall_agreement_pct": round(overall, 2),
        "total_cell_comparisons": total_compared,
        "compared_rows": compared_rows,
        "netra_missing": netra_missing,
        "human_cannot_assess": human_cannot,
        "per_cell": {c: round(100.0 * cell_agree[c] / cell_total[c], 1)
                     for c in _COMPARABLE_CELLS if cell_total[c]},
        "per_day": {d: (round(100.0 * a / t, 1) if t else None, t) for d, (a, t) in per_day.items()},
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Penalty-based >=98% accuracy eval")
    ap.add_argument("--dates", required=True, help="comma-separated YYYY-MM-DD (>=3 for the gate)")
    ap.add_argument("--city-id", type=int, default=7)
    args = ap.parse_args()
    dates = [d.strip() for d in args.dates.split(",") if d.strip()]

    try:
        token = TokenStore(CONFIG.scheduler_token_path).get_token()
    except Exception as e:
        sys.exit(f"no scheduler token: {e}")

    r = evaluate(token, args.city_id, dates, CONFIG.database_path)
    print(json.dumps(r, indent=2))
    print("=" * 60)
    cov_ok = r["compared_rows"] >= 10
    met = r["overall_agreement_pct"] >= GOAL_PCT and cov_ok and len(dates) >= 3
    print(f"{len(dates)}-day penalty eval: {r['overall_agreement_pct']}% agreement "
          f"over {r['total_cell_comparisons']} cell-comparisons ({r['compared_rows']} rows) "
          f"· goal {GOAL_PCT}% · {'GATE MET' if met else 'GATE NOT MET'}")
    if r["netra_missing"]:
        print(f"  note: {r['netra_missing']} FieldSpecialist had no Netra score (run the audit for these dates first)")
    return 0 if met else 2


if __name__ == "__main__":
    sys.exit(main())
