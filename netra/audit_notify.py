"""One dated Slack report with an attached CSV or authenticated download link."""
from __future__ import annotations

import argparse
import calendar
import hashlib
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from web import db
from web.audit_reporting import csv_report, get_report, slot_labels
from netra.appearance import SLOT_MODELS
from netra.cohorts import COHORTS

CHANNEL_ID = "C0000000000"
PILOT_START = "2026-10-09"
PILOT_END = "2026-10-13"
DELIVERY_ATTACHMENT = 1000
DELIVERY_LINK = 1010
REPORTS_URL = os.environ.get("NETRA_REPORTS_URL", "https://app.example.org/netra/reports").rstrip("/")


class SlackFailure(RuntimeError):
    """Sanitized provider error: never include a token or signed upload URL."""

    def __init__(self, message: str, *, outcome_unknown: bool = True):
        super().__init__(message)
        self.outcome_unknown = outcome_unknown


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(request: urllib.request.Request) -> bytes:
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=45) as response:
            if response.status != 200:
                raise SlackFailure(f"http_{response.status}")
            return response.read()
    except urllib.error.HTTPError as exc:
        retry = exc.headers.get("Retry-After", "unknown") if exc.code == 429 else None
        raise SlackFailure(f"http_{exc.code}" + (f"_retry_after_{retry}" if retry else ""),
                           outcome_unknown=exc.code not in {400, 401, 403, 404, 429}) from None
    except (urllib.error.URLError, OSError, TimeoutError):
        raise SlackFailure("transport_outcome_unknown") from None


def slack_api(method: str, token: str, payload: dict) -> dict:
    if method not in {"files.getUploadURLExternal", "files.completeUploadExternal", "files.info",
                      "auth.test", "chat.postMessage", "conversations.history"}:
        raise ValueError("Unsupported Slack method")
    url = "https://slack.com/api/" + method
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=utf-8"}
    if method in {"files.info", "conversations.history"}:
        request = urllib.request.Request(url + "?" + urllib.parse.urlencode(payload), headers=headers)
    else:
        request = urllib.request.Request(url, json.dumps(payload).encode(), headers, method="POST")
    try:
        result = json.loads(_request(request))
    except (ValueError, TypeError):
        raise SlackFailure("invalid_json_outcome_unknown") from None
    if not isinstance(result, dict) or result.get("ok") is not True:
        code = result.get("error", "invalid_response") if isinstance(result, dict) else "invalid_response"
        code = str(code) if str(code).replace("_", "").isalnum() else "invalid_response"
        rejected = isinstance(result, dict) and result.get("ok") is False and code in {
            "missing_scope", "invalid_auth", "not_authed", "token_expired", "token_revoked",
            "account_inactive", "not_in_channel", "channel_not_found", "is_archived", "no_permission",
            "access_denied", "restricted_action", "invalid_arguments", "invalid_arg_name",
            "invalid_charset", "invalid_form_data", "invalid_post_type", "no_text", "ratelimited",
            "rate_limited", "not_allowed_token_type", "ekm_access_denied"}
        raise SlackFailure(code, outcome_unknown=not rejected)
    return result


def upload_bytes(url: str, content: bytes) -> None:
    parsed = urllib.parse.urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname != "files.slack.com" or parsed.username
            or parsed.password or parsed.port not in (None, 443)):
        raise SlackFailure("invalid_upload_host")
    _request(urllib.request.Request(url, content, {"Content-Type": "application/octet-stream"}, method="POST"))


def _rate(value) -> str:
    return "unavailable" if value is None else f"{value:.2f}%"


def _human_period(start: str, end: str) -> str:
    def label(day):
        value = date.fromisoformat(day)
        return f"{value.day} {value:%b %Y}"
    return label(start) if start == end else f"{label(start)}–{label(end)}"


def _model_progress(report: dict) -> dict:
    from netra.appearance import QUESTIONS
    codes = {question["name"] for question in QUESTIONS}
    progress = dict(eligible=0, decisions=0, chat=0, paired=0, answers=0, matches=0, errors=set())
    def finished(result):
        return bool(result.get("api_called") and result.get("status") in {"ok", "missing_photos"}
                    and set(result.get("answers") or {}) == codes)
    for row in report["rows"]:
        if not (row.get("photo_count") or row.get("full_retrieved") or row.get("nails_retrieved")):
            continue
        progress["eligible"] += 1
        models = row.get("models", {})
        complete = {}
        for slot, names in SLOT_MODELS.items():
            present = [models[name] for name in names if name in models]
            complete[slot] = next((result for result in present if finished(result)), None)
            progress[slot] += complete[slot] is not None
            if complete[slot] is None:
                progress["errors"].update(str(r["error"]).removesuffix("_DEFERRED") for r in present if r.get("error"))
        if not all(complete.values()):
            continue
        left, right = complete["decisions"], complete["chat"]
        if (left.get("rubric_version"), left.get("request_fingerprint")) != (right.get("rubric_version"), right.get("request_fingerprint")):
            continue
        if not left.get("rubric_version") or not left.get("request_fingerprint"):
            continue
        progress["paired"] += 1
        progress["answers"] += len(codes)
        progress["matches"] += sum(left["answers"][code]["raw_verdict"] == right["answers"][code]["raw_verdict"] for code in codes)
    return progress


def summary_text(report: dict, *, city: str = "", hub: str = "", cumulative: dict | None = None,
                 delivery: str = "attachment") -> str:
    t, costs, coverage = (report[k] for k in ("totals", "costs", "coverage"))
    period = _human_period(report["start"], report["end"])
    progress = _model_progress(report)
    labels = report.get("model_labels") or slot_labels(())
    eligible, paired = progress["eligible"], progress["paired"]
    source_incomplete = coverage["status"] != "available" or bool(coverage.get("missing_source_days"))
    ai_incomplete = paired < eligible
    status = ("Incomplete — attendance data needs attention." if source_incomplete else
              "Incomplete — AI checks pending." if ai_incomplete else
              "AI checks complete — human review pending." if t["pending_review"] else
              "Complete — AI checks and required reviews finished." if eligible else
              "No uploaded photos to audit.")
    lines = [f"*Netra · {period} (IST)*", f"*{status}*"]
    if city or hub or report.get("cohort") or report.get("shifts"):
        scope = " / ".join(filter(None, (city, hub, report.get("cohort"), ", ".join(report.get("shifts", [])))))
        lines.append("Scope: " + html.escape(scope))
    if coverage["status"] == "unavailable":
        lines.append("On-duty and photo totals unavailable; attendance data is missing.")
    else:
        unit = "FieldSpecialist" if report["start"] == report["end"] else "FieldSpecialist-days"
        lines.append(f"On duty: {t['present']} {unit}" + (f" · attendance unknown: {t['unknown_presence']}" if t['unknown_presence'] else ""))
        lines.append(f"Photos from on-duty staff: 2 photos {t['present_uploaded_2']} · 1 photo {t['present_uploaded_1']} · none {t['present_uploaded_0']}")
        if source_incomplete:
            lines.append("Attendance data is incomplete; totals cover confirmed records only.")
    audit_unit = "staff with photos" if report["start"] == report["end"] else "FieldSpecialist-days with photos"
    reviewed_unit = "" if report["start"] == report["end"] else " FieldSpecialist-days"
    lines.append(f"AI completed ({audit_unit}): {labels['decisions']} {progress['decisions']}/{eligible} · {labels['chat']} {progress['chat']}/{eligible} · both {paired}/{eligible}")
    lines.append(f"Human reviewed: {t['reviewed']}{reviewed_unit} · " +
                 ("review queue updates as AI checks finish." if ai_incomplete or source_incomplete else
                  f"remaining flagged cases: {t['pending_review']}"))
    lines.append("Model match: " + (f"{100 * progress['matches'] / progress['answers']:.2f}% across {progress['answers']} checks from {paired} paired audits."
                                    if progress["answers"] else "N/A — no completed same-photo model pairs yet."))
    wins = report["metrics"]["disagreements_human"]
    if sum(wins[key] for key in ("decisions_wins", "chat_wins", "both_wrong")):
        lines.append(f"When models disagreed, reviewers favoured {labels['decisions']} {wins['decisions_wins']}, {labels['chat']} {wins['chat_wins']}; both wrong {wins['both_wrong']}; unresolved {wins['unresolved']}.")
    cities = {}
    for group in report.get("by_city_hub", []):
        cities[group["city"]] = cities.get(group["city"], 0) + group["present"]
    if cities and not source_incomplete:
        lines.append("On duty by city: " + " · ".join(f"{html.escape(name)} {count}" for name, count in sorted(cities.items())[:6]))
    if coverage.get("unknown_cohorts"):
        lines.append(f"Category unknown: {coverage['unknown_cohorts']} in this city/hub scope; excluded when a category filter is selected.")
    spend = Decimal(str(costs["total_usd"]))
    if spend > 0:
        qualifier = " (recorded lower bound)" if costs.get("unknown_cost_attempts") or costs.get("legacy_usage_unknown_audits") else ""
        lines.append(f"API charges made {period}: ${spend:f}{qualifier}. Backfilled audits may be charged on a different day.")
    errors = progress["errors"]
    if "OPENAI_CREDIT_BALANCE_EXHAUSTED" in errors:
        lines.append("Next: OpenAI credits were exhausted on the latest failed attempt. Top up if needed; Netra checks hourly and resumes automatically.")
    elif errors & {"OPENAI_INSUFFICIENT_QUOTA", "OPENAI_ORGANIZATION_SPEND_LIMIT_EXCEEDED", "OPENAI_PROJECT_SPEND_LIMIT_EXCEEDED", "OPENAI_ORGANIZATION_USAGE_LIMIT_EXCEEDED"}:
        lines.append("Next: OpenAI quota or spend limit blocked the latest attempt. Check billing limits; Netra checks hourly and resumes automatically.")
    elif "OPENAI_HTTP_429" in errors:
        lines.append("Next: OpenAI rejected requests with a limit error. Netra checks hourly and retries automatically.")
    elif source_incomplete:
        lines.append("Next: restore missing attendance data before treating anyone as a non-uploader.")
    elif ai_incomplete:
        lines.append("Next: finish the remaining AI checks before judging the model comparison.")
    elif t["pending_review"]:
        lines.append("Next: review the flagged cases in Netra.")
    if cumulative:
        cm = cumulative["metrics"]
        match = f"{_rate(cm['raw_agreement_pct'])} across {cm['paired_answers']} checks" if cm["paired_answers"] else "N/A — no paired checks"
        incomplete = cumulative["coverage"]["status"] != "available" or cumulative["coverage"].get("missing_source_days")
        lines.append(f"Pilot 9–13 Oct model match: {match}" + (" (incomplete coverage)." if incomplete else "."))
    query = ({"date": report["start"]} if report["start"] == report["end"] else
             {"period": "pilot"} if (report["start"], report["end"]) == (PILOT_START, PILOT_END) else
             {"start_date": report["start"], "end_date": report["end"]})
    query.update(city=city, hub=hub, cohort=report.get("cohort", ""))
    if report.get("shifts"):
        query["shifts"] = report["shifts"]
    encoded = urllib.parse.urlencode(query, doseq=True)
    lines.append(f"Full report: {REPORTS_URL}?" + encoded)
    if delivery == "link":
        lines.append(f"CSV (Netra sign-in required): {REPORTS_URL}.csv?" + encoded)
        key = _delivery_key(report, city, hub, CHANNEL_ID)
        lines.append("Report reference: netra-" + hashlib.sha256(key.encode()).hexdigest()[:24])
    else:
        lines.append("Attached CSV: FieldSpecialist results, individual checks and reviewer reasons.")
    return "\n".join(lines)


def _event(conn, delivery_id: int, state: str, file_id: str | None = None, error: str | None = None,
           message_ts: str | None = None) -> None:
    conn.execute("""INSERT INTO netra.audit_report_delivery_event (delivery_id,state,file_id,error,message_ts)
        VALUES (%s,%s,%s,%s,%s)""", (delivery_id, state, file_id, error, message_ts))
    conn.commit()


def _normal_message(text: str) -> str:
    # Slack may escape text and wrap bare links when it stores a message.
    return html.unescape(re.sub(r"<(https?://[^>|]+)(?:\|[^>]*)?>", r"\1", text))


def _find_message(snapshot: dict, prior: dict, token: str, identity: dict) -> str | None:
    expected = _normal_message(snapshot["summary_text"])
    query = {"channel": CHANNEL_ID, "limit": 100,
             "oldest": str(snapshot["created_at"].timestamp() - 60)}
    if prior.get("message_ts"):
        query.update(oldest=prior["message_ts"], latest=prior["message_ts"], inclusive="true", limit=1)
    # Bound recovery work; an incomplete/empty history never authorizes another post.
    cursors = set()
    for _ in range(5):
        result = slack_api("conversations.history", token, query)
        messages = result.get("messages")
        if not isinstance(messages, list):
            raise SlackFailure("invalid_history_response")
        for message in messages:
            if not isinstance(message, dict):
                continue
            ours = ((identity.get("user_id") and message.get("user") == identity["user_id"])
                    or (identity.get("bot_id") and message.get("bot_id") == identity["bot_id"]))
            ts = message.get("ts")
            if (ours and isinstance(ts, str) and re.fullmatch(r"\d+\.\d+", ts)
                    and (not prior.get("message_ts") or ts == prior["message_ts"])
                    and _normal_message(str(message.get("text", ""))) == expected):
                return ts
        metadata = result.get("response_metadata", {})
        if not isinstance(metadata, dict):
            raise SlackFailure("invalid_history_response")
        cursor = metadata.get("next_cursor")
        if prior.get("message_ts") or not isinstance(cursor, str) or not cursor or cursor in cursors:
            break
        cursors.add(cursor)
        query["cursor"] = cursor
    return None


def _deliver_link_snapshot(conn, snapshot: dict, prior: dict | None, token: str) -> dict:
    delivery_id = snapshot["id"]
    if prior and prior["state"] == "SENT":
        return {"status": "already_sent", "message_ts": prior["message_ts"]}
    reconciling = prior and prior["state"] in {"COMPLETING", "UNCERTAIN"}
    try:
        identity = slack_api("auth.test", token, {})
        if not identity.get("user_id") and not identity.get("bot_id"):
            raise SlackFailure("identity_receipt_missing", outcome_unknown=False)
    except SlackFailure as exc:
        _event(conn, delivery_id, "UNCERTAIN" if reconciling else "FAILED", error=str(exc),
               message_ts=prior.get("message_ts") if prior else None)
        raise
    if not reconciling:
        _event(conn, delivery_id, "COMPLETING")
        try:
            posted = slack_api("chat.postMessage", token,
                               {"channel": CHANNEL_ID, "text": snapshot["summary_text"],
                                "unfurl_links": False, "unfurl_media": False})
            ts = posted.get("ts")
            if posted.get("channel") != CHANNEL_ID or not isinstance(ts, str) or not re.fullmatch(r"\d+\.\d+", ts):
                raise SlackFailure("message_receipt_missing")
        except SlackFailure as exc:
            _event(conn, delivery_id, "UNCERTAIN" if exc.outcome_unknown else "FAILED", error=str(exc))
            raise
        # Preserve a successful receipt before readback: a failed read cannot permit a repost.
        _event(conn, delivery_id, "UNCERTAIN", message_ts=ts)
        prior = {"state": "UNCERTAIN", "message_ts": ts}
    try:
        ts = _find_message(snapshot, prior, token, identity)
    except SlackFailure as exc:
        return {"status": "uncertain", "message_ts": prior.get("message_ts"), "error": str(exc)}
    if ts:
        _event(conn, delivery_id, "SENT", message_ts=ts)
        return {"status": "reconciled_sent" if reconciling else "sent", "message_ts": ts}
    return {"status": "uncertain", "message_ts": prior.get("message_ts"),
            "error": "Check existing message before retrying delivery"}


def _deliver_snapshot(conn, snapshot: dict, prior: dict | None, token: str) -> dict:
    if snapshot.get("delivery_method_code", DELIVERY_ATTACHMENT) == DELIVERY_LINK:
        return _deliver_link_snapshot(conn, snapshot, prior, token)
    delivery_id = snapshot["id"]
    if prior and prior["state"] == "SENT":
        return {"status": "already_sent", "file_id": prior["file_id"]}
    if prior and prior["state"] in {"COMPLETING", "UNCERTAIN"}:
        # A lost completion response must never allocate and publish a second file.
        result = slack_api("files.info", token, {"file": prior["file_id"]})
        file = result.get("file", {})
        channels = set(file.get("channels", [])) | set(file.get("groups", []))
        for shares in file.get("shares", {}).values():
            if isinstance(shares, dict):
                channels.update(shares)
        if CHANNEL_ID in channels:
            _event(conn, delivery_id, "SENT", prior["file_id"])
            return {"status": "reconciled_sent", "file_id": prior["file_id"]}
        return {"status": "uncertain", "file_id": prior["file_id"], "error": "Check existing file before retrying delivery"}
    file_id = prior.get("file_id") if prior and prior["state"] == "UPLOADED" else None
    if file_id is None:
        try:
            allocation = slack_api("files.getUploadURLExternal", token,
                                   {"filename": snapshot["filename"], "length": len(snapshot["csv_bytes"])})
            file_id = allocation.get("file_id")
            if not isinstance(file_id, str) or not file_id.startswith("F") or not isinstance(allocation.get("upload_url"), str):
                raise SlackFailure("invalid_upload_response")
            upload_bytes(allocation["upload_url"], bytes(snapshot["csv_bytes"]))
            _event(conn, delivery_id, "UPLOADED", file_id)
        except SlackFailure as exc:
            _event(conn, delivery_id, "FAILED", error=str(exc))
            raise
    _event(conn, delivery_id, "COMPLETING", file_id)
    try:
        completed = slack_api("files.completeUploadExternal", token,
            {"files": [{"id": file_id, "title": snapshot["filename"]}], "channel_id": CHANNEL_ID,
             "initial_comment": snapshot["summary_text"]})
        if not any(f.get("id") == file_id for f in completed.get("files", []) if isinstance(f, dict)):
            raise SlackFailure("completion_receipt_missing")
    except SlackFailure as exc:
        _event(conn, delivery_id, "UNCERTAIN", file_id, str(exc))
        raise
    _event(conn, delivery_id, "SENT", file_id)
    return {"status": "sent", "file_id": file_id}


def _delivery_key(report: dict, city: str, hub: str, channel: str) -> str:
    cohort = report.get("cohort", "")
    # Preserve existing keys across delivery modes, including legacy all-cohort snapshots.
    return json.dumps([channel, report["start"], report["end"], city, hub] + ([cohort] if cohort else []), separators=(",", ":"))


def deliver(report: dict, *, token: str, city: str = "", hub: str = "", channel: str = CHANNEL_ID,
            cumulative: dict | None = None, delivery: str = "attachment") -> dict:
    if channel != CHANNEL_ID:
        raise ValueError("Only the authorized #netra channel is allowed")
    if not token:
        raise ValueError("SLACK_BOT_TOKEN is required")
    cohort = report.get("cohort", "")
    if cohort and cohort not in COHORTS:
        raise ValueError("Invalid cohort")
    if delivery not in {"attachment", "link"}:
        raise ValueError("Invalid delivery method")
    key = _delivery_key(report, city, hub, channel)
    return _deliver_frozen(key, token=token,
        text=summary_text(report, city=city, hub=hub, cumulative=cumulative, delivery=delivery),
        filename=f"netra-{report['start']}-{report['end']}.csv",
        content=csv_report(report).encode("utf-8-sig"),
        method=DELIVERY_LINK if delivery == "link" else DELIVERY_ATTACHMENT)


def deliver_notice(key: str, text: str, *, token: str) -> dict:
    """Freeze a named #netra notice and reuse the report receipt/reconciliation ledger."""
    if not token:
        raise ValueError("SLACK_BOT_TOKEN is required")
    identity = json.dumps([CHANNEL_ID, "quota-recovery", key], separators=(",", ":"))
    reference = hashlib.sha256(identity.encode()).hexdigest()[:24]
    return _deliver_frozen(identity, token=token,
        text=text + "\nNotice reference: netra-" + reference,
        filename="netra-quota-recovery.txt", content=b"", method=DELIVERY_LINK)


def _deliver_frozen(key: str, *, token: str, text: str, filename: str,
                    content: bytes, method: int) -> dict:
    lock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
    with db.conn() as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(%s) AS acquired", (lock,)).fetchone()["acquired"]:
            return {"status": "already_running"}
        conn.execute("""INSERT INTO netra.audit_report_delivery
            (delivery_key,channel_id,summary_text,filename,csv_bytes,delivery_method_code) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT (delivery_key) DO NOTHING""", (key, CHANNEL_ID,
            text, filename, content, method))
        conn.commit()
        snapshot = conn.execute("SELECT * FROM netra.audit_report_delivery WHERE delivery_key=%s", (key,)).fetchone()
        prior = conn.execute("""SELECT * FROM netra.audit_report_delivery_event
            WHERE delivery_id=%s ORDER BY id DESC LIMIT 1""", (snapshot["id"],)).fetchone()
        return _deliver_snapshot(conn, snapshot, prior, token)


def period_dates(day: str | None, month: str | None) -> tuple[str, str]:
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    if day is not None:
        selected = today if day == "today" else today - timedelta(days=1) if day == "yesterday" else date.fromisoformat(day)
        return selected.isoformat(), selected.isoformat()
    if month == "previous":
        month = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    first = date.fromisoformat(str(month) + "-01")
    return first.isoformat(), first.replace(day=calendar.monthrange(first.year, first.month)[1]).isoformat()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    period = parser.add_mutually_exclusive_group(required=True)
    period.add_argument("--date", help="YYYY-MM-DD, today or yesterday (IST)")
    period.add_argument("--month", help="YYYY-MM or previous (IST)")
    parser.add_argument("--city", default="")
    parser.add_argument("--hub", default="")
    parser.add_argument("--cohort", choices=COHORTS, default="")
    parser.add_argument("--delivery", choices=("attachment", "link"), default="attachment",
                        help="CSV attachment (files:write) or authenticated CSV link (chat:write)")
    parser.add_argument("--send", action="store_true", help="Publish to authorized #netra; default previews only")
    args = parser.parse_args(argv)
    try:
        start, end = period_dates(args.date, args.month)
        report = get_report(start, end, city=args.city, hub=args.hub, cohort=args.cohort)
        cumulative = get_report(PILOT_START, min(end, PILOT_END), city=args.city, hub=args.hub, cohort=args.cohort) if args.date and end >= PILOT_START else None
        if not args.send:
            print(summary_text(report, city=args.city, hub=args.hub, cumulative=cumulative, delivery=args.delivery))
            print(json.dumps({"status": "preview", "csv_rows": len(report["rows"]), "channel": CHANNEL_ID}))
            return 0
        outcome = deliver(report, token=os.environ.get("SLACK_BOT_TOKEN", ""), city=args.city, hub=args.hub,
                          cumulative=cumulative, delivery=args.delivery)
        print(json.dumps(outcome))
        return 0 if outcome["status"] in {"sent", "already_sent", "reconciled_sent"} else 1
    except (ValueError, SlackFailure) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
