"""Daily Scheduler attendance and independent appearance audits; no penalty writes."""
from __future__ import annotations

import argparse
import copy
import json
import math
import tempfile
from contextlib import contextmanager
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from datetime import date
from decimal import Decimal
from pathlib import Path

from netra.appearance import (PAIR, PROVIDER_LIMIT_ERRORS, QUESTIONS, RUBRIC_VERSION, needs_openai_key,
                              request_fingerprint, score_pair)
from netra.config import ALL_CITY_IDS, CITY_ID_TO_NAME, CONFIG
from netra.cohorts import enrich_attendance
from netra.scheduler_client import SchedulerClient
from netra.spend_quota import OverBudget, SpendBreaker, init_budget_table, today_ist
from netra.token_store import TokenStore
from web import audit_reporting as reports, db
from web.audit_evidence import preserve_evidence, save_snapshot
from web.sampling import independent_review_sample, select_buckets

MODELS = {"both": PAIR, "chat": PAIR[:1], "decisions": PAIR[1:], "gpt4o": ("gpt-4o",)}
RESERVATION_USD = {"gpt-6.1-sol": 0.05, "gpt-4o": 0.05, "gpt-6-luna": 0.005}
_JOB_LOCK = 723184209


@contextmanager
def _job_lock():
    # A dedicated session holds the lock while report helpers open their own connections.
    with db.conn() as connection:
        acquired = connection.execute("SELECT pg_try_advisory_lock(%s) AS acquired", (_JOB_LOCK,)).fetchone()["acquired"]
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute("SELECT pg_advisory_unlock(%s)", (_JOB_LOCK,))


def _photo_urls(records: list[dict], person: dict, day: str, city: str) -> tuple[str | None, str | None]:
    full = nails = None
    for record in records:
        identity = str(record.get("emp_id") or "").strip() or f"scheduler:{record.get('id')}"
        if identity != person["emp_id"]:
            continue
        try:
            sub = SchedulerClient._record_to_submission(record, city, day)
        except (TypeError, ValueError):
            continue
        if sub:
            full, nails = full or sub.full_body_url, nails or sub.nails_url
    return full, nails


def _prepare_submission(person: dict, urls: tuple, client: SchedulerClient) -> dict:
    """Refresh current source photos after preserving every earlier reviewed pair."""
    with db.conn() as connection:
        connection.execute("""INSERT INTO netra.submission
            (emp_id,sub_date,name,city,hub,source,overall_status,cost_usd,scheduler_specialist_id)
            VALUES (%s,%s,%s,%s,%s,'api','CANNOT_ASSESS',0,%s)
            ON CONFLICT (emp_id,sub_date) DO NOTHING""",
            (person["emp_id"], person["date"], person["name"], person["city"], person["hub"], person["scheduler_specialist_id"]))
        row = connection.execute("""SELECT s.*,
            EXISTS(SELECT 1 FROM netra.model_audit m WHERE m.submission_id=s.id AND m.api_called) AS has_paid_audit,
            EXISTS(SELECT 1 FROM netra.review rv JOIN netra.review_item ri ON ri.id=rv.review_item_id
                   WHERE ri.submission_id=s.id) AS has_review,
            EXISTS(SELECT 1 FROM netra.review rv JOIN netra.review_item ri ON ri.id=rv.review_item_id
                   WHERE ri.submission_id=s.id AND rv.rubric_version IS DISTINCT FROM %s) AS has_legacy_review
            FROM netra.submission s WHERE s.emp_id=%s AND s.sub_date=%s FOR UPDATE OF s""",
            (RUBRIC_VERSION, person["emp_id"], person["date"])).fetchone()
        row = dict(row)
        row["download_errors"] = []
        preserve_evidence(connection, row["id"])
        row["evidence_frozen"] = bool(row["has_paid_audit"] or row["has_review"])
        with tempfile.TemporaryDirectory(prefix="netra-audit-") as directory:
            for field, url in zip(("full_image", "nails_image"), urls):
                row[field] = None
                if not url:
                    continue
                try:
                    path = Path(directory) / field
                    client.download_doc(url, str(path))
                    row[field] = path.read_bytes()
                except Exception:
                    row["download_errors"].append(field)
        # Review items now reference immutable evidence; advancing the current pair is safe.
        saved = connection.execute("""UPDATE netra.submission s SET
            full_image=%s, nails_image=%s
            WHERE id=%s
            RETURNING full_image,nails_image""", (row.get("full_image"), row.get("nails_image"), row["id"])).fetchone()
        row.update(saved)
        return row


def _previous(submission_id: int, model: str, fingerprint: str) -> dict | None:
    return db.fetchone("""SELECT * FROM netra.model_audit WHERE submission_id=%s AND model=%s
        AND request_fingerprint=%s AND (api_called OR status IN ('ok','missing_photos'))
        ORDER BY id DESC LIMIT 1""", (submission_id, model, fingerprint))


def _deferred(full: bytes | None, nails: bytes | None, model: str, error: str) -> dict:
    result = score_pair(None, None, model)
    result.update(status="error", error=error, request_fingerprint=request_fingerprint(full, nails))
    return result


def _review_bucket(results: list[dict], person: dict, day: str) -> str | None:
    # Select independently of either model's outcome; only a complete matching
    # pair can enter blind calibration. Selected photos wait for that pair rather
    # than showing focused hints that would contaminate the later blind review.
    # Zero-photo attendance retains its immediate upload-only operational review.
    keys = {q["name"] for q in QUESTIONS}
    if independent_review_sample(person["emp_id"], day) and (person.get("photo_count") or 0) > 0:
        complete = (len(results) == 2 and {r.get("model") for r in results} == set(MODELS["both"])
                    and all(r.get("api_called") and r.get("status") in {"ok", "missing_photos"}
                            and r.get("rubric_version") == RUBRIC_VERSION
                            and set(r.get("answers") or {}) == keys for r in results)
                    and results[0].get("request_fingerprint")
                    and results[0]["request_fingerprint"] == results[1].get("request_fingerprint"))
        return "control_pass" if complete else None
    bucket = reports.review_bucket(results, person["photo_count"])
    if bucket:
        return bucket
    if not results or any(r["status"] == "error" or not r["api_called"] for r in results):
        return None
    controls = select_buckets([{"emp_id": person["emp_id"], "sub_date": day, "overall_status": "PASS"}], [], day)
    return "control_pass" if controls else None


def _run_locked(day: str, models: str, attendance_only: bool, out_dir: str | None,
                retry_errors: bool = False, *, executor: ThreadPoolExecutor,
                concurrency: int = 1, stop_on_provider_limit: bool = False) -> dict:
    summary = dict(date=day, status="ok", cities_fetched=0, city_errors=0, people=0,
                   submissions=0, scored=0, api_calls=0, cached=0, queued=0, deferred=0, model_errors=0,
                   download_errors=0, preserved_evidence=0)
    client = None
    try:
        client = SchedulerClient(TokenStore(CONFIG.scheduler_token_path).get_token())
    except Exception:
        pass  # Record the same unavailable source explicitly for every configured city.
    breaker = None
    api_key = None
    if not attendance_only:
        limit_usd = CONFIG.daily_vision_spend_cap_usd
        if limit_usd is not None and (not math.isfinite(limit_usd) or limit_usd < 0):
            raise ValueError("Daily audit spend cap must be finite and nonnegative")
        init_budget_table(CONFIG.database_path)
        breaker = SpendBreaker(CONFIG.database_path, CONFIG.daily_vision_call_cap, limit_usd)
        try:
            api_key = CONFIG.openai_key()
        except RuntimeError:
            pass
    budget_failed, budget_guard = Event(), Lock()
    blocked_models = {}

    def process_person(person: dict, sub: dict) -> Counter:
        counts = Counter()
        counts["submissions"] += 1
        counts["download_errors"] += len(sub["download_errors"])
        counts["preserved_evidence"] += bool(sub["evidence_frozen"])
        full = bytes(sub["full_image"]) if sub.get("full_image") else None
        nails = bytes(sub["nails_image"]) if sub.get("nails_image") else None
        fingerprint = request_fingerprint(full, nails)
        evidence = save_snapshot(sub["id"], full, nails, {**person, "source_known": True},
                                 rubric_version=RUBRIC_VERSION, request_fingerprint=fingerprint)
        results = []
        for model in MODELS[models]:
            prior = _previous(sub["id"], model, fingerprint)
            if retry_errors and prior and prior["status"] == "error":
                prior = None
            if prior and (reports.has_result(sub["id"], model, fingerprint) or prior["api_called"]):
                counts["cached"] += 1
                if sub["download_errors"]:
                    prior = copy.deepcopy(prior)
                    prior.update(status="error", error="IMAGE_FETCH_FAILED", review_required=True,
                                 api_called=False, usage_known=True, cost_usd="0", latency_ms=0,
                                 usage={"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0})
                    reports.save_model_result(sub["id"], prior)
                counts["model_errors"] += prior["status"] == "error"
                results.append(prior)
                continue
            reserved = False
            if sub["download_errors"]:
                result = _deferred(full, nails, model, "IMAGE_FETCH_FAILED")
            elif not full and not nails:
                result = score_pair(None, None, model)
                if person["photo_count"]:
                    result.update(status="error", error="IMAGE_FETCH_FAILED")
            elif not api_key and needs_openai_key(model):
                result = _deferred(full, nails, model, "OPENAI_API_KEY_MISSING")
            else:
                try:
                    with budget_guard:
                        if model in blocked_models:
                            result = _deferred(full, nails, model, blocked_models[model] + "_DEFERRED")
                            counts["deferred"] += 1
                        elif budget_failed.is_set():
                            raise OverBudget("Settlement unavailable")
                        else:
                            reservation_day = breaker.reserve(cost_usd=RESERVATION_USD[model])
                            reserved = True
                except OverBudget:
                    result = _deferred(full, nails, model, "OVER_DAILY_BUDGET")
                    counts["deferred"] += 1
                if reserved:
                    try:
                        result = score_pair(full, nails, model, api_key=api_key)
                    except Exception:
                        result = _deferred(full, nails, model, "SCORER_ERROR")
                        result.update(api_called=True, usage_known=False)
                    if result["api_called"] and result.get("error") in PROVIDER_LIMIT_ERRORS:
                        # Trip before persistence; already admitted workers may finish.
                        with budget_guard:
                            blocked_models.setdefault(model, result["error"])
            reports.save_model_result(sub["id"], result)
            counts["api_calls"] += bool(result["api_called"])
            counts["scored"] += bool(result["api_called"] and result["status"] != "error")
            counts["model_errors"] += result["status"] == "error"
            if reserved and result["usage_known"]:
                with budget_guard:
                    try:
                        breaker.settle(reserved_cost_usd=RESERVATION_USD[model],
                                       actual_cost_usd=float(Decimal(result["cost_usd"])), day=reservation_day)
                    except OverBudget:
                        budget_failed.set()
            results.append(result)
        if independent_review_sample(person["emp_id"], day) and (person.get("photo_count") or 0) > 0:
            # A single-model rerun must not downgrade an existing blind pair.
            # Routing may reuse the other model only for these exact photo bytes;
            # this lookup neither adds a paid call nor changes attempt history.
            for model in MODELS["both"]:
                if model not in {r["model"] for r in results}:
                    prior = _previous(sub["id"], model, fingerprint)
                    if prior:
                        results.append(prior)
        bucket = _review_bucket(results, person, day)
        reports.queue_case(sub["id"], bucket, day, evidence_id=evidence["id"])
        if bucket:
            counts["queued"] += 1
        return counts

    def merge_counts(counts: Counter) -> None:
        for key, count in counts.items():
            summary[key] += count

    pending = deque()
    seen_people = set()
    for city_id in ALL_CITY_IDS:
        if stop_on_provider_limit and blocked_models:
            break
        city = CITY_ID_TO_NAME.get(city_id, str(city_id))
        try:
            if client is None:
                raise RuntimeError("TOKEN_UNAVAILABLE")
            records = client.fetch_attendance_records(city_id, day)
            people = reports.normalize_attendance(records, day, city)
        except Exception:
            reports.save_attendance([], day=day, city=city, error="SCHEDULER_FETCH_FAILED")
            summary["city_errors"] += 1
            continue
        people = enrich_attendance(people)
        reports.save_attendance(people, day=day, city=city)
        summary["cities_fetched"] += 1
        seen_people.update(person["emp_id"] for person in people)
        summary["people"] = len(seen_people)
        if attendance_only:
            continue
        for person in people:
            if person["presence_status"] != "present" and person["photo_count"] == 0:
                continue
            # Backpressure bounds both paid work and retained photo bytes. The
            # Scheduler Requests Session stays exclusively on this coordinator.
            if len(pending) >= concurrency:
                merge_counts(pending.popleft().result())
            sub = _prepare_submission(person, _photo_urls(records, person, day, city), client)
            if concurrency == 1:
                merge_counts(process_person(person, sub))
                if stop_on_provider_limit and blocked_models:
                    break
            else:
                pending.append(executor.submit(process_person, person, sub))
        # Finish this city before any duplicate employee from another city is prepared.
        while pending:
            merge_counts(pending.popleft().result())
    summary["status"] = "partial" if summary["city_errors"] or summary["model_errors"] or budget_failed.is_set() else "ok"
    summary["report"] = reports.get_report(day, day)
    if out_dir:
        directory = Path(out_dir)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"netra-{day}.csv").write_text(reports.csv_report(summary["report"]), encoding="utf-8")
        (directory / f"netra-{day}.json").write_text(json.dumps(summary, default=str, indent=2) + "\n", encoding="utf-8")
    return summary


def run_audit(day: str | None = None, *, models: str = "both", attendance_only: bool = False,
              out_dir: str | None = None, retry_errors: bool = False, concurrency: int = 1,
              stop_on_provider_limit: bool = False) -> dict:
    day = date.fromisoformat(day or today_ist()).isoformat()
    if models not in MODELS:
        raise ValueError("models must be one of " + ", ".join(MODELS))
    if type(concurrency) is not int or not 1 <= concurrency <= CONFIG.max_concurrent:
        raise ValueError(f"concurrency must be between 1 and {CONFIG.max_concurrent}")
    if stop_on_provider_limit and (concurrency != 1 or models == "both"):
        raise ValueError("Provider recovery must use one serial model")
    with _job_lock() as acquired:
        if not acquired:
            return {"date": day, "status": "already_running"}
        # Executor shutdown joins every worker, including on an exception, before
        # leaving the job-lock context. Default serial mode never starts a thread.
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            return _run_locked(day, models, attendance_only, out_dir, retry_errors,
                               executor=executor, concurrency=concurrency,
                               stop_on_provider_limit=stop_on_provider_limit)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=None)
    parser.add_argument("--models", choices=MODELS, default="both")
    parser.add_argument("--attendance-only", action="store_true")
    parser.add_argument("--out-dir")
    parser.add_argument("--concurrency", type=int, default=1,
                        help="Concurrent FieldSpecialist audits (default 1; capped by MAX_CONCURRENT_API_CALLS)")
    parser.add_argument("--retry-errors", action="store_true",
                        help="Append a new paid attempt for cached errors; successful answers remain cached")
    args = parser.parse_args()
    result = run_audit(args.date, models=args.models, attendance_only=args.attendance_only,
                       out_dir=args.out_dir, retry_errors=args.retry_errors, concurrency=args.concurrency)
    print(json.dumps({key: value for key, value in result.items() if key != "report"}, default=str))
    return 1 if result["status"] == "partial" else 0


if __name__ == "__main__":
    raise SystemExit(main())
