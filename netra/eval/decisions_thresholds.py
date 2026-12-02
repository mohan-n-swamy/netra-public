"""Replay saved appearance answers at review thresholds. No API or database calls.

Input is a schema_version=1 export of frozen cases; see the evaluation README.
Focused labels are diagnostic only. No threshold is selected or deployed here.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

from netra.appearance import QUESTIONS, RUBRIC_VERSION, _probability

MODELS = ("gpt-4o", "gpt-6-luna")
VERDICTS = {"PASS", "FAIL", "CANNOT_ASSESS"}
THRESHOLDS = (0.80, 0.85, 0.90, 0.95)
MODES = {100: "blind", 101: "focused"}


def validate_export(export: dict) -> list[dict]:
    """Reject mixed evidence and duplicate cases rather than inflate evidence."""
    if export.get("schema_version") != 1 or not isinstance(export.get("cases"), list):
        raise ValueError("Expected schema_version=1 and cases array")
    seen, question_sets = set(), {}
    for case in export["cases"]:
        for field in ("evidence_id", "employee_key", "audit_date", "rubric_version", "request_fingerprint"):
            if not case.get(field):
                raise ValueError(f"Missing case {field}")
        if case["evidence_id"] in seen:
            raise ValueError("Duplicate evidence_id")
        seen.add(case["evidence_id"])
        questions = case.get("questions")
        if (not isinstance(questions, list) or not questions
                or any(not isinstance(q, str) or not q for q in questions)
                or len(set(questions)) != len(questions)):
            raise ValueError("Expected nonempty unique question IDs")
        if case["rubric_version"] == RUBRIC_VERSION and set(questions) != {q["name"] for q in QUESTIONS}:
            raise ValueError("Incomplete canonical appearance rubric")
        prior = question_sets.setdefault(case["rubric_version"], set(questions))
        if set(questions) != prior:
            raise ValueError("Inconsistent question IDs for rubric version")
        models = case.get("models")
        if not isinstance(models, dict) or set(models) - set(MODELS):
            raise ValueError("Unknown model or missing models object")
        human = case.get("human")
        for record in [*models.values(), *([human] if human is not None else [])]:
            if not isinstance(record, dict):
                raise ValueError("Model and human records must be objects")
            if any(record.get(k) != case[k] for k in ("rubric_version", "request_fingerprint")):
                raise ValueError("Evidence or rubric mismatch")
            if not isinstance(record.get("answers"), dict) or set(record["answers"]) - set(questions) - {"uploaded"}:
                raise ValueError("Answers outside exported rubric")
        if human is not None:
            if human.get("review_mode") not in MODES:
                raise ValueError("Unknown human review mode")
            if any(value not in VERDICTS for value in human["answers"].values()):
                raise ValueError("Invalid human verdict")
    return export["cases"]


def eligible(result: dict) -> bool:
    return result.get("status") in {"ok", "missing_photos"} and result.get("api_called") is True


def verdict(answer: dict, model: str, threshold: float) -> str:
    raw = answer.get("raw_verdict")
    if answer.get("error") or raw not in VERDICTS:
        return "CANNOT_ASSESS"
    if model == "gpt-6-luna":
        confidence = answer.get("confidence")
        if not _probability(confidence) or confidence < threshold:
            return "CANNOT_ASSESS"
    return raw


def _pct(numerator: int, denominator: int) -> float | None:
    return round(100 * numerator / denominator, 4) if denominator else None


def _measure(cells: list[tuple]) -> dict:
    counts = Counter(cells=len(cells))
    for raw, routed, truth in cells:
        counts[routed] += 1
        if truth in {"PASS", "FAIL"}:
            counts["resolved_labels"] += 1
            counts["human_" + truth] += 1
            counts["raw_correct"] += raw == truth
            counts["raw_false_pass"] += raw == "PASS" and truth == "FAIL"
            counts["raw_false_fail"] += raw == "FAIL" and truth == "PASS"
            if routed != "CANNOT_ASSESS":
                counts["accepted_resolved"] += 1
                counts["accepted_errors"] += routed != truth
                counts["false_pass"] += routed == "PASS" and truth == "FAIL"
                counts["false_fail"] += routed == "FAIL" and truth == "PASS"
        elif truth == "CANNOT_ASSESS":
            counts["unassessable_labels"] += 1
            counts["unsupported_decisions"] += routed != "CANNOT_ASSESS"
    fields = ("cells", "PASS", "FAIL", "CANNOT_ASSESS", "resolved_labels", "human_PASS", "human_FAIL",
              "raw_correct", "raw_false_pass", "raw_false_fail", "accepted_resolved", "accepted_errors",
              "false_pass", "false_fail", "unassessable_labels", "unsupported_decisions")
    return {**{k: counts[k] for k in fields},
            "coverage_pct": _pct(counts["PASS"] + counts["FAIL"], counts["cells"]),
            "resolved_coverage_pct": _pct(counts["accepted_resolved"], counts["resolved_labels"]),
            "raw_correct_pct": _pct(counts["raw_correct"], counts["resolved_labels"]),
            "selective_error_pct": _pct(counts["accepted_errors"], counts["accepted_resolved"])}


def evaluate(export: dict, thresholds=THRESHOLDS) -> dict:
    cases = validate_export(export)
    if not thresholds or any(not _probability(t) for t in thresholds):
        raise ValueError("Thresholds must be finite probabilities")
    versions = {c["rubric_version"] for c in cases}
    if len(versions) > 1:
        raise ValueError("Evaluate each rubric version separately")
    report = {"schema_version": 1, "rubric_versions": sorted(versions), "cases": len(cases),
              "unique_employees": len({c["employee_key"] for c in cases}), "thresholds": {},
              "limitations": ["Descriptive replay only; no threshold or provider is promoted.",
                              "Blind mode does not prove representative sampling or label accuracy.",
                              "Focused labels are selected and guided; never population accuracy.",
                              "Repeated employee-days and questions are correlated; counts are not independent trials.",
                              "All raw FAIL and all indeterminate answers still require human review."]}
    for threshold in thresholds:
        row = {"models": {}, "paired_cases": 0, "paired_review_required": 0, "raw_matches": 0,
               "paired_questions": 0, "invalid_or_missing_models": 0}
        for model in MODELS:
            available = [c for c in cases if eligible(c["models"].get(model, {}))]
            row["invalid_or_missing_models"] += len(cases) - len(available)
            model_groups = {}
            for group in ("all", "blind", "focused"):
                selected = [c for c in available if group == "all" or
                            MODES.get((c.get("human") or {}).get("review_mode")) == group]
                per_question = {}
                all_cells, review_count = [], 0
                for case in selected:
                    answers = case["models"][model]["answers"]
                    # The all-population slice deliberately contains no human-truth metrics.
                    labels = (case.get("human") or {}).get("answers", {}) if group != "all" else {}
                    needs_review = case["models"][model]["status"] == "missing_photos"
                    for question in case["questions"]:
                        answer = answers.get(question, {})
                        routed = verdict(answer, model, threshold)
                        raw = answer.get("raw_verdict") if not answer.get("error") else None
                        cell = (raw, routed, labels.get(question))
                        per_question.setdefault(question, []).append(cell)
                        all_cells.append(cell)
                        needs_review |= routed != "PASS" or raw != "PASS"
                    review_count += needs_review
                model_groups[group] = {
                    "cases": len(selected), "unique_employees": len({c["employee_key"] for c in selected}),
                    "review_required": review_count, "summary": _measure(all_cells),
                    "per_question": {q: _measure(cells) for q, cells in sorted(per_question.items())}}
            row["models"][model] = model_groups
        for case in cases:
            if not all(eligible(case["models"].get(m, {})) for m in MODELS):
                continue
            row["paired_cases"] += 1
            review = any(case["models"][m]["status"] == "missing_photos" for m in MODELS)
            for question in case["questions"]:
                answers = [case["models"][m]["answers"].get(question, {}) for m in MODELS]
                raw = [a.get("raw_verdict") if not a.get("error") else None for a in answers]
                routed = [verdict(a, m, threshold) for a, m in zip(answers, MODELS)]
                row["paired_questions"] += 1
                row["raw_matches"] += raw[0] in VERDICTS and raw[0] == raw[1]
                review |= any(v != "PASS" for v in raw + routed)
            row["paired_review_required"] += review
        row["raw_agreement_pct"] = _pct(row["raw_matches"], row["paired_questions"])
        report["thresholds"][f"{threshold:.2f}"] = row
    return report


def blind_queue(export: dict, limit: int = 120, seed: str = "netra-v1.3-2026-10-16") -> list[dict]:
    """Select people before reading model verdicts. Existing labels stay untouched.

    This is a proposed manifest, not a queue mutation. Includes previously reviewed
    people so removing hard/labelled cases cannot silently bias the sample.
    """
    cases = validate_export(export)
    if limit < 1:
        raise ValueError("Queue limit must be positive")
    people = {}
    for case in sorted(cases, key=lambda c: (c["audit_date"], str(c["evidence_id"]))):
        people.setdefault(case["employee_key"], case)
    ranked = sorted(people, key=lambda key: hashlib.sha256(f"{seed}|sample|{key}".encode()).digest())
    rows = []
    for key in ranked[:limit]:
        case = people[key]
        split_hash = hashlib.sha256(f"{seed}|split|{key}".encode()).digest()
        rows.append({"evidence_id": case["evidence_id"], "audit_date": case["audit_date"],
                     "rubric_version": case["rubric_version"], "request_fingerprint": case["request_fingerprint"],
                     "review_item_id": case.get("review_item_id"), "city": case.get("city", "Unknown"),
                     "hub": case.get("hub", "Unknown"), "cohort": case.get("cohort", "Unknown"),
                     "split": "calibration" if split_hash[0] < 128 else "held_out",
                     "second_reviewer": split_hash[1] < 51})
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--summary", action="store_true", help="Print aggregate metrics only, never row IDs")
    parser.add_argument("--sample-size", type=int, default=120)
    args = parser.parse_args()
    export = json.loads(args.input.read_text())
    report = evaluate(export)
    report["input_sha256"] = hashlib.sha256(args.input.read_bytes()).hexdigest()
    rows = blind_queue(export, args.sample_size)
    os.umask(0o077)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    # Exclusive creation preserves earlier snapshots and their evidence provenance.
    with (args.out_dir / "threshold-report.json").open("x") as target:
        target.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if rows:
        with (args.out_dir / "blind-review-queue.csv").open("x", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows({k: "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
                              for k, v in row.items()} for row in rows)
    output = {"cases": report["cases"], "unique_employees": report["unique_employees"],
              "thresholds": {t: {
                  "paired_cases": row["paired_cases"], "paired_review_required": row["paired_review_required"],
                  "raw_agreement_pct": row["raw_agreement_pct"],
                  "models": {m: {g: {k: v for k, v in data.items() if k != "per_question"}
                                 for g, data in groups.items()} for m, groups in row["models"].items()}}
                  for t, row in report["thresholds"].items()}}
    print(json.dumps(output if args.summary else {"cases": report["cases"], "queue_size": len(rows)}))


if __name__ == "__main__":
    main()
