"""Approved grooming exceptions (religious, ritual, medical), saved on the server (and in S3 through state_s3).

Before this, an exception lived only in the browser of the admin who entered it, so auditors did not see it
and Netra still failed the FieldSpecialist. Now one shared file, exceptions.json: everyone sees the same list, the
review screen shows the parameter as Exempt, and the AI routing ignores that parameter's checks for the
FieldSpecialist on those dates (ai_audit.review_bucket), so an exempt item never sends a case to the fail queue.

Keyed by employee id, not the Scheduler schedule id, so an exception holds across days.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading

import state_s3

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE = os.getenv("FRONTEND_V2_STATE") or os.path.join(ROOT, "data")
PATH = os.path.join(STATE, "exceptions.json")
TYPES = ("Religious", "Ritual", "Medical", "Other")
MAX_DAYS = 366
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
_lock = threading.Lock()

# Review row -> the rubric checks behind it. Same as ROWS in live.js; facial hair also takes the beard check.
PARAM_CHECKS = {
    "uniform": ["uf_not_ohl", "dress_stained", "dress_torn", "dress_frayed"],
    "ironed": ["dress_crumpled"],
    "pants": ["uf_not_ohl"],
    "bbe": ["jw_wrist"],
    "nails": ["nail_long", "nail_dirty", "nail_polish", "nail_henna"],
    "shoes": ["shoe_casual", "shoe_sandal", "shoe_colour", "polish_dirty", "polish_scuffed", "polish_torn"],
    "socks": ["sock_torn"],
    "jewellery": ["jw_ring", "jw_unprof"],
    "hair_m": ["head_hair_matted"],
    "hair_f": ["hair_loose", "head_hair_matted"],
    "facial_hair": ["face_hair_matted", "beard_unkempt"],
}


_cache: dict = {}


def all_() -> list[dict]:
    """Read once per change, not once per case: rebucket asks for every person on the day."""
    try:
        st = os.stat(PATH)
        key = (PATH, st.st_mtime_ns, st.st_size)
        if _cache.get("key") != key:
            with open(PATH) as fh:
                data = json.load(fh)
            _cache.update(key=key, data=data if isinstance(data, list) else [])
        return [dict(x) for x in _cache["data"]]
    except (FileNotFoundError, ValueError):
        return []


def _write(items: list[dict]) -> None:
    os.makedirs(STATE, exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(items, fh)
    os.replace(tmp, PATH)
    state_s3.push(PATH)


def _today() -> str:
    return dt.datetime.now(IST).date().isoformat()


def _emp(emp_id) -> str:
    return str(emp_id or "").removeprefix("scheduler:")  # ai_audit names a person with no employee id this way


def active(emp_id, date: str) -> list[dict]:
    e = _emp(emp_id)
    return [x for x in all_() if e and x["empId"] == e and x["from"] <= date <= x["to"]] if e else []


def exempt_checks(emp_id, date: str) -> set[str]:
    return {n for x in active(emp_id, date) for n in PARAM_CHECKS.get(x["paramId"], ())}


def apply(rules: dict, emp_id, date: str) -> dict:
    """The AI rules for this FieldSpecialist on this date: checks under an active exception are switched off."""
    off = exempt_checks(emp_id, date)
    return {**rules, "checks": {**(rules.get("checks") or {}), **{n: "off" for n in off}}} if off else rules


def _log(action: str, ex: dict, by: str) -> None:
    """Every edit and delete, with what it was, who changed it and when (exceptions.log.json beside the list)."""
    path = os.path.join(os.path.dirname(PATH), "exceptions.log.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path) as fh:
            log = json.load(fh)
    except (FileNotFoundError, ValueError):
        log = []
    log.append({"action": action, "by": by, "at": dt.datetime.now(IST).strftime("%Y-%m-%dT%H:%M"), "exception": ex})
    with open(path + ".tmp", "w") as fh:
        json.dump(log, fh)
    os.replace(path + ".tmp", path)
    state_s3.push(path)


def _fields(raw) -> tuple[dict | None, str | None]:
    """The editable part of an exception, checked. The FieldSpecialist (empId) is fixed once saved."""
    if not isinstance(raw, dict):
        return None, "Bad exception."
    s = lambda k, n=80: str(raw.get(k) or "").strip()[:n]  # noqa: E731
    try:
        frm, to = dt.date.fromisoformat(s("from")), dt.date.fromisoformat(s("to"))
    except ValueError:
        return None, "Pick a start date and a duration."
    if not s("empId") or s("paramId") not in PARAM_CHECKS or not s("approvedBy"):
        return None, "Fill FieldSpecialist, parameter, duration and approved by."
    if to < frm or (to - frm).days >= MAX_DAYS:
        return None, f"An exception can last 1 to {MAX_DAYS} days."
    return {"empId": s("empId"), "name": s("name"), "city": s("city"), "paramId": s("paramId"),
            "type": s("type") if s("type") in TYPES else "Other", "note": s("note", 200),
            "from": frm.isoformat(), "to": to.isoformat(), "approvedBy": s("approvedBy")}, None


def add(raw, by: str) -> dict:
    """Admin: save one exception. Returns {"ok", "exception"} or {"ok": False, "error", "code"}."""
    f, err = _fields(raw)
    if err:
        return {"ok": False, "error": err, "code": 400}
    now = dt.datetime.now(IST)
    ex = {"id": "ex" + now.strftime("%Y%m%d%H%M%S%f"), **f, "by": by, "at": now.strftime("%Y-%m-%dT%H:%M")}
    with _lock:
        items = all_()
        items.append(ex)
        _write(items)
    return {"ok": True, "exception": ex}


def end(ex_id: str, by: str) -> dict:
    """Admin: close an active exception yesterday, so marking starts again today."""
    with _lock:
        items = all_()
        ex = next((x for x in items if x["id"] == ex_id), None)
        if not ex:
            return {"ok": False, "error": "No such exception.", "code": 404}
        y = (dt.date.fromisoformat(_today()) - dt.timedelta(days=1)).isoformat()
        ex["to"], ex["endedBy"] = max(ex["from"], min(ex["to"], y)), by
        _write(items)
    return {"ok": True, "exception": ex}


def edit(ex_id: str, raw, by: str) -> dict:
    """Admin: change an exception's parameter, reason, dates or approver. The old version goes to the log."""
    with _lock:
        items = all_()
        ex = next((x for x in items if x["id"] == ex_id), None)
        if not ex:
            return {"ok": False, "error": "No such exception.", "code": 404}
        f, err = _fields({**(raw if isinstance(raw, dict) else {}), "empId": ex["empId"], "name": ex.get("name"), "city": ex.get("city")})
        if err:
            return {"ok": False, "error": err, "code": 400}
        _log("edit", dict(ex), by)
        ex.update(f, editedBy=by, editedAt=dt.datetime.now(IST).strftime("%Y-%m-%dT%H:%M"))
        _write(items)
    return {"ok": True, "exception": ex}


def remove(ex_id: str, by: str = "") -> dict:
    """Admin: delete an exception. It goes to the log first, so a mistaken delete can be traced and redone."""
    with _lock:
        items = all_()
        ex = next((x for x in items if x["id"] == ex_id), None)
        if not ex:
            return {"ok": False, "error": "No such exception.", "code": 404}
        _log("delete", ex, by)
        _write([x for x in items if x["id"] != ex_id])
    return {"ok": True}
