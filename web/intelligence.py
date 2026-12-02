"""Pure Manager Intelligence calculations.

This module intentionally accepts row-shaped mappings, not a database connection or request. It
keeps reporting grain explicit and makes invalid upstream counters visible rather than rounding
them into a plausible dashboard number.
"""
from __future__ import annotations

from collections import Counter
from typing import Mapping, Sequence


PASS_FAIL = {"PASS", "FAIL"}
CALIBRATION_VERDICTS = PASS_FAIL | {"CANNOT_ASSESS"}
OUTCOME_KEYS = ("all_agree", "humans_agree_netra_differs", "humans_differ_netra_reviewer",
                "humans_differ_netra_adjudicator", "all_differ")
FIELD_LABELS = {
    "nail_trimmed": "Nails trimmed", "hair_groomed": "Hair groomed",
    "clean_shave": "Clean shave", "neat_uf": "Uniform neat", "uf_ironed": "Uniform ironed",
    "jewellery": "Jewellery", "shoes_type": "Shoe type", "shoe_polished": "Shoes polished",
}


def percent(numerator: int, denominator: int) -> float | None:
    """One-decimal percentage, or None when no eligible denominator exists."""
    if denominator <= 0:
        return None
    return round(100 * numerator / denominator, 1)


def run_reconciliation(row: Mapping[str, int]) -> dict[str, bool]:
    """Check the two PRD counter equations without changing any source counts."""
    returned = int(row.get("source_returned", 0))
    new = int(row.get("new_cases", 0))
    known = int(row.get("already_known", 0))
    rejected = int(row.get("source_rejected", 0))
    outcomes = sum(int(row.get(key, 0)) for key in
                   ("scored_pass", "scored_fail", "true_indeterminate", "deferred", "processing_failed"))
    return {"source": returned == new + known + rejected, "new": new == outcomes}


def proposal_view(row: Mapping[str, object]) -> dict[str, object]:
    """Return a safe ledger row: unconfirmed mapping is never a Scheduler type."""
    confirmed = row.get("confirmed_at") is not None and row.get("scheduler_type_id") is not None
    if not confirmed:
        return {**row, "state": "UNMAPPED", "scheduler_type_id": None,
                "mapping_label": "UNCONFIRMED", "write_state": "INTEGRITY_BLOCKED"}
    return {**row, "mapping_label": str(row.get("scheduler_type_id"))}


def credit_health(row: Mapping[str, object]) -> str:
    """Derive operational credit state; provenance remains in source_state."""
    source_state = str(row.get("source_state", "")).lower()
    remaining = row.get("remaining_usd")
    if source_state == "exhausted" or remaining == 0:
        return "EXHAUSTED"
    if source_state == "stale":
        return "STALE"
    if remaining is None:
        return "UNKNOWN"
    if float(remaining) <= 10:
        return "LOW"
    return "HEALTHY"


def rnr_summary(rows: Sequence[Mapping[str, str]]) -> dict[str, object]:
    """Reconcile revealed three-way PASS/FAIL field rows into the five PRD outcomes."""
    outcomes: Counter[str] = Counter({key: 0 for key in OUTCOME_KEYS})
    for row in rows:
        netra, reviewer, adjudicator = (str(row.get(key, "")).upper()
                                        for key in ("netra", "reviewer", "adjudicator"))
        if {netra, reviewer, adjudicator} - PASS_FAIL:
            raise ValueError("R&R reveal requires PASS/FAIL on all three roles")
        if netra == reviewer == adjudicator:
            outcomes["all_agree"] += 1
        elif reviewer == adjudicator:
            outcomes["humans_agree_netra_differs"] += 1
        elif netra == reviewer:
            outcomes["humans_differ_netra_reviewer"] += 1
        elif netra == adjudicator:
            outcomes["humans_differ_netra_adjudicator"] += 1
        else:
            outcomes["all_differ"] += 1
    total = len(rows)
    human_drift = (outcomes["humans_differ_netra_reviewer"]
                   + outcomes["humans_differ_netra_adjudicator"] + outcomes["all_differ"])
    netra_drift = outcomes["humans_agree_netra_differs"]
    consensus = outcomes["all_agree"] + netra_drift
    return {"total": total, "outcomes": {key: outcomes[key] for key in OUTCOME_KEYS}, "human_drift": human_drift,
            "human_drift_pct": percent(human_drift, total), "netra_drift": netra_drift,
            "netra_drift_all_pct": percent(netra_drift, total), "consensus": consensus,
            "netra_drift_consensus_pct": percent(netra_drift, consensus)}


def empty_view(reason: str) -> dict[str, object]:
    """Named no-data state used by the route instead of mock operational facts."""
    return {"empty": True, "empty_reason": reason}


def manager_summary(rows: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """Aggregate locked daily review cells into calibration and coaching facts."""
    if not rows:
        return empty_view("No persisted locked Reviewer field comparisons")
    matches = 0
    matrix: Counter[tuple[str, str]] = Counter()
    agents: dict[str, dict[str, object]] = {}
    dates: set[str] = set()
    cases: set[str] = set()
    for row in rows:
        reviewer, netra = str(row.get("reviewer", "")).upper(), str(row.get("netra", "")).upper()
        cell = str(row.get("cell", ""))
        if cell not in FIELD_LABELS or reviewer not in CALIBRATION_VERDICTS or netra not in CALIBRATION_VERDICTS:
            continue
        if reviewer == netra:
            matches += 1
        matrix[(netra, reviewer)] += 1
        emp_id = str(row.get("emp_id", "unknown"))
        day = str(row.get("sub_date", ""))
        dates.add(day)
        cases.add(str(row.get("submission_id") or f"{emp_id}|{day}"))
        agent = agents.setdefault(emp_id, {"emp_id": emp_id, "name": row.get("name") or emp_id,
                                            "city": row.get("city") or "Unknown", "hub": row.get("hub") or "Unknown",
                                            "pass": 0, "assessable": 0, "violating_days": set(), "weak": Counter()})
        if reviewer in PASS_FAIL:
            agent["assessable"] += 1
            if reviewer == "PASS":
                agent["pass"] += 1
            else:
                agent["violating_days"].add(day)
                agent["weak"][FIELD_LABELS[cell]] += 1
    total = sum(matrix.values())
    if not total:
        return empty_view("No eligible locked Reviewer field comparisons")
    coaching = []
    for agent in agents.values():
        assessable = int(agent.pop("assessable"))
        passed = int(agent.pop("pass"))
        violating_days = agent.pop("violating_days")
        weak = agent.pop("weak")
        if not assessable:
            continue
        coaching.append({**agent, "compliance_pct": percent(passed, assessable),
                         "violating_days": len(violating_days),
                         "weak_fields": [field for field, _ in weak.most_common(2)] or ["None"]})
    coaching.sort(key=lambda a: (-a["violating_days"], a["compliance_pct"], a["emp_id"]))
    return {"empty": False, "matches": matches, "eligible": total, "match_pct": percent(matches, total),
            "cases": len(cases), "days": len(dates), "matrix": {f"{n}:{r}": count for (n, r), count in matrix.items()},
            "coaching": coaching}
