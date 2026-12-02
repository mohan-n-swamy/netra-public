#!/usr/bin/env python3
"""Local server for the Netra front end: serves the app and pulls grooming selfies from Scheduler.

    python3 server.py            # then open http://127.0.0.1:8790

Routes
  GET  /api/status             {connected, until, hours_left, set_by}  shared token for every reviewer
  POST /api/token              {"token": "<Scheduler AUTH_TOKEN>", "set_by"?}  -> secrets/ (+ S3 when enabled)
  GET  /api/day?date=YYYY-MM-DD  one day's roster + selfie links for every city
  GET  /api/img?u=<signed url>   proxies one selfie (media.ops.example.org only)
  GET  /api/me                 who is signed in: {email, name, admin, superAdmin, auditor}
  GET  /api/settings           shared settings (fail reasons, cut-offs, gate, recipients)
  POST /api/settings           save shared settings (admins only)
  POST /api/ai/rules           save AI routing rules (super admins only; history kept)
  POST /api/ai/rules/preview   counts under proposed rules, no AI calls (super admins only)

Sign-in: behind the login gateway (NETRA_BEHIND_LOGIN=1) the user is the X-Auth-Email header, as in
Netra's web/app.py (with the X-Internal-Key check when NETRA_INTERNAL_KEY is set). Run locally, the user
is NETRA_DEV_EMAIL or access.json "localUser". Roles come from access.json.

Scheduler call and parsing follow Netra's netra/scheduler_client.py (live branch feat/audit-quality-reports):
  GET /api/v1/task/dashboard/attendance?city_id&start_date&end_date&att_type=1
Scheduler has no password login, so the token is the ~24h AUTH_TOKEN from a signed-in Scheduler tab.
Standard library only.
"""

from __future__ import annotations

import base64
import concurrent.futures as cf
import datetime as dt
import hmac
import http.server
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import ai_audit
import exceptions
import nails
import reviews
import state_s3

ROOT = os.path.dirname(os.path.abspath(__file__))
# On app-ops-cluster the image is read-only; writable state lives under /app/data (emptyDir).
STATE = os.getenv("FRONTEND_V2_STATE") or os.path.join(ROOT, "data")
SECRETS = os.path.join(os.getenv("FRONTEND_V2_STATE") or ROOT, "secrets")
# SCHEDULER_TOKEN_FILE can point at the VoC workbench token (/opt/voc-ct/scheduler_token.json, same
# {token, saved_at} format), which its harvest timer renews every 12h — then no paste is needed.
TOKEN_FILE = os.getenv("SCHEDULER_TOKEN_FILE") or os.path.join(SECRETS, "scheduler_token.json")
# Browser-facing prefix when hosted at voc.ops.example.org/netra/review-v2/ (nginx strips /netra).
PUBLIC_PREFIX = os.getenv("FRONTEND_V2_PUBLIC_PREFIX", "").rstrip("/")
API = os.getenv("SCHEDULER_API_BASE", "https://scheduler-api.ops.example.org").rstrip("/")
PORT = int(os.getenv("PORT", "8790"))
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

# Scheduler city_id -> city name used in the UI. Verified mapping from Netra config.py (7 is Mumbai, not BLR).
CITY_IDS = {1: "Bengaluru", 2: "Delhi NCR", 3: "Delhi NCR", 5: "Hyderabad", 7: "Mumbai", 10: "Pune"}
MEDIA_HOSTS = ("media.ops.example.org",)
FULL_LABELS = ("full grooming", "full body")
CLOSE_LABELS = ("finger nail", "nail", "face close")
SHIFTS = ("S1", "S2", "S3", "P1", "P2")  # Scheduler attendance[].shift_label, used as is (as web/audit_reporting.py)
MORE_PHOTOS = 6
MAX_IMG = 25 * 1024 * 1024
ACCESS_FILE = os.path.join(ROOT, "access.json")
SETTINGS_FILE = os.path.join(STATE, "settings.json")
BEHIND_LOGIN = os.getenv("NETRA_BEHIND_LOGIN") == "1"
INTERNAL_KEY = os.getenv("NETRA_INTERNAL_KEY", "")
HEADERS = {"Origin": "https://scheduler.ops.example.org", "Referer": "https://scheduler.ops.example.org/"}


class TokenExpired(Exception):
    pass


# ---------- token ----------
def _claims(tok):
    try:
        part = tok.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except Exception:
        return {}


def _until(tok, saved_at):
    exp = _claims(tok).get("exp")
    cap = saved_at + 24 * 3600
    return min(float(exp), cap) if isinstance(exp, (int, float)) else cap


def save_token(raw, set_by: str = "unknown"):
    """Persist one shared Scheduler JWT. Every reviewer reads the same file (and S3 mirror)."""
    tok = (raw or "").strip().strip('"').strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    if not tok.startswith("eyJ") or tok.count(".") != 2:
        return {"ok": False, "error": "That is not a Scheduler AUTH_TOKEN. It should start with eyJ."}
    now = time.time()
    if _until(tok, now) <= now:
        return {"ok": False, "error": "That token has already expired. Sign in to Scheduler again and copy a fresh one."}
    os.makedirs(SECRETS, mode=0o700, exist_ok=True)
    tmp = TOKEN_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"token": tok, "saved_at": now, "set_by": (set_by or "unknown").strip() or "unknown"}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, TOKEN_FILE)
    state_s3.push(TOKEN_FILE)
    return {"ok": True, **status()}


def _token_from_netra_store():
    """Reuse the scorer/webapp token on S3 (jwt / set_at), if this process has it."""
    try:
        from web.token_store import _read_raw, TOKEN_TTL_SECONDS
        data = json.loads(_read_raw() or "{}")
        jwt = data.get("jwt") or ""
        set_at = float(data.get("set_at") or 0)
        if jwt.startswith("eyJ") and (time.time() - set_at) < TOKEN_TTL_SECONDS:
            return jwt, set_at
    except Exception:
        return None, 0
    return None, 0


def load_token():
    try:
        rec = json.load(open(TOKEN_FILE))
    except Exception:
        rec = {}
    tok = rec.get("token") or ""
    saved_at = float(rec.get("saved_at") or 0)
    if tok.startswith("eyJ") and _until(tok, saved_at) > time.time():
        return tok
    jwt, _ = _token_from_netra_store()
    return jwt or None


def status():
    try:
        rec = json.load(open(TOKEN_FILE))
    except Exception:
        rec = {}
    tok = rec.get("token") or ""
    saved_at = float(rec.get("saved_at") or 0)
    set_by = rec.get("set_by") or ""
    if not (tok and _until(tok, saved_at) > time.time()):
        jwt, set_at = _token_from_netra_store()
        tok, saved_at = (jwt or ""), set_at
        if jwt and not set_by:
            set_by = "netra-store"
    until = _until(tok, saved_at) if tok else 0
    ok = bool(tok) and until > time.time()
    hours_left = round((until - time.time()) / 3600, 1) if ok else 0.0
    return {
        "connected": ok,
        "until": dt.datetime.fromtimestamp(until, IST).strftime("%d %b %H:%M") if ok else "",
        "hours_left": hours_left,
        "set_by": set_by if ok else "",
    }


# ---------- Scheduler ----------
def _get(url, tok, accept_json=True):
    req = urllib.request.Request(url, headers={**HEADERS, "Authorization": f"Bearer {tok}"})
    try:
        return urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise TokenExpired(str(e.code))
        raise


def _hhmm(ts):
    """Scheduler timestamp -> IST HH:MM. Accepts ISO strings or epoch seconds/ms."""
    if ts in (None, ""):
        return ""
    try:
        if isinstance(ts, (int, float)) or str(ts).isdigit():
            n = float(ts)
            d = dt.datetime.fromtimestamp(n / 1000 if n > 1e11 else n, IST)
        else:
            d = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            d = d.astimezone(IST) if d.tzinfo else d
        return d.strftime("%H:%M")
    except Exception:
        return ""


def fetch_city(city_id, date, tok):
    qs = urllib.parse.urlencode({"city_id": city_id, "start_date": date, "end_date": date, "att_type": 1})
    with _get(f"{API}/api/v1/task/dashboard/attendance?{qs}", tok) as r:
        data = json.load(r)
    out = []
    if not isinstance(data, dict):
        return out
    for sid, rec in data.items():
        if not isinstance(rec, dict):
            continue
        rows = [x for x in rec.get("attendance") or [] if isinstance(x, dict) and x.get("calendar_date") == date]
        if not rows:
            continue  # not on the roster this day
        # One case per FieldSpecialist per day. Netra scores the first full-body + close-up pair; photos from the
        # FieldSpecialist's other shifts that day go in "more", so the auditor sees every shift's upload.
        given, first, more, shifts, seen = False, {}, [], [], set()
        for row in rows:
            given = given or bool(row.get("attendance_given"))
            at = _hhmm(row.get("attendance_given_at"))
            label = row.get("shift_label")
            shift = label if isinstance(label, str) and label in SHIFTS else None
            if shift and shift not in shifts:
                shifts.append(shift)
            for doc in row.get("docs") or []:
                if not isinstance(doc, dict) or not doc.get("url") or doc["url"] in seen:
                    continue
                text = str(doc.get("text") or "").lower()
                kind = "Full body" if any(l in text for l in FULL_LABELS) else "Close-up" if any(l in text for l in CLOSE_LABELS) else None
                if not kind:
                    continue
                seen.add(doc["url"])
                photo = {"kind": kind, "url": f"{PUBLIC_PREFIX}/api/img?" + urllib.parse.urlencode({"u": doc["url"]}),
                         "at": at, "shift": shift, "src": doc["url"]}
                if kind not in first:
                    first[kind] = photo
                elif len(more) < MORE_PHOTOS:
                    more.append(photo)
        out.append({
            "schedId": str(rec.get("id") or sid), "empId": str(rec.get("emp_id") or ""), "name": str(rec.get("name") or "").strip(),
            "city": CITY_IDS[city_id], "cityId": city_id, "given": given, "shifts": shifts,
            "photos": [first[k] for k in ("Full body", "Close-up") if k in first], "more": more,
        })
    return out


_DAY = {}  # date -> people (with signed src links), kept server-side for the AI run


def day_for_browser(date, with_why=False):
    """Fresh roster + cached AI results. Signed source links never leave the server."""
    d = fetch_day(date)
    _DAY[date] = d["people"]
    ai = ai_audit.rebucket(ai_audit.results(date), d["people"], date)  # current AI rules
    rules = ai_audit.current_rules()
    nosrc = lambda phs: [{k: v for k, v in ph.items() if k != "src"} for ph in phs or []]  # noqa: E731
    people = [{**p, "photos": nosrc(p["photos"]), "more": nosrc(p.get("more")), "ai": ai_audit.shown(ai.get(p["schedId"]), rules)}
              for p in d["people"]]
    # The AI panel is for admins only: auditors get no AI counts, breakdown or rules.
    st = ai_audit.status(date, sum(1 for p in d["people"] if p["photos"] and p["schedId"] not in ai), with_why, d["people"]) if with_why else {}
    if with_why:
        st["auto"] = autorun_info()
    return {**d, "people": people, "aiStatus": st, "reviews": reviews.for_date(date), "claims": reviews.claims_for(date),
            "exceptions": exceptions.all_()}


def exception_action(body: dict, email: str) -> dict:
    """Admin: add, edit, end or delete an approved exception. The AI routing reads them on the next day load."""
    act = body.get("action")
    if act == "add":
        return exceptions.add(body.get("exception"), email)
    if act == "end":
        return exceptions.end(str(body.get("id") or ""), email)
    if act == "edit":
        return exceptions.edit(str(body.get("id") or ""), body.get("exception"), email)
    if act == "remove":
        return exceptions.remove(str(body.get("id") or ""), email)
    return {"ok": False, "error": "Unknown action.", "code": 400}


def fetch_day(date):
    tok = load_token()
    if not tok:
        raise TokenExpired("no token")
    people, errors = [], []
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_city, cid, date, tok): cid for cid in CITY_IDS}
        for fut in cf.as_completed(futs):
            try:
                people += fut.result()
            except TokenExpired:
                raise
            except Exception as e:  # one city failing should not hide the others
                errors.append(f"{CITY_IDS[futs[fut]]} (city {futs[fut]}): {type(e).__name__}")
    return {"date": date, "people": sorted(people, key=lambda p: (p["city"], p["name"])), "errors": errors}


def fetch_image(url):
    """Signed media URL -> (bytes, content type). Host allowlist, no redirects, image only, size cap."""
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or (u.hostname or "") not in MEDIA_HOSTS:
        raise ValueError("host not allowed")
    tok = load_token()
    if not tok:
        raise TokenExpired("no token")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(url, headers={**HEADERS, "Authorization": f"Bearer {tok}"})
    with opener.open(req, timeout=30) as r:
        ctype = (r.headers.get("Content-Type") or "").lower()
        if not ctype.startswith("image/"):
            raise ValueError(f"not an image ({ctype})")
        body = r.read(MAX_IMG + 1)
        if len(body) > MAX_IMG:
            raise ValueError("image too large")
        return body, ctype


# ---------- automatic AI audit ----------
# Every AUTORUN_MINUTES the server scores the day's new selfies by itself (no button). Selfies already
# scored are skipped, so running often costs no more than once a day. Spend stops at the daily cap.
AUTORUN_MINUTES = int(os.getenv("NETRA_AI_AUTORUN_MINUTES", "30"))
DAILY_CAP_USD = float(os.getenv("NETRA_AI_DAILY_CAP_USD", "20"))
_AUTO = {"on": False, "every_min": AUTORUN_MINUTES, "cap_usd": DAILY_CAP_USD, "last_at": None, "last_started": 0, "note": ""}


def autorun_info():
    return {k: v for k, v in _AUTO.items()}


def autorun_once(date):
    """Score this date's not-yet-scored selfies, within what is left of the daily cap."""
    if not ai_audit.load_key() and ai_audit.needs_key(ai_audit.current_rules()):
        return "No OpenAI key saved."
    left = DAILY_CAP_USD - ai_audit.status(date)["spent_usd"]
    n = int(left / ai_audit.COST_PER_SELFIE)
    if n <= 0:
        return f"Daily cap of ${DAILY_CAP_USD:g} reached for {date}."
    try:
        people = fetch_day(date)["people"]
    except TokenExpired:
        return "Scheduler token expired: waiting for the next token renewal."
    _DAY[date] = people
    res = ai_audit.start(date, people, fetch_image, limit=n)
    if not res.get("ok"):
        return f"Not started: {res.get('error')}"
    return "Already running." if res.get("already") else f"Started on {res.get('total', 0)} new selfies."


# ---------- nails check trial: run the new nails check on selfies auditors already locked ----------
# Paid (about $0.007 a selfie) and super admin only. It adds models["nails-1"] to stored records; whether it
# counts for routing is the AI rule "Nails check" (off by default), so a trial changes no queue by itself.
_NTRIAL: dict = {"running": False}
NAIL_ROWS = ("nail_long", "nail_dirty", "nail_polish", "nail_henna")


def _days(frm: str, to: str) -> list[str]:
    a, b = dt.date.fromisoformat(frm), dt.date.fromisoformat(to)
    if b < a or (b - a).days >= reviews.MAX_DAYS:
        raise ValueError(f"Pick up to {reviews.MAX_DAYS} days.")
    return [(a + dt.timedelta(days=k)).isoformat() for k in range((b - a).days + 1)]


def nails_trial_start(frm: str, to: str, limit: int) -> dict:
    try:
        days = _days(frm, to)
    except ValueError as e:
        return {"ok": False, "error": str(e), "code": 400}
    limit = max(1, min(int(limit or 0), 3000))
    todo = []
    for d in days:
        res = ai_audit.results(d)
        todo += [(d, i.rsplit("-s", 1)[1]) for i in reviews.for_date(d)
                 if i.rsplit("-s", 1)[1] in res and nails.VERSION not in (res[i.rsplit("-s", 1)[1]].get("models") or {})]
    todo = todo[:limit]
    with ai_audit._lock:
        if _NTRIAL.get("running"):
            return {"ok": True, "already": True, "trial": dict(_NTRIAL)}
        _NTRIAL.clear()
        _NTRIAL.update(running=True, done=0, total=len(todo), failed=0, spent_usd=0.0, error="", dates=f"{frm} to {to}")

    def run():
        try:
            by_day: dict = {}
            for d, sid in todo:
                if d not in by_day:
                    by_day[d] = {p["schedId"]: p for p in fetch_day(d)["people"]}
                p = by_day[d].get(sid)
                try:
                    kinds = {ph["kind"]: ph for ph in (p or {}).get("photos") or []}
                    full = fetch_image(kinds["Full body"]["src"])[0] if "Full body" in kinds else None
                    close = fetch_image(kinds["Close-up"]["src"])[0] if "Close-up" in kinds else None
                    n = nails.score(close, full)
                    if n["error"] in ai_audit.appearance.PROVIDER_LIMIT_ERRORS or n["error"] == "BEDROCK_CREDENTIALS_MISSING":
                        _NTRIAL["error"] = n["error"]
                        break
                    with ai_audit._lock:
                        cur = ai_audit.results(d)
                        rec = cur.get(sid) or {}
                        rec["models"] = {**(rec.get("models") or {}), nails.VERSION: n}
                        rec["cost_usd"] = format(float(rec.get("cost_usd") or 0) + float(n["cost_usd"]), "f")
                        cur[sid] = rec
                        ai_audit._write(d, cur)
                    _NTRIAL["spent_usd"] = round(_NTRIAL["spent_usd"] + float(n["cost_usd"]), 4)
                except TokenExpired:
                    raise
                except Exception as e:
                    _NTRIAL["failed"] += 1
                    _NTRIAL["error"] = type(e).__name__
                _NTRIAL["done"] += 1
        except TokenExpired:
            _NTRIAL["error"] = "Scheduler token expired."
        finally:
            _NTRIAL["running"] = False

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "trial": dict(_NTRIAL)}


def _nails_row(answers: dict) -> str | None:
    """A model's nail answers -> the Nails row, the same way the browser does (live.js aiFor)."""
    got = [a for n, a in (answers or {}).items() if n in NAIL_ROWS]
    if not got:
        return None
    if any(a.get("verdict") == "FAIL" and not a.get("review_only") for a in got):
        return "fail"
    return "cant" if any(a.get("raw_verdict") != "PASS" or a.get("verdict") != "PASS" for a in got) else "pass"


def nails_trial_report(frm: str, to: str) -> dict:
    """Old (chat-model rubric) vs new (nails check) against the auditor's locked Nails call, same selfies only."""
    tally = {k: {"agree": 0, "compared": 0, "not_clear": 0, "false_fail": 0, "missed_fail": 0} for k in ("old", "new", "one_look")}
    cases, fails_by_check, auditor_fails = 0, {n: 0 for n in NAIL_ROWS}, 0
    fail_cases = []  # each auditor nail fail: what the auditor wrote and what each model said (no photos)
    for d in _days(frm, to):
        res = ai_audit.results(d)
        for i, rv in reviews.for_date(d).items():
            rec = res.get(i.rsplit("-s", 1)[1]) or {}
            m = rec.get("models") or {}
            n, g = m.get(nails.VERSION), m.get(ai_audit.appearance.slot_model(m, "chat"))
            hv = ((rv.get("verdicts") or {}).get("nails") or {}).get("v")
            if not (n and g and n.get("api_called") and g.get("api_called") and hv):
                continue
            cases += 1
            auditor_fails += hv == "fail"
            one = {k: {"verdict": {"PRESENT": "FAIL", "ABSENT": "PASS"}.get((a.get("looks") or [None])[0], "CANNOT_ASSESS"),
                       "raw_verdict": {"PRESENT": "FAIL", "ABSENT": "PASS"}.get((a.get("looks") or [None])[0], "CANNOT_ASSESS")}
                   for k, a in (n.get("answers") or {}).items()}
            for k, v in (("old", _nails_row(g.get("answers"))), ("new", _nails_row(n.get("answers"))), ("one_look", _nails_row(one))):
                t = tally[k]
                if v == "cant":
                    t["not_clear"] += 1
                elif v and hv != "cant":
                    t["compared"] += 1
                    t["agree"] += v == hv
                    t["false_fail"] += v == "fail" and hv == "pass"
                    t["missed_fail"] += v == "pass" and hv == "fail"
            for k, a in (n.get("answers") or {}).items():
                fails_by_check[k] = fails_by_check.get(k, 0) + (a.get("verdict") == "FAIL")
            if hv == "fail":
                nv = (rv.get("verdicts") or {}).get("nails") or {}
                fail_cases.append({"id": i, "auditor_reasons": nv.get("reasons") or [], "auditor_note": str(rv.get("comment") or "")[:200],
                                   "old": _nails_row(g.get("answers")), "new": _nails_row(n.get("answers")), "crop": n.get("crop"),
                                   "old_answers": {k: a.get("verdict") for k, a in (g.get("answers") or {}).items() if k in NAIL_ROWS},
                                   "new_looks": {k: a.get("looks") for k, a in (n.get("answers") or {}).items()}})
    for t in tally.values():
        t["agree_pct"] = round(100 * t["agree"] / t["compared"], 1) if t["compared"] else None
        t["not_clear_pct"] = round(100 * t["not_clear"] / cases, 1) if cases else None
    return {"ok": True, "from": frm, "to": to, "selfies": cases, "auditor_fails": auditor_fails,
            "old": tally["old"], "new": tally["new"], "one_look": tally["one_look"], "new_fails_by_check": fails_by_check,
            "auditor_fail_cases": fail_cases,
            "trial": dict(_NTRIAL)}


def start_autorun():
    """Background loop (one per server process). Off unless NETRA_AI_AUTORUN=1; the app runs one replica."""
    if _AUTO["on"] or os.getenv("NETRA_AI_AUTORUN") != "1":
        return
    _AUTO["on"] = True

    def loop():
        while True:
            now = dt.datetime.now(IST)
            dates = [now.date()] + ([now.date() - dt.timedelta(days=1)] if now.hour < 2 else [])  # late uploads
            notes = []
            for d in dates:
                try:
                    notes.append(autorun_once(d.isoformat()))
                except Exception as e:  # a bad tick must not stop the loop
                    notes.append(f"{type(e).__name__}: {str(e)[:120]}")
            _AUTO.update(last_at=now.strftime("%Y-%m-%d %H:%M"), note=" ".join(notes))
            time.sleep(AUTORUN_MINUTES * 60)

    threading.Thread(target=loop, daemon=True, name="netra-ai-autorun").start()


# ---------- who is signed in ----------
def whoami(headers):
    with open(ACCESS_FILE) as f:
        acc = json.load(f)
    behind = os.getenv("NETRA_BEHIND_LOGIN") == "1"
    internal = os.getenv("NETRA_INTERNAL_KEY", "")
    if behind:
        ok = not internal or hmac.compare_digest(headers.get("X-Internal-Key", ""), internal)
        email = headers.get("X-Auth-Email") if ok else None
    else:
        email = os.getenv("NETRA_DEV_EMAIL") or acc.get("localUser")
    email = (email or "").strip().lower()
    auditors = {k.lower(): v for k, v in acc.get("auditors", {}).items()}
    names = {k.lower(): v for k, v in acc.get("names", {}).items()}
    supers = {a.lower() for a in acc.get("superAdmins", [])}
    return {"email": email or None,
            "name": auditors.get(email) or names.get(email) or (email.split("@")[0] if email else "Not signed in"),
            "admin": email in supers | {a.lower() for a in acc.get("admins", [])},
            "superAdmin": email in supers,
            # Refresh the shared Scheduler token: admins, plus the auditors listed in tokenRefreshers (only that).
            "token": email in supers | {a.lower() for a in acc.get("admins", []) + acc.get("tokenRefreshers", [])},
            # The AI panel (counts, why, rules) is for admins and super admins only, never auditors.
            "aiReport": email in supers | {a.lower() for a in acc.get("admins", [])},
            "auditor": auditors.get(email),
            "auditorNames": sorted(set(auditors.values())),
            "adminNames": [names.get(a.lower(), a) for a in acc.get("superAdmins", []) + acc.get("admins", [])]}


def load_settings():
    try:
        with open(SETTINGS_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(cfg):
    os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SETTINGS_FILE)
    state_s3.push(SETTINGS_FILE)


# ---------- HTTP ----------
class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=ROOT, **k)

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path.startswith(("/secrets", "/data")) or u.path.endswith(".py") or u.path == "/access.json":
            return self.send_error(404)
        if u.path == "/api/me":
            return self._json(whoami(self.headers))
        if u.path == "/api/settings":
            return self._json(load_settings())
        if u.path == "/api/status":
            return self._json(status())
        if u.path == "/api/day":
            date = (q.get("date") or [dt.datetime.now(IST).strftime("%Y-%m-%d")])[0]
            try:
                dt.date.fromisoformat(date)
            except ValueError:
                return self._json({"error": "bad date"}, 400)
            try:
                return self._json(day_for_browser(date, whoami(self.headers)["aiReport"]))
            except TokenExpired:
                return self._json({"error": "token_expired"}, 401)
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"[:300]}, 502)
        if u.path == "/api/ai/status":
            date = (q.get("date") or [""])[0]
            if not whoami(self.headers)["aiReport"]:
                return self._json({"ok": False, "error": "Only admins see the AI panel."}, 403)
            return self._json({**ai_audit.status(date, with_why=True, people=_DAY.get(date)), "auto": autorun_info()})
        if u.path == "/api/ai/nails-trial":
            if not whoami(self.headers)["aiReport"]:
                return self._json({"ok": False, "error": "Only admins see the AI panel."}, 403)
            try:
                return self._json(nails_trial_report((q.get("from") or [""])[0], (q.get("to") or [""])[0]))
            except ValueError as e:
                return self._json({"ok": False, "error": str(e)[:200]}, 400)
        if u.path == "/api/claims":
            try:
                return self._json(reviews.claims_for((q.get("date") or [""])[0]))
            except ValueError:
                return self._json({"error": "bad date"}, 400)
        if u.path == "/api/calibration":
            if not whoami(self.headers)["admin"]:
                return self._json({"ok": False, "error": "Only admins see reviewer calibration."}, 403)
            try:
                return self._json(reviews.calibration((q.get("from") or [""])[0], (q.get("to") or [""])[0]))
            except ValueError as e:
                return self._json({"ok": False, "error": str(e)[:200]}, 400)
        if u.path == "/api/img":
            try:
                body, ctype = fetch_image((q.get("u") or [""])[0])
            except TokenExpired:
                return self.send_error(401)
            except Exception as e:
                return self.send_error(502, str(e)[:120])
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            return self.wfile.write(body)
        return super().do_GET()

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 300000)
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        if path == "/api/review":
            me = whoami(self.headers)
            if not me["auditor"]:
                return self._json({"ok": False, "error": "Only auditors lock reviews."}, 403)
            res = reviews.save(str(body.get("id") or ""), body.get("review"), me["email"], me["auditor"])
            return self._json(res, res.pop("code", 200))
        if path == "/api/claim":
            me = whoami(self.headers)
            if not me["auditor"]:
                return self._json({"ok": False, "error": "Only auditors open cases for review."}, 403)
            res = reviews.claim(str(body.get("id") or ""), me["email"], me["auditor"])
            return self._json(res, res.pop("code", 200))
        if path == "/api/claim/release":
            if not whoami(self.headers)["admin"]:
                return self._json({"ok": False, "error": "Only admins can release a case."}, 403)
            res = reviews.release(str(body.get("id") or ""))
            return self._json(res, res.pop("code", 200))
        if path == "/api/exceptions":
            me = whoami(self.headers)
            if not me["admin"]:
                return self._json({"ok": False, "error": "Only admins can change exceptions."}, 403)
            res = exception_action(body, me["email"])
            return self._json(res, res.pop("code", 200))
        if path == "/api/settings":
            if not whoami(self.headers)["admin"]:
                return self._json({"ok": False, "error": "Only admins can change settings."}, 403)
            if not isinstance(body, dict) or not isinstance(body.get("parameters"), list):
                return self._json({"ok": False, "error": "bad settings"}, 400)
            save_settings(body)
            return self._json({"ok": True})
        if path == "/api/token":
            me = whoami(self.headers)
            if not me["token"]:
                return self._json({"ok": False, "error": "You cannot refresh the Scheduler token. Ask an admin."}, 403)
            res = save_token(body.get("token", ""), set_by=body.get("set_by") or me.get("email") or me.get("name") or "unknown")
            return self._json(res, 200 if res["ok"] else 400)
        if path in ("/api/ai/key", "/api/ai/run", "/api/ai/rules", "/api/ai/rules/preview", "/api/ai/nails-trial") and not whoami(self.headers)["superAdmin"]:
            return self._json({"ok": False, "error": "Only super admins can do this."}, 403)
        if path == "/api/ai/rules":
            res = ai_audit.save_rules(body.get("rules"), whoami(self.headers)["email"], body.get("note", ""))
            return self._json(res, 200 if res["ok"] else 400)
        if path == "/api/ai/rules/preview":
            date = str(body.get("date") or "")
            res = ai_audit.preview_rules(date, _DAY.get(date), body.get("rules"))
            return self._json(res, 200 if res["ok"] else 400)
        if path == "/api/ai/key":
            res = ai_audit.save_key(body.get("key", ""))
            return self._json(res, 200 if res["ok"] else 400)
        if path == "/api/ai/nails-trial":
            res = nails_trial_start(str(body.get("from") or ""), str(body.get("to") or ""), body.get("limit") or 0)
            return self._json(res, res.pop("code", 200))
        if path == "/api/ai/run":
            date = str(body.get("date") or "")
            try:
                dt.date.fromisoformat(date)
                people = _DAY.get(date) or fetch_day(date)["people"]
            except TokenExpired:
                return self._json({"ok": False, "error": "token_expired"}, 401)
            except Exception as e:
                return self._json({"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}, 400)
            _DAY[date] = people
            limit = body.get("limit")
            res = ai_audit.start(date, people, fetch_image, limit=int(limit) if str(limit or "").isdigit() else None)
            return self._json(res, 200 if res["ok"] else 400)
        return self.send_error(404)

    def log_message(self, fmt, *args):
        if "/api/img" not in str(args[0] if args else ""):
            super().log_message(fmt, *args)


if __name__ == "__main__":
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    start_autorun()
    print(f"Netra front end on http://127.0.0.1:{PORT}  (Scheduler: {'connected' if status()['connected'] else 'paste a token in the app'})")
    srv.serve_forever()
