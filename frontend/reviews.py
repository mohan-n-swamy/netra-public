"""Auditor reviews for review-v2, saved on the server (and in S3 through state_s3).

Before this, a locked review lived only in the auditor's browser, so calibration, the AI scorecard and
penalty write-back had nothing to work from. One file per audit date: reviews/<date>.json, keyed by the
browser's audit id ("<date>-s<schedId>"). A lock is final: a second lock on the same case is refused.

One selfie, one reviewer: the first auditor to open a case holds it (reviews/<date>.claims.json) and it is
never handed to someone else. An admin can release a case that was opened but not locked. The exception is
the blind calibration sample: both auditors mark it, each without seeing the other's calls, so the
dashboard can show how often the two auditors agree.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading

import ai_audit  # restores state from S3 on a fresh pod before anything here reads or writes
import state_s3

DIR = os.path.join(ai_audit.STATE, "reviews")
VERDICTS = ("pass", "fail", "cant")
_ID = re.compile(r"^(\d{4}-\d{2}-\d{2})-s\d{1,12}$")
_lock = threading.Lock()
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
MAX_DAYS = 31


def _path(date: str) -> str:
    dt.date.fromisoformat(date)  # no path tricks through the date
    return os.path.join(DIR, f"{date}.json")


def for_date(date: str) -> dict:
    try:
        with open(_path(date)) as fh:
            return json.load(fh)
    except (FileNotFoundError, ValueError):
        return {}


def _write(path: str, data: dict) -> None:
    os.makedirs(DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)
    state_s3.push(path)


def _claims_path(date: str) -> str:
    return _path(date)[:-5] + ".claims.json"


def claims_for(date: str) -> dict:
    try:
        with open(_claims_path(date)) as fh:
            return json.load(fh)
    except (FileNotFoundError, ValueError):
        return {}


def is_double(audit_id: str) -> bool:
    """A blind-sample case (bucket control_pass): both auditors review it."""
    date, sid = audit_id.split("-s")[0][:10], audit_id.rsplit("-s", 1)[1]
    return (ai_audit.results(date).get(sid) or {}).get("bucket") == "control_pass"


def _holders(c: dict | None) -> list[dict]:
    return [h for h in (c, (c or {}).get("second")) if h]


def _stamp(email: str, name: str) -> dict:
    return {"by": name, "email": email, "at": dt.datetime.now(IST).strftime("%Y-%m-%dT%H:%M")}


def claim(audit_id: str, email: str, name: str) -> dict:
    """An auditor opens a case. Returns {"ok", "claim", "code"}; 409 if another auditor holds it."""
    m = _ID.match(audit_id or "")
    if not m:
        return {"ok": False, "error": "Bad case id.", "code": 400}
    date = m.group(1)
    with _lock:
        cl = claims_for(date)
        c = cl.get(audit_id)
        if any(h["email"] == email for h in _holders(c)):
            return {"ok": True, "claim": c, "code": 200}
        if c is None:
            cl[audit_id] = _stamp(email, name)
        elif "second" not in c and is_double(audit_id):
            c["second"] = _stamp(email, name)
        else:
            return {"ok": False, "claim": c, "error": f"{c['by']} is already reviewing this selfie.", "code": 409}
        _write(_claims_path(date), cl)
        return {"ok": True, "claim": cl[audit_id], "code": 200}


def release(audit_id: str) -> dict:
    """Admin: free a case that was opened but not locked, so another auditor can take it."""
    m = _ID.match(audit_id or "")
    if not m:
        return {"ok": False, "error": "Bad case id.", "code": 400}
    date = m.group(1)
    with _lock:
        cl, rv = claims_for(date), for_date(date).get(audit_id) or {}
        c = cl.get(audit_id)
        if not c:
            return {"ok": True, "claim": None, "code": 200}
        done = {h.get("email") for h in _holders(rv)}
        keep = [h for h in _holders(c) if h["email"] in done]  # a lock is final; only an open hold is released
        if keep:
            cl[audit_id] = {k: v for k, v in keep[0].items() if k != "second"}
            if len(keep) > 1:
                cl[audit_id]["second"] = keep[1]
        else:
            cl.pop(audit_id)
        _write(_claims_path(date), cl)
        return {"ok": True, "claim": cl.get(audit_id), "code": 200}


def _clean(review) -> tuple[dict | None, str | None]:
    if not isinstance(review, dict) or not isinstance(review.get("verdicts"), dict) or not review["verdicts"]:
        return None, "A review needs at least one marked row."
    verdicts = {}
    for pid, v in review["verdicts"].items():
        if not isinstance(pid, str) or len(pid) > 40 or not isinstance(v, dict) or v.get("v") not in VERDICTS:
            return None, f"Bad mark for {str(pid)[:40]}."
        verdicts[pid] = {k: v[k] for k in ("v", "reasons", "cantReason", "other") if k in v}
    comment = str(review.get("comment") or "")[:2000]
    out = {"verdicts": verdicts, "comment": comment}
    who = review.get("who")  # the FieldSpecialist, so multi-day calibration can name them without Scheduler
    if isinstance(who, dict):
        out["who"] = {k: str(who[k])[:80] for k in ("name", "empId", "city", "category") if who.get(k)}
    if len(json.dumps(out)) > 20000:
        return None, "Review too large."
    return out, None


def save(audit_id: str, review, email: str, name: str) -> dict:
    """Lock one review. Returns {"ok": True, "review": ...} or {"ok": False, "error": ..., "code": ...}."""
    m = _ID.match(audit_id or "")
    if not m:
        return {"ok": False, "error": "Bad case id.", "code": 400}
    date = m.group(1)
    clean, err = _clean(review)
    if err:
        return {"ok": False, "error": err, "code": 400}
    now = dt.datetime.now(IST)
    rec = {**clean, "by": name, "email": email, "at": now.strftime("%Y-%m-%dT%H:%M"),
           "locked": True, "saved_at": now.isoformat(timespec="seconds")}
    if isinstance(review, dict) and isinstance(review.get("at"), str) and len(review["at"]) <= 20:
        rec["at"] = review["at"]  # when the auditor locked it (an earlier lock uploaded later keeps its time)
    with _lock:
        day, cl = for_date(date), claims_for(date)
        c = cl.get(audit_id)
        held = [h["email"] for h in _holders(c)]
        first = day.get(audit_id)
        mine = next((r for r in _holders(first) if r.get("email") == email), None)
        if mine:  # an upload retry is fine; a changed lock is not
            same = mine.get("verdicts") == clean["verdicts"]
            return {"ok": same, "review": mine, "error": None if same else "You already locked this selfie.", "code": 200 if same else 409}
        double = is_double(audit_id)
        if c and email not in held and (len(held) > 1 or not double):
            return {"ok": False, "error": f"{c['by']} is reviewing this selfie.", "code": 409}
        if first and (not double or "second" in first):
            return {"ok": False, "review": first, "error": "Already locked by " + first.get("by", "someone"), "code": 409}
        if first:
            first["second"] = rec  # the other auditor's blind review of a calibration-sample case
        else:
            day[audit_id] = rec
        if email not in held:  # a lock made before claims existed holds the case too
            if c is None:
                cl[audit_id] = _stamp(email, name)
            else:
                c["second"] = _stamp(email, name)
            _write(_claims_path(date), cl)
        _write(_path(date), day)
    return {"ok": True, "review": rec}


def _ai_slim(rec: dict) -> dict:
    """Only what the browser needs to rebuild Netra's per-row answer (live.js aiFor)."""
    keep = ("verdict", "raw_verdict", "review_only")
    models = {m: {"api_called": r.get("api_called"), "status": r.get("status"),
                  "answers": {n: {k: a.get(k) for k in keep} for n, a in (r.get("answers") or {}).items()}}
              for m, r in (rec.get("models") or {}).items()}
    beard = rec.get("beard") or None
    return {"models": models, "bucket": rec.get("bucket"),
            "beard": {"raw_verdict": beard.get("raw_verdict"), "error": beard.get("error")} if beard else None}


def calibration(frm: str, to: str) -> dict:
    """Admin: locked reviews over a date range, with Netra's answers for those cases only (no photos)."""
    a, b = dt.date.fromisoformat(frm), dt.date.fromisoformat(to)
    if b < a or (b - a).days >= MAX_DAYS:
        raise ValueError(f"Pick up to {MAX_DAYS} days.")
    days = []
    for k in range((b - a).days + 1):
        date = (a + dt.timedelta(days=k)).isoformat()
        rv = for_date(date)
        if not rv:
            continue
        res, rules = ai_audit.results(date), ai_audit.current_rules()
        ai = {i.rsplit("-s", 1)[1]: _ai_slim(ai_audit.shown(res[i.rsplit("-s", 1)[1]], rules)) for i in rv if i.rsplit("-s", 1)[1] in res}
        days.append({"date": date, "reviews": rv, "ai": ai})
    return {"ok": True, "from": frm, "to": to, "days": days}
