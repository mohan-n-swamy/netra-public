"""Attendance, paired-model evidence and exact recorded costs for the same report/CSV."""
from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import psycopg
from psycopg.types.json import Jsonb

from netra.appearance import MODEL_LABELS, SLOT_MODELS, slot_model, slot_of
from netra.scheduler_client import _FULL_BODY_LABELS, _NAILS_LABELS
from netra.config import CITY_ID_TO_NAME, ALL_CITY_IDS
from netra.cohorts import COHORTS
from web import db
from web.audit_review import BLIND_REVIEW, FOCUSED_REVIEW

VERDICTS = {"PASS", "FAIL", "CANNOT_ASSESS"}
SHIFTS = ("S1", "S2", "S3", "P1", "P2", "Unknown")


def shift_filter(values=None) -> list[str]:
    """Empty selection means all shifts; selected shifts are ORed together."""
    values = values or []
    if isinstance(values, str) or any(value not in SHIFTS for value in values):
        raise ValueError("Unknown shift filter")
    return [value for value in SHIFTS if value in values]


def row_shifts(row: dict) -> list[str]:
    return shift_filter(row.get("shifts") or ["Unknown"])


def slot_names(attempts: dict) -> dict:
    """Model name per slot for one submission: newest with a successful call, else newest present."""
    done = {name for name, a in attempts.items() if a.get("api_called") and a.get("status") != "error"}
    return {slot: slot_model(done, slot) or slot_model(attempts, slot) for slot in SLOT_MODELS}


def slot_labels(names) -> dict:
    """Display label per slot, newest first; a slot with no model seen shows its current model."""
    names = set(names)
    return {slot: " / ".join(MODEL_LABELS[n] for n in models if n in names) or MODEL_LABELS[models[0]]
            for slot, models in SLOT_MODELS.items()}


def normalize_attendance(records: list[dict], day: str, city: str) -> list[dict]:
    """Keep Scheduler presence and the two uploaded document slots as separate facts."""
    date.fromisoformat(day)
    people = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        scheduler_id = record.get("id")
        try:
            scheduler_id = int(scheduler_id) if scheduler_id is not None else None
        except (TypeError, ValueError):
            scheduler_id = None
        emp_id = str(record.get("emp_id") or "").strip()
        if not emp_id and scheduler_id is None:
            continue
        emp_id = emp_id or f"scheduler:{scheduler_id}"
        person = people.setdefault(emp_id, {
            "date": day, "emp_id": emp_id, "scheduler_specialist_id": scheduler_id,
            "name": str(record.get("name") or ""), "city": city, "hub": "Unknown",
            "pre_attendance_given": None, "shift_attendance_given": None,
            "full_uploaded": False, "nails_uploaded": False,
            "shifts": [], "shift_source": "unavailable",
        })
        attendance = record.get("attendance")
        for row in attendance if isinstance(attendance, list) else []:
            if not isinstance(row, dict) or row.get("calendar_date") != day:
                continue
            label = row.get("shift_label")
            shift = label if isinstance(label, str) and label in SHIFTS[:-1] else "Unknown"
            if shift not in person["shifts"]:
                person["shifts"].append(shift)
            person["shift_source"] = "scheduler.attendance.shift_label"
            field = {"PRE_ATTENDANCE": "pre_attendance_given",
                     "SHIFT_ATTENDANCE": "shift_attendance_given"}.get(row.get("type"))
            given = row.get("attendance_given")
            if field and type(given) is bool:
                person[field] = person[field] is True or given
            docs = row.get("docs")
            for doc in docs if isinstance(docs, list) else []:
                if not isinstance(doc, dict) or not isinstance(doc.get("url"), str) or not doc["url"].strip():
                    continue
                label = str(doc.get("text") or "").lower()
                if any(part in label for part in _FULL_BODY_LABELS):
                    person["full_uploaded"] = True
                elif any(part in label for part in _NAILS_LABELS):
                    person["nails_uploaded"] = True
        values = (person["pre_attendance_given"], person["shift_attendance_given"])
        person["presence_status"] = "present" if True in values else "absent" if False in values else "unknown"
        person["photo_count"] = int(person["full_uploaded"]) + int(person["nails_uploaded"])
    for person in people.values():
        person["shifts"] = row_shifts(person)
    return list(people.values())


def save_attendance(rows: list[dict], *, day: str | None = None,
                    city: str | None = None, error: str | None = None) -> None:
    """Persist snapshot and fetch evidence atomically; error fetches never erase prior facts."""
    groups = {(r["date"], r["city"]) for r in rows}
    if day is not None and city is not None:
        groups.add((day, city))
    if error and (not day or not city):
        raise ValueError("A failed fetch requires date and city")
    with db.conn() as conn:
        if not error:
            for row in rows:
                conn.execute(
                    """INSERT INTO netra.audit_attendance
                    (emp_id,audit_date,scheduler_specialist_id,name,city,hub,pre_attendance_given,
                     shift_attendance_given,presence_status,full_uploaded,nails_uploaded,cohort,
                     classification_source,classification_observed_at,classification_error,
                     department_synced_at,hub_source,hub_synced_at,shifts,shift_source,shift_observed_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                    ON CONFLICT (emp_id,audit_date) DO UPDATE SET
                    scheduler_specialist_id=EXCLUDED.scheduler_specialist_id,name=EXCLUDED.name,
                    city=EXCLUDED.city,hub=EXCLUDED.hub,pre_attendance_given=EXCLUDED.pre_attendance_given,
                    shift_attendance_given=EXCLUDED.shift_attendance_given,presence_status=EXCLUDED.presence_status,
                    full_uploaded=EXCLUDED.full_uploaded,nails_uploaded=EXCLUDED.nails_uploaded,observed_at=now(),
                    cohort=EXCLUDED.cohort,classification_source=EXCLUDED.classification_source,
                    classification_observed_at=EXCLUDED.classification_observed_at,
                    classification_error=EXCLUDED.classification_error,department_synced_at=EXCLUDED.department_synced_at,
                    hub_source=EXCLUDED.hub_source,hub_synced_at=EXCLUDED.hub_synced_at,
                    shifts=EXCLUDED.shifts,shift_source=EXCLUDED.shift_source,shift_observed_at=EXCLUDED.shift_observed_at""",
                    tuple(row[k] for k in ("emp_id", "date", "scheduler_specialist_id", "name", "city", "hub",
                          "pre_attendance_given", "shift_attendance_given", "presence_status", "full_uploaded", "nails_uploaded")) +
                    (row.get("cohort", "Unknown"), row.get("classification_source", "unavailable"),
                     row.get("classification_observed_at"), row.get("classification_error"),
                     row.get("department_synced_at"), row.get("hub_source", "unavailable"), row.get("hub_synced_at"),
                     row_shifts(row), row.get("shift_source", "unavailable")))
        for fetch_day, fetch_city in sorted(groups):
            conn.execute("""INSERT INTO netra.audit_source_fetch
                         (audit_date,city,succeeded,returned_count,error) VALUES (%s,%s,%s,%s,%s)""",
                         (fetch_day, fetch_city, not bool(error),
                          sum(r["date"] == fetch_day and r["city"] == fetch_city for r in rows), error))


def save_model_result(submission_id: int, result: dict) -> int:
    if result["status"] not in {"ok", "missing_photos", "error"}:
        raise ValueError("Invalid model status")
    if result["overall_status"] not in VERDICTS or any(
        a.get("verdict") not in VERDICTS or a.get("raw_verdict") not in VERDICTS
        for a in result["answers"].values()
    ):
        raise ValueError("Invalid model verdict")
    cost = Decimal(str(result["cost_usd"]))
    if not cost.is_finite() or cost < 0:
        raise ValueError("Invalid model cost")
    with db.conn() as conn:
        row = conn.execute("""INSERT INTO netra.model_audit
            (submission_id,model,rubric_version,request_fingerprint,status,answers,overall_status,
             review_required,api_called,usage_known,usage,cost_usd,latency_ms,error)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (submission_id, result["model"], result["rubric_version"], result["request_fingerprint"],
             result["status"], Jsonb(result["answers"]), result["overall_status"], result["review_required"],
             result.get("api_called", False), result.get("usage_known", True), Jsonb(result["usage"]),
             cost, result["latency_ms"], result.get("error"))).fetchone()
    return row["id"]


def has_result(submission_id: int, model: str, fingerprint: str) -> bool:
    return bool(db.fetchone("""SELECT id FROM netra.model_audit WHERE submission_id=%s
        AND model=%s AND request_fingerprint=%s AND status IN ('ok','missing_photos') LIMIT 1""",
        (submission_id, model, fingerprint)))


def review_bucket(results: list[dict], photo_count: int | None) -> str | None:
    """Human findings and missing uploads; technical failures wait for AI."""
    assessed = [r for r in results if r["status"] != "error" and r.get("api_called")]
    answers = [a for result in assessed for a in result["answers"].values()]
    if any(a["raw_verdict"] == "FAIL" and not a.get("review_only", False) for a in answers):
        return "sidelane_penalty"
    if (photo_count in (0, 1) or any(r.get("review_required") for r in assessed)
            or any(a["raw_verdict"] != "PASS" or a["verdict"] != "PASS" for a in answers)):
        return "indeterminate"
    return None


def queue_case(submission_id: int, bucket: str | None, assigned_date: str, evidence_id: int | None = None) -> None:
    """Reconcile current snapshot work without deleting history or changing human reviews."""
    if bucket is None:
        if evidence_id is not None:
            db.execute("""UPDATE netra.review_item ri SET status='archived'
                FROM netra.submission s WHERE ri.submission_id=s.id AND s.id=%s
                AND ri.evidence_id=%s AND s.current_evidence_id=ri.evidence_id
                AND ri.status='pending'
                AND NOT EXISTS (SELECT 1 FROM netra.review rv WHERE rv.review_item_id=ri.id)""",
                (submission_id, evidence_id))
        return
    if evidence_id is not None:
        db.execute("""INSERT INTO netra.review_item AS ri (submission_id,bucket,assigned_date,evidence_id,rubric_version)
            SELECT e.submission_id,%s,%s,e.id,e.rubric_version FROM netra.audit_evidence e
            JOIN netra.submission s ON s.current_evidence_id=e.id
            WHERE e.id=%s AND e.submission_id=%s AND e.rubric_version IS NOT NULL
            ON CONFLICT (evidence_id) WHERE evidence_id IS NOT NULL DO UPDATE
            SET bucket=EXCLUDED.bucket,status='pending'
            WHERE ri.status IN ('pending','archived')
            AND NOT EXISTS (SELECT 1 FROM netra.review rv WHERE rv.review_item_id=ri.id)""",
            (bucket, assigned_date, evidence_id, submission_id))
    else:
        db.execute("""INSERT INTO netra.review_item (submission_id,bucket,assigned_date)
            VALUES (%s,%s,%s) ON CONFLICT (submission_id) WHERE rubric_version IS NULL DO NOTHING""",
            (submission_id, bucket, assigned_date))


def get_case_rubric(submission_id: int, *, item_id: int | None = None) -> dict | None:
    if item_id is not None:
        snapshot = db.fetchone("""SELECT e.rubric_version,e.request_fingerprint FROM netra.review_item ri
            JOIN netra.audit_evidence e ON e.id=ri.evidence_id WHERE ri.id=%s AND ri.submission_id=%s""",
            (item_id, submission_id))
        if snapshot is not None:
            return snapshot if snapshot["rubric_version"] else None
    locked = db.fetchone("""SELECT rv.rubric_version,rv.request_fingerprint FROM netra.review rv
        JOIN netra.review_item ri ON ri.id=rv.review_item_id WHERE ri.submission_id=%s""", (submission_id,))
    if locked is not None:
        return locked if locked.get("rubric_version") and locked.get("request_fingerprint") else None
    return db.fetchone("""SELECT rubric_version,request_fingerprint FROM netra.model_audit
        WHERE submission_id=%s ORDER BY id DESC LIMIT 1""", (submission_id,))


def _pct(numerator: int, denominator: int) -> float | None:
    return round(100 * numerator / denominator, 2) if denominator else None


def _counts(rows: list[dict]) -> dict:
    result = {"specialist_days": len(rows), "unique_specialists": len({r["emp_id"] for r in rows})}
    for state in ("present", "absent", "unknown"):
        result["unknown_presence" if state == "unknown" else state] = sum(r["presence_status"] == state for r in rows)
    for count in (0, 1, 2):
        result[f"uploaded_{count}"] = sum(r["photo_count"] == count for r in rows)
        result[f"present_uploaded_{count}"] = sum(r["presence_status"] == "present" and r["photo_count"] == count for r in rows)
    result["uploads_unknown"] = sum(r["photo_count"] is None for r in rows)
    for field in ("audited", "unable_to_audit", "reviewed", "blind_reviewed", "focused_reviewed",
                  "pending_review", "awaiting_ai", "legacy_audited"):
        result[field] = sum(bool(r[field]) for r in rows)
    return result


def _metric_counts() -> dict:
    return dict(paired_answers=0, raw_matches=0, effective_matches=0, both_indeterminate=0,
                assessable_pairs=0, assessable_matches=0, disagreements=0, raw_disagreements=0)


def _human_counts() -> dict:
    return dict(human_compared=0, human_matches=0, false_positive=0, false_negative=0,
                unresolved_predictions=0, routed_matches=0, routed_false_positive=0,
                routed_false_negative=0, routed_unresolved_predictions=0, human_pass=0, human_fail=0)


def _add_human(counts: dict, answer: dict, actual: str) -> None:
    """Caller supplies resolved PASS/FAIL truth; abstentions retain a coverage denominator."""
    predicted, routed = answer["raw_verdict"], answer["verdict"]
    counts["human_compared"] += 1
    counts["human_pass" if actual == "PASS" else "human_fail"] += 1
    counts["human_matches"] += predicted == actual
    counts["false_positive"] += predicted == "FAIL" and actual == "PASS"
    counts["false_negative"] += predicted == "PASS" and actual == "FAIL"
    counts["unresolved_predictions"] += predicted == "CANNOT_ASSESS"
    counts["routed_matches"] += routed == actual
    counts["routed_false_positive"] += routed == "FAIL" and actual == "PASS"
    counts["routed_false_negative"] += routed == "PASS" and actual == "FAIL"
    counts["routed_unresolved_predictions"] += routed == "CANNOT_ASSESS"


def _finish_human(counts: dict) -> None:
    resolved = counts["human_compared"] - counts["unresolved_predictions"]
    counts["human_accuracy_pct"] = _pct(counts["human_matches"], counts["human_compared"])
    counts["human_assessable_accuracy_pct"] = _pct(counts["human_matches"], resolved)
    counts["human_assessment_coverage_pct"] = _pct(resolved, counts["human_compared"])
    counts["routed_human_accuracy_pct"] = _pct(counts["routed_matches"], counts["human_compared"])


def _finish_metrics(metric: dict) -> None:
    for field, numerator, denominator in (
        ("raw_agreement_pct", "raw_matches", "paired_answers"),
        ("effective_agreement_pct", "effective_matches", "paired_answers"),
        ("assessable_agreement_pct", "assessable_matches", "assessable_pairs"),
        ("assessable_coverage_pct", "assessable_pairs", "paired_answers"),
    ):
        metric[field] = _pct(metric[numerator], metric[denominator])


def evaluate_switch_readiness(report: dict, *, policy: dict | None = None) -> dict:
    """Evaluate evidence only; no default sample policy and no provider mutation.

    A future approved policy must explicitly provide approved=True, min_human_answers,
    and min_positive_answers_per_question (positive integers). Current report callers
    supply no policy, so observed success cannot authorize a switch by itself.
    """
    from netra.appearance import QUESTIONS
    metrics, coverage = report["metrics"], report["coverage"]
    paired = metrics["paired_human"]
    n = paired["human_compared"]
    counts = {q["question"]: q.get("paired_human", {}) for q in report["per_question"]}
    positives = [{"question": q["name"], "human_compared": counts.get(q["name"], {}).get("human_compared", 0),
                  "human_fail": counts.get(q["name"], {}).get("human_fail", 0)} for q in QUESTIONS]
    policy = policy or {}
    approved = (policy.get("approved") is True and all(type(policy.get(key)) is int and policy[key] > 0
                for key in ("min_human_answers", "min_positive_answers_per_question")))
    models = paired["models"]
    labels = report.get("model_labels") or slot_labels(())
    checks = {
        "raw_agreement": bool(metrics["paired_answers"] and metrics["raw_matches"] * 100 > 99 * metrics["paired_answers"]),
        "resolved_paired_humans": n > 0,
        "decisions_not_worse": bool(n and all(v["human_compared"] == n for v in models.values())
                                    and models["decisions"]["human_matches"] >= models["chat"]["human_matches"]),
        "reviews_complete": report["totals"]["pending_review"] == 0,
        "audits_complete": report["totals"]["awaiting_ai"] == 0,
        "sources_complete": coverage["status"] == "available" and not coverage.get("missing_source_days") and not report["source_errors"],
        "human_sample_policy": n >= policy["min_human_answers"] if approved else None,
        "positive_coverage_policy": all(q["human_fail"] >= policy["min_positive_answers_per_question"] for q in positives) if approved else None,
    }
    failures = {
        "raw_agreement": "Raw agreement must be strictly greater than 99% on eligible paired answers.",
        "resolved_paired_humans": "No resolved independent human labels on matching model pairs.",
        "decisions_not_worse": f"{labels['decisions']} must match or exceed {labels['chat']} raw correctness on the same resolved human labels.",
        "reviews_complete": "Required or sampled current-snapshot reviews remain pending.",
        "audits_complete": "Uploaded photos are still awaiting completed AI results.",
        "sources_complete": "Source coverage is incomplete or has unresolved errors.",
        "human_sample_policy": "Resolved paired human labels are below the approved minimum.",
        "positive_coverage_policy": "Some rubric questions lack the approved positive human-label coverage.",
    }
    reasons = [failures[key] for key, passed in checks.items() if passed is False]
    if not approved:
        reasons.append("An approved minimum human sample and per-question positive coverage policy is not configured.")
    return {
        "status": "not_ready" if any(v is False for v in checks.values()) else "needs_policy" if not approved else "eligible",
        "checks": checks, "reasons": reasons,
        "denominators": {"paired_answers": metrics["paired_answers"], "raw_matches": metrics["raw_matches"],
                         "human_compared": n, "human_pass": paired["human_pass"], "human_fail": paired["human_fail"],
                         "pending_review": report["totals"]["pending_review"],
                         "awaiting_ai": report["totals"]["awaiting_ai"]},
        "per_question_positive_coverage": positives,
        "policy": {"approved": approved, "min_human_answers": policy.get("min_human_answers"),
                   "min_positive_answers_per_question": policy.get("min_positive_answers_per_question")},
    }


def build_report(rows: list[dict], attempts: list[dict], reviews: list[dict], fetches: list[dict],
                 start: str, end: str, *, cost_attempts: list[dict] | None = None,
                 legacy_cost_rows: list[dict] | None = None, cohort: str = "", shifts=None) -> dict:
    """Counts are FieldSpecialist-days; independent accuracy excludes guided focused reviews.

    Spend uses every recorded attempt in the request-date window. The compatibility
    cost_per_audit_usd field divides by unique successfully processed submission IDs
    (one employee/date); cost_per_attempted_audit_usd includes failed API attempts.
    Neither denominator counts retries or zero-call synthetic results as new audits.
    """
    date.fromisoformat(start)
    date.fromisoformat(end)
    if cohort and cohort not in COHORTS:
        raise ValueError("Invalid cohort")
    unknown_cohorts = sum((r.get("cohort") or "Unknown") == "Unknown" for r in rows)
    classification_errors = {(r.get("city"), r["classification_error"]) for r in rows if r.get("classification_error")}
    shifts = shift_filter(shifts)
    rows = [r for r in rows if (not cohort or (r.get("cohort") or "Unknown") == cohort)
            and (not shifts or set(shifts).intersection(row_shifts(r)))]
    if (cohort or shifts) and cost_attempts is None:
        selected_ids = {r.get("submission_id") for r in rows}
        attempts = [a for a in attempts if a["submission_id"] in selected_ids]
    latest, blind_truth, sources = {}, {}, {}
    for attempt in sorted(attempts, key=lambda a: a["id"]):
        latest.setdefault(attempt["submission_id"], {})[attempt["model"]] = attempt
    for review in reviews:
        key = (review["submission_id"], review.get("rubric_version"), review.get("request_fingerprint"), review["cell"])
        if review.get("review_mode", BLIND_REVIEW) == BLIND_REVIEW:
            blind_truth[key] = review["verdict"]
    for fetch in sorted(fetches, key=lambda f: f["id"]):
        sources[(str(fetch["audit_date"]), fetch["city"])] = fetch
    metric, questions, human = _metric_counts(), {}, {}
    wins = dict(decisions_wins=0, chat_wins=0, both_wrong=0, unresolved=0)
    routed_wins = dict(wins)
    paired_human = dict(human_compared=0, human_pass=0, human_fail=0,
                        models={slot: _human_counts() for slot in SLOT_MODELS})
    paired_days = 0
    result_rows = []
    for original in rows:
        row = dict(original)
        row["date"] = str(row["date"])
        source = sources.get((row["date"], row["city"]))
        row["presence_status"] = row.get("presence_status") or "unknown"
        row["hub"] = row.get("hub") or "Unknown"
        row["cohort"] = row.get("cohort") or "Unknown"
        row["shifts"] = row_shifts(row)
        row["source_status"] = "failed" if source and not source["succeeded"] else "available" if row.get("attendance_observed") else "unknown"
        if (source and source["succeeded"] and source.get("created_at") and row.get("attendance_observed")
                and row["attendance_observed"] < source["created_at"]):
            row["source_status"] = "not_returned"
        if row["source_status"] != "available":
            row["presence_status"] = "unknown"
            row["pre_attendance_given"] = row["shift_attendance_given"] = None
            row["full_uploaded"] = row["nails_uploaded"] = None
        row["photo_count"] = None if row.get("full_uploaded") is None else int(row["full_uploaded"]) + int(row["nails_uploaded"])
        row["models"] = latest.get(row.get("submission_id"), {})
        row["reviewed"] = bool(row.get("reviewed"))
        model_values = list(row["models"].values())
        row_reviews = [r for r in reviews if r["submission_id"] == row.get("submission_id")]
        if model_values and not row.get("evidence_id"):
            current = max(model_values, key=lambda a: a["id"])
            row_reviews = [r for r in row_reviews if (r.get("rubric_version"), r.get("request_fingerprint")) ==
                           (current["rubric_version"], current["request_fingerprint"])]
            row["reviewed"] = bool(row_reviews)
        row["human_results"] = {r["cell"]: {"verdict": r["verdict"], "reason_code": r.get("reason_code"),
            "reason_text": r.get("reason_text"),
            "rubric_version": r.get("rubric_version"), "request_fingerprint": r.get("request_fingerprint"),
            "review_mode": r.get("review_mode", BLIND_REVIEW)} for r in row_reviews}
        mode = row.get("review_mode")
        if mode is None:
            mode = row_reviews[0].get("review_mode", BLIND_REVIEW) if row_reviews else BLIND_REVIEW
        row["review_mode"] = mode if row["reviewed"] else None
        row["blind_reviewed"] = row["reviewed"] and row["review_mode"] == BLIND_REVIEW
        row["focused_reviewed"] = row["reviewed"] and row["review_mode"] == FOCUSED_REVIEW
        row["review_scope"] = {BLIND_REVIEW: "Full blind review", FOCUSED_REVIEW: "Focused checks"}.get(row["review_mode"])
        row["review_answer_count"] = len(row["human_results"])
        successful = [a for a in model_values if a["status"] != "error" and a.get("api_called", False)]
        row["slot_models"] = picks = slot_names(row["models"])
        row["model_labels"] = slot_labels(picks.values())
        row["audited"] = bool(successful)
        row["legacy_audited"] = bool(row.get("legacy_vision_calls", 0) and not model_values)
        row["unable_to_audit"] = bool(row["photo_count"] and any(
            a["verdict"] == "CANNOT_ASSESS" for m in successful for a in m["answers"].values()))
        row["awaiting_ai"] = bool(row["photo_count"] and
                                  not set(picks.values()) <= {a["model"] for a in successful})
        # Existing sampled PASS/legacy work remains valid; error-only queue entries do not.
        queued = row.get("review_item_status") == "pending" and (not model_values or
                  all(a["status"] != "error" and a.get("api_called") for a in model_values))
        upload_count = row["photo_count"] if row["presence_status"] == "present" or row["photo_count"] else None
        row["review_required"] = bool(queued or review_bucket(model_values, upload_count))
        row["pending_review"] = bool(row["review_required"] and not row["reviewed"])
        row["review_status"] = ("reviewed" if row["reviewed"] else "pending" if row["pending_review"]
                                else "awaiting_ai" if row["awaiting_ai"] else "not_required")
        row.update(_metric_counts())
        decisions = row["models"].get(picks["decisions"])
        chat = row["models"].get(picks["chat"])
        comparable = bool(decisions and chat and decisions in successful and chat in successful
                          and decisions["rubric_version"] == chat["rubric_version"]
                          and decisions["request_fingerprint"] == chat["request_fingerprint"])
        for slot, name in picks.items():
            if name is None:
                continue
            attempt = row["models"][name]
            h = human.setdefault(slot, _human_counts())
            if attempt not in successful:
                continue
            for code, answer in attempt["answers"].items():
                q = questions.setdefault(code, {"question": code, **_metric_counts()})
                qh = q.setdefault("models", {}).setdefault(slot, _human_counts())
                actual = blind_truth.get((row["submission_id"], attempt["rubric_version"], attempt["request_fingerprint"], code))
                if actual not in {"PASS", "FAIL"}:
                    continue
                for counts in (h, qh):
                    _add_human(counts, answer, actual)
        if comparable:
            paired_days += 1
            for code in sorted(decisions["answers"].keys() & chat["answers"].keys()):
                left, right = decisions["answers"][code], chat["answers"][code]
                q = questions.setdefault(code, {"question": code, **_metric_counts()})
                for target in (metric, q, row):
                    target["paired_answers"] += 1
                    target["raw_matches"] += left["raw_verdict"] == right["raw_verdict"]
                    target["effective_matches"] += left["verdict"] == right["verdict"]
                    target["both_indeterminate"] += left["verdict"] == right["verdict"] == "CANNOT_ASSESS"
                    assessable = left["verdict"] != "CANNOT_ASSESS" and right["verdict"] != "CANNOT_ASSESS"
                    target["assessable_pairs"] += assessable
                    target["assessable_matches"] += assessable and left["verdict"] == right["verdict"]
                    target["disagreements"] += left["verdict"] != right["verdict"]
                    target["raw_disagreements"] += left["raw_verdict"] != right["raw_verdict"]
                actual = blind_truth.get((row["submission_id"], decisions["rubric_version"], decisions["request_fingerprint"], code))
                if actual in {"PASS", "FAIL"}:
                    paired_human["human_compared"] += 1
                    paired_human["human_pass" if actual == "PASS" else "human_fail"] += 1
                    qp = q.setdefault("paired_human", dict(human_compared=0, human_pass=0, human_fail=0))
                    qp["human_compared"] += 1
                    qp["human_pass" if actual == "PASS" else "human_fail"] += 1
                    _add_human(paired_human["models"]["decisions"], left, actual)
                    _add_human(paired_human["models"]["chat"], right, actual)
                for field, counts in (("raw_verdict", wins), ("verdict", routed_wins)):
                    if left[field] != right[field]:
                        label = "unresolved" if actual not in {"PASS", "FAIL"} else (
                            "decisions_wins" if left[field] == actual else "chat_wins" if right[field] == actual else "both_wrong")
                        counts[label] += 1
            if row["disagreements"] or row["raw_disagreements"]:
                row["review_required"] = True
                row["pending_review"] = not row["reviewed"]
                row["review_status"] = "reviewed" if row["reviewed"] else "pending"
        _finish_metrics(row)
        result_rows.append(row)
    _finish_metrics(metric)
    for question in questions.values():
        _finish_metrics(question)
        for values in question.get("models", {}).values():
            _finish_human(values)
    for values in list(human.values()) + list(paired_human["models"].values()):
        _finish_human(values)
    metric.update(paired_specialist_days=paired_days, models=human, disagreements_human=wins,
                  routed_disagreements_human=routed_wins, paired_human=paired_human,
                  human_basis="Raw answers against resolved same-question, same-snapshot blind human labels; guided focused reviews excluded; abstentions shown separately")
    groups = defaultdict(list)
    for row in result_rows:
        groups[(row["city"], row["hub"])].append(row)
    cost_models, monthly = {}, defaultdict(Decimal)
    successful_ids, attempted_ids = set(), set()
    unknown_cost_attempts = 0
    spend_attempts = cost_attempts if cost_attempts is not None else attempts
    for attempt in spend_attempts:
        values = cost_models.setdefault(slot_of(attempt["model"]) or attempt["model"], {"cost_usd": Decimal(0), "attempts": 0,
            "failed_calls": 0, "cached_tokens": 0, "unknown_cost_attempts": 0,
            "successful_ids": set(), "attempted_ids": set()})
        values["attempts"] += bool(attempt.get("api_called"))
        values["failed_calls"] += bool(attempt.get("api_called") and attempt["status"] == "error")
        values["cached_tokens"] += int((attempt.get("usage") or {}).get("cached_tokens") or 0)
        values["unknown_cost_attempts"] += bool(attempt.get("api_called") and not attempt.get("usage_known", True))
        values["cost_usd"] += Decimal(str(attempt["cost_usd"]))
        if attempt.get("api_called"):
            values["attempted_ids"].add(attempt["submission_id"])
            attempted_ids.add(attempt["submission_id"])
        if attempt.get("api_called") and attempt["status"] != "error":
            values["successful_ids"].add(attempt["submission_id"])
            successful_ids.add(attempt["submission_id"])
        unknown_cost_attempts += attempt.get("api_called", False) and not attempt.get("usage_known", True)
        month = str(attempt.get("cost_date") or attempt.get("created_at") or start)[:7]
        monthly[month] += Decimal(str(attempt["cost_usd"]))
    model_total = sum((v["cost_usd"] for v in cost_models.values()), Decimal(0))
    legacy_total = Decimal(0)
    legacy_unknown = 0
    for entry in legacy_cost_rows or []:
        amount = Decimal(str(entry.get("cost_usd") or 0))
        legacy_total += amount
        monthly[str(entry["cost_date"])[:7]] += amount
        successful_ids.add(entry["id"])
        attempted_ids.add(entry["id"])
        legacy_unknown += not bool(entry.get("prompt_tokens"))
    total = model_total + legacy_total
    for values in cost_models.values():
        count = len(values.pop("successful_ids"))
        attempted_count = len(values.pop("attempted_ids"))
        values["successful_audits"] = count
        values["attempted_audits"] = attempted_count
        values["cost_per_audit_usd"] = str(values["cost_usd"] / count) if count else None
        values["cost_per_attempted_audit_usd"] = str(values["cost_usd"] / attempted_count) if attempted_count else None
        values["cost_usd"] = str(values["cost_usd"])
    failed = [f for f in sources.values() if not f["succeeded"]]
    months = defaultdict(list)
    for row in result_rows:
        months[row["date"][:7]].append(row)
    def slot_done(row, slot):
        return any(a.get("api_called") and a.get("status") != "error"
                   for name, a in row["models"].items() if name in SLOT_MODELS[slot])
    predicates = {
        "observed": lambda r: True,
        "present": lambda r: r["presence_status"] == "present",
        "absent": lambda r: r["presence_status"] == "absent",
        "unknown_presence": lambda r: r["presence_status"] == "unknown",
        **{f"uploaded_{n}": lambda r, n=n: r["photo_count"] == n for n in range(3)},
        "uploads_unknown": lambda r: r["photo_count"] is None,
        "audited_chat": lambda r: slot_done(r, "chat"),
        "audited_decisions": lambda r: slot_done(r, "decisions"),
        "audited_both": lambda r: all(slot_done(r, slot) for slot in SLOT_MODELS),
        "unable_to_audit": lambda r: r["unable_to_audit"],
        "reviewed": lambda r: r["reviewed"],
        "blind_reviewed": lambda r: r["blind_reviewed"],
        "focused_reviewed": lambda r: r["focused_reviewed"],
        "pending_review": lambda r: r["pending_review"],
        "awaiting_ai": lambda r: r["awaiting_ai"],
    }
    stages = {}
    for key, predicate in predicates.items():
        selected = [r for r in result_rows if predicate(r)]
        stages[key] = {"people": len({r["emp_id"] for r in selected}), "days": len(selected)}
    report = {"start": start, "end": end, "cohort": cohort, "shifts": shifts, "rows": result_rows, "totals": _counts(result_rows),
            "stages": stages, "model_labels": slot_labels(a["model"] for a in attempts + list(spend_attempts)),
            "by_cohort": [{"cohort": name, **_counts([r for r in result_rows if r["cohort"] == name])} for name in COHORTS],
            "monthly_statistics": [{"month": month, **_counts(rs)} for month, rs in sorted(months.items())],
            "by_city_hub": [{"city": c, "hub": h, **_counts(rs)} for (c, h), rs in sorted(groups.items())],
            "per_question": list(questions.values()), "metrics": metric,
            "costs": {"total_usd": str(total), "model_total_usd": str(model_total), "models": cost_models,
                      "legacy_usd": str(legacy_total), "legacy_audits": len(legacy_cost_rows or []),
                      "legacy_usage_unknown_audits": legacy_unknown,
                      "monthly": [{"month": m, "cost_usd": str(v)} for m, v in sorted(monthly.items())],
                      "unknown_cost_attempts": unknown_cost_attempts, "completed_audits": len(successful_ids),
                      "attempted_audits": len(attempted_ids),
                      "cost_per_audit_usd": str(total / len(successful_ids)) if successful_ids else None,
                      "cost_per_attempted_audit_usd": str(total / len(attempted_ids)) if attempted_ids else None,
                      "denominator_basis": "Distinct employee/date submissions with calls in the spend window; completed requires a non-error result, attempted includes failed calls; retries do not add audits",
                      "balance": {"status": "unavailable", "remaining_usd": None,
                                  "source_detail": "No verified billing balance source is connected"}},
            "coverage": {"status": "partial" if failed or any(r["source_status"] != "available" for r in result_rows) else "available" if sources else "unavailable",
                         "attendance_rows": sum(r["source_status"] == "available" for r in result_rows),
                         "source_attempts": len(fetches), "failed_sources": len(failed),
                         "unknown_hubs": sum(r["hub"] == "Unknown" for r in result_rows),
                         "unknown_cohorts": unknown_cohorts,
                         "classification_basis": "Current mapping observed at lookup; not historical assignment"},
            "source_errors": [{"date": str(f["audit_date"]), "city": f["city"], "error": f.get("error")} for f in failed] +
                             [{"source": "classification", "city": city, "error": error} for city, error in sorted(classification_errors)]}
    report["fetched_at"] = max((str(f["created_at"]) for f in fetches if f.get("created_at")), default=None)
    report["switch_readiness"] = evaluate_switch_readiness(report)
    return report


def get_report(start: str, end: str, city: str = "", hub: str = "", cohort: str = "", shifts=None) -> dict:
    if cohort and cohort not in COHORTS:
        raise ValueError("Invalid cohort")
    if date.fromisoformat(end) < date.fromisoformat(start):
        raise ValueError("Report end precedes start")
    shifts = shift_filter(shifts)
    errors = []
    def read(sql, params=()):
        try:
            return db.fetchall(sql, params)
        except psycopg.Error as exc:
            errors.append({"error": type(exc).__name__, "detail": "Report source unavailable; no counts inferred"})
            return []
    rows = read("""SELECT COALESCE(a.emp_id,s.emp_id) AS emp_id,
        COALESCE(a.audit_date,s.sub_date) AS date,COALESCE(a.name,s.name,'') AS name,
        COALESCE(a.city,s.city,'Unknown') AS city,COALESCE(NULLIF(a.hub,'Unknown'),NULLIF(s.hub,''),'Unknown') AS hub,
        COALESCE(a.scheduler_specialist_id,s.scheduler_specialist_id) AS scheduler_specialist_id,
        a.observed_at AS attendance_observed,a.pre_attendance_given,a.shift_attendance_given,
        a.presence_status,a.full_uploaded,a.nails_uploaded,s.id AS submission_id,
        COALESCE(a.cohort,'Unknown') AS cohort,a.classification_source,a.classification_observed_at,
        COALESCE(a.shifts,ARRAY['Unknown']::text[]) AS shifts,a.shift_source,a.shift_observed_at,
        a.classification_error,a.department_synced_at,a.hub_source,a.hub_synced_at,
        s.overall_status AS legacy_status,s.cost_usd AS legacy_cost_usd,s.vision_calls AS legacy_vision_calls,
        (s.full_image IS NOT NULL) AS full_retrieved,(s.nails_image IS NOT NULL) AS nails_retrieved,
        s.current_evidence_id AS evidence_id,ri.id AS review_item_id,ri.status AS review_item_status,
        (rv.id IS NOT NULL) AS reviewed,rv.review_mode
        FROM netra.audit_attendance a FULL OUTER JOIN netra.submission s
        ON s.emp_id=a.emp_id AND s.sub_date=a.audit_date
        LEFT JOIN LATERAL (SELECT * FROM netra.review_item i WHERE i.submission_id=s.id
            AND (i.evidence_id=s.current_evidence_id OR (s.current_evidence_id IS NULL AND i.rubric_version IS NULL))
            ORDER BY i.id DESC LIMIT 1) ri ON true
        LEFT JOIN netra.review rv ON rv.review_item_id=ri.id
        WHERE COALESCE(a.audit_date,s.sub_date) BETWEEN %s AND %s
        ORDER BY date DESC,city,name,emp_id""", (start, end))
    filter_options = {"cities": sorted({r["city"] for r in rows}),
                      "hubs": sorted({r["hub"] or "Unknown" for r in rows if not city or r["city"] == city})}
    filter_options["shifts"] = list(SHIFTS)
    rows = [r for r in rows if (not city or r["city"] == city) and (not hub or r["hub"] == hub)]
    # Keep base-scope classification warnings even when the selected category or
    # shift excludes an unresolved person. Load model/review details only for the
    # selected population; build_report applies that same population filter.
    ids = [r["submission_id"] for r in rows if r.get("submission_id")
           and (not cohort or (r.get("cohort") or "Unknown") == cohort)
           and (not shifts or set(shifts).intersection(row_shifts(r)))]
    attempts = read("""SELECT m.* FROM netra.model_audit m JOIN netra.submission s ON s.id=m.submission_id
        LEFT JOIN netra.audit_evidence e ON e.id=s.current_evidence_id WHERE m.submission_id=ANY(%s)
        AND (e.id IS NULL OR (m.rubric_version=e.rubric_version AND m.request_fingerprint=e.request_fingerprint))
        ORDER BY m.id""", (ids,)) if ids else []
    reviews = read("""SELECT ri.submission_id,rv.rubric_version,rv.request_fingerprint,rv.review_mode,rc.cell,rc.verdict,rc.reason_code,rc.reason_text
        FROM netra.review rv JOIN netra.review_item ri ON ri.id=rv.review_item_id
        JOIN netra.review_cell rc ON rc.review_id=rv.id JOIN netra.submission s ON s.id=ri.submission_id
        WHERE ri.submission_id=ANY(%s) AND (s.current_evidence_id IS NULL OR ri.evidence_id=s.current_evidence_id)""", (ids,)) if ids else []
    fetches = read("SELECT * FROM netra.audit_source_fetch WHERE audit_date BETWEEN %s AND %s ORDER BY id", (start, end))
    if city:
        fetches = [f for f in fetches if f["city"] == city]
    # Spend follows the actual request date in IST, even when auditing a historical photo.
    costs = read("""SELECT m.*, (m.created_at AT TIME ZONE 'Asia/Kolkata')::date AS cost_date
        FROM netra.model_audit m JOIN netra.submission s ON s.id=m.submission_id
        LEFT JOIN netra.audit_attendance a ON a.emp_id=s.emp_id AND a.audit_date=s.sub_date
        WHERE (m.created_at AT TIME ZONE 'Asia/Kolkata')::date BETWEEN %s AND %s
        AND (%s='' OR COALESCE(a.city,s.city)=%s)
        AND (%s='' OR COALESCE(NULLIF(a.hub,'Unknown'),NULLIF(s.hub,''),'Unknown')=%s)
        AND (%s='' OR COALESCE(a.cohort,'Unknown')=%s)
        AND (%s::text[]='{}' OR COALESCE(a.shifts,ARRAY['Unknown']::text[]) && %s::text[])""",
        (start, end, city, city, hub, hub, cohort, cohort, shifts, shifts))
    legacy_costs = read("""SELECT id,cost_usd,prompt_tokens,(scored_at AT TIME ZONE 'Asia/Kolkata')::date AS cost_date
        FROM netra.submission s
        LEFT JOIN netra.audit_attendance a ON a.emp_id=s.emp_id AND a.audit_date=s.sub_date WHERE vision_calls>0
        AND (scored_at AT TIME ZONE 'Asia/Kolkata')::date BETWEEN %s AND %s
        AND (%s='' OR COALESCE(a.city,s.city)=%s)
        AND (%s='' OR COALESCE(NULLIF(a.hub,'Unknown'),NULLIF(s.hub,''),'Unknown')=%s)
        AND (%s='' OR COALESCE(a.cohort,'Unknown')=%s)
        AND (%s::text[]='{}' OR COALESCE(a.shifts,ARRAY['Unknown']::text[]) && %s::text[])""",
        (start, end, city, city, hub, hub, cohort, cohort, shifts, shifts))
    report = build_report(rows, attempts, reviews, fetches, start, end, cost_attempts=costs,
                          legacy_cost_rows=legacy_costs, cohort=cohort, shifts=shifts)
    report["filter_options"] = filter_options
    expected_cities = {city} if city else {CITY_ID_TO_NAME[c] for c in ALL_CITY_IDS}
    observed = {(str(f["audit_date"]), f["city"]) for f in fetches}
    start_day, end_day = date.fromisoformat(start), date.fromisoformat(end)
    expected = {((start_day + timedelta(days=offset)).isoformat(), name)
                for offset in range((end_day - start_day).days + 1) for name in expected_cities}
    report["coverage"]["missing_source_days"] = len(expected - observed)
    if expected - observed and report["coverage"]["status"] == "available":
        report["coverage"]["status"] = "partial"
    report["source_errors"].extend(errors)
    if errors:
        report["coverage"]["status"] = "unavailable"
    report["switch_readiness"] = evaluate_switch_readiness(report)
    return report


def csv_report(report: dict) -> str:
    from netra.appearance import FIXED_MESSAGES
    fields = ["date", "emp_id", "scheduler_specialist_id", "name", "city", "hub", "cohort", "shifts", "shift_source", "shift_observed_at",
              "classification_source", "classification_observed_at", "classification_error",
              "department_synced_at", "hub_source", "hub_synced_at", "presence_status",
              "pre_attendance_given", "shift_attendance_given", "source_status", "full_uploaded", "nails_uploaded",
              "photo_count", "full_retrieved", "nails_retrieved", "audited", "unable_to_audit", "awaiting_ai", "review_status",
              "review_mode", "review_scope", "review_answer_count",
              "legacy_status", "paired_answers", "raw_matches", "raw_agreement_pct", "effective_matches",
              "effective_agreement_pct", "both_indeterminate", "model_results", "human_results"]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for row in report["rows"]:
        values = {k: row.get(k) for k in fields}
        models = {name: {**result, "answers": {
            code: {**answer, "message": FIXED_MESSAGES.get(code, code) if answer["verdict"] == "FAIL"
                   else "No defined defect visible." if answer["verdict"] == "PASS"
                   else "Unable to audit: this check is not sufficiently clear in the submitted photos."}
            for code, answer in result["answers"].items()}}
            for name, result in row["models"].items()}
        values["model_results"] = json.dumps(models, default=str, ensure_ascii=False)
        values["human_results"] = json.dumps(row["human_results"], default=str, ensure_ascii=False)
        values["shifts"] = ",".join(row_shifts(row))
        for key, value in values.items():
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                values[key] = "'" + value
        writer.writerow(values)
    return buffer.getvalue()
