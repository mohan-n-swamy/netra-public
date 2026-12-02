"""Resume cached audit gaps after provider credits return; notify #netra once daily.

Auth: existing scorer OPENAI_API_KEY and report SLACK_BOT_TOKEN. The first real
pending audit is the readiness probe: existing model, rubric, cache and cost ledger
apply. Serial execution lets the runner's provider breaker stop after one rejected
request. No synthetic probe, alternate model, batching or prompt changes are used.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile

from netra import audit_notify, audit_run
from netra.appearance import MODEL_LABELS, PAIR, PROVIDER_LIMIT_ERRORS, QUESTIONS, RUBRIC_VERSION, SLOT_MODELS
from netra.config import CONFIG
from netra.spend_quota import today_ist
from web import db

START_DATE = "2026-10-13"
# Any model of a slot completes it, so history audited by an older model is never re-bought.
# Older names stay accepted for saved recovery state and retry with the slot's current model.
MODEL_ARGUMENTS = {**{name: "chat" for name in SLOT_MODELS["chat"]},
                   **{name: "decisions" for name in SLOT_MODELS["decisions"]}}
_LOCK = 723184210
_SENT = {"sent", "already_sent", "reconciled_sent"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _lock():
    with db.conn() as connection:
        acquired = connection.execute("SELECT pg_try_advisory_lock(%s) AS acquired", (_LOCK,)).fetchone()["acquired"]
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute("SELECT pg_advisory_unlock(%s)", (_LOCK,))


def _audit_rows(start: str) -> list[dict]:
    """Current evidence only; archived successful audits/reviewer labels stay intact."""
    rows = db.fetchall("""SELECT s.id AS submission_id, e.id AS evidence_id,
        s.sub_date, wanted.model, m.error,
        COALESCE(m.status IN ('ok','missing_photos') AND m.api_called
                 AND m.answers ?& %s::text[], false) AS complete
        FROM netra.submission s JOIN netra.audit_evidence e ON e.id=s.current_evidence_id
        CROSS JOIN (VALUES (%s,%s::text[]),(%s,%s::text[])) wanted(model,names)
        LEFT JOIN LATERAL (SELECT status,api_called,answers,error FROM netra.model_audit
          WHERE submission_id=s.id AND model=ANY(wanted.names)
          AND rubric_version=e.rubric_version AND request_fingerprint=e.request_fingerprint
          ORDER BY (status IN ('ok','missing_photos') AND api_called) DESC, id DESC LIMIT 1) m ON true
        WHERE s.sub_date BETWEEN %s AND %s AND e.rubric_version=%s
          AND (e.full_image IS NOT NULL OR e.nails_image IS NOT NULL
               OR e.upload_facts->>'full_uploaded'='true' OR e.upload_facts->>'nails_uploaded'='true')
        ORDER BY wanted.model,s.sub_date,s.id,e.id""",
        ([q["name"] for q in QUESTIONS], PAIR[0], list(SLOT_MODELS["chat"]), PAIR[1], list(SLOT_MODELS["decisions"]),
         start, today_ist(), RUBRIC_VERSION))
    return [{**row, "sub_date": str(row["sub_date"])} for row in rows]


def _pending(rows: list[dict]) -> list[dict]:
    return [{key: row[key] for key in ("submission_id", "evidence_id", "sub_date", "model", "error")}
            for row in rows if not row["complete"]]


def _ordered(groups) -> list[tuple[str, str]]:
    """Chat slot before decisions, then by day."""
    return sorted({tuple(group) for group in groups}, key=lambda g: (MODEL_ARGUMENTS.get(g[0]) != "chat", g[1], g[0]))


def _groups(pending: list[dict]) -> list[tuple[str, str]]:
    return _ordered((row["model"], row["sub_date"]) for row in pending)


def _save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Same-directory replacement is atomic and the temporary file is mode0600.
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=path.name + ".", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(state, file, sort_keys=True, separators=(",", ":"))
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _read(path: Path) -> dict | None:
    if not path.exists():
        return None
    state = json.loads(path.read_text())
    if state.get("version") != 1 or not isinstance(state.get("required"), list):
        raise ValueError("Invalid recovery state")
    for model, day in state["required"]:
        if model not in MODEL_ARGUMENTS or date.fromisoformat(day).isoformat() != day:
            raise ValueError("Invalid recovery work")
    return state


def _notice(key: str, text: str, token: str) -> dict:
    try:
        return audit_notify.deliver_notice(key, text, token=token)
    except (audit_notify.SlackFailure, ValueError):
        # The delivery ledger retains whether retry is safe or requires readback.
        return {"status": "delivery_unconfirmed"}


def _reminder(pending: list[dict], token: str) -> dict | None:
    day = today_ist()
    blocked = any((row.get("error") or "").removesuffix("_DEFERRED") in PROVIDER_LIMIT_ERRORS
                  for row in pending)
    if not blocked:
        return None
    counts = Counter(row["model"] for row in pending)
    text = (f"Netra recovery pending — {day} IST\n"
            "The latest stored provider responses include a quota, credit or rate-limit rejection.\n"
            f"Outstanding model audits: {MODEL_LABELS[PAIR[0]]} {counts[PAIR[0]]}; "
            f"{MODEL_LABELS[PAIR[1]]} {counts[PAIR[1]]}.\n"
            "Please check OpenAI credits/limits and the AWS Bedrock budget/limits. Netra checks hourly and automatically resumes "
            "cached backfill when requests succeed. One real pending audit is the readiness check; "
            "its usage belongs to the normal audit cost ledger.\n"
            f"Reports: {audit_notify.REPORTS_URL}")
    return _notice("reminder:" + day, text, token)


def _finish(state: dict, rows: list[dict], path: Path, token: str) -> dict:
    if not state.get("completed_text"):
        counts = Counter(row["model"] for row in rows if row["complete"])
        pairs = Counter((row["submission_id"], row["evidence_id"]) for row in rows if row["complete"])
        state["completed_text"] = (
            f"Netra backfill recovered — snapshot {_now()}\n"
            f"Scope: current appearance evidence from {state['start_date']} through {today_ist()}.\n"
            f"Successful model audits: {MODEL_LABELS[PAIR[0]]} {counts[PAIR[0]]}; "
            f"{MODEL_LABELS[PAIR[1]]} {counts[PAIR[1]]}; "
            f"paired FieldSpecialist-days {sum(value == 2 for value in pairs.values())}.\n"
            "Outstanding model gaps in this evidence: 0. Requested retry runs completed successfully. "
            "This confirms audit coverage; reviewer decisions and model-quality comparison remain separate.\n"
            f"Reports and CSV: {audit_notify.REPORTS_URL}")
        _save(path, state)
    receipt = _notice("recovered:" + state["episode"], state["completed_text"], token)
    if receipt["status"] in _SENT:
        path.unlink(missing_ok=True)
    return {"status": "recovered" if receipt["status"] in _SENT else "notification_pending",
            "notification": receipt}


def run_recovery(*, start_date: str = START_DATE, state_path: Path | None = None,
                 token: str | None = None) -> dict:
    start_date = date.fromisoformat(start_date).isoformat()
    path = state_path or Path(CONFIG.database_path).with_name("quota-recovery.json")
    token = token if token is not None else os.environ.get("SLACK_BOT_TOKEN", "")
    with _lock() as acquired:
        if not acquired:
            return {"status": "already_running"}
        state = _read(path)
        if state and state.get("completed_text"):
            return _finish(state, [], path, token)
        rows = _audit_rows(state["start_date"] if state else start_date)
        pending = _pending(rows)
        if not pending and not state:
            return {"status": "idle", "pending": 0}
        if not state:
            manifest = {"version": 1, "start_date": start_date, "started_at": _now(),
                        "initial_pending": pending, "required": _groups(pending)}
            manifest["episode"] = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:24]
            state = manifest
        state["required"] = _ordered([*state["required"], *_groups(pending)])
        _save(path, state)  # Durable before the first paid request or notice.
        reminder = _reminder(pending, token)
        attempts = []
        for model, day in list(state["required"]):
            result = audit_run.run_audit(day, models=MODEL_ARGUMENTS[model], retry_errors=True,
                                         concurrency=1, stop_on_provider_limit=True)
            attempts.append({key: result[key] for key in
                             ("date", "status", "api_calls", "cached", "scored", "model_errors", "city_errors")
                             if key in result})
            if result["status"] != "ok":
                break  # Never advance another day/model after an unresolved run.
            state["required"] = [group for group in state["required"] if tuple(group) != (model, day)]
            _save(path, state)
        rows = _audit_rows(state["start_date"])
        pending = _pending(rows)
        if not pending and not state["required"]:
            return {**_finish(state, rows, path, token), "attempts": attempts}
        reminder = reminder or _reminder(pending, token)
        return {"status": "partial", "pending": len(pending), "attempts": attempts,
                "notification": reminder}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", default=START_DATE)
    parser.add_argument("--state-path", type=Path)
    args = parser.parse_args(argv)
    try:
        result = run_recovery(start_date=args.start_date, state_path=args.state_path)
    except Exception as exc:
        result = {"status": "error", "error": type(exc).__name__}
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] in {"partial", "notification_pending", "error"})


if __name__ == "__main__":
    raise SystemExit(main())
