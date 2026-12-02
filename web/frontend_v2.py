"""Serve QualityLead's review-v2 UI from the existing netra-app.

Nginx strips /netra, so these routes are /review-v2 on the app and
https://voc.ops.example.org/netra/review-v2/ in the browser. Same login
headers as the rest of Netra. No B1–B7 product changes.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"
PUBLIC_PREFIX = os.environ.get("FRONTEND_V2_PUBLIC_PREFIX", "/netra/review-v2").rstrip("/")
ALLOWED_STATIC = {".css", ".js", ".jpg", ".jpeg", ".png", ".svg", ".webp", ".ico", ".woff2"}
BLOCKED_NAMES = {"access.json", "server.py", "ai_audit.py", "appearance.py", "README.md"}

router = APIRouter(prefix="/review-v2", tags=["review-v2"])


def _frontend_on_path() -> None:
    root = str(FRONTEND_DIR)
    if root not in sys.path:
        sys.path.insert(0, root)


def _restore_state() -> None:
    # The pod's state dir is empty after every deploy, and restore() never overwrites a local
    # file, so it must run before any request can write one.
    _frontend_on_path()
    import state_s3  # type: ignore

    try:
        state_s3.restore()
    except Exception:
        pass  # state_s3 logs it; ai_audit's import-time restore() retries on the next request


_restore_state()


def _fe():
    _frontend_on_path()
    import server as fe  # type: ignore

    fe.start_autorun()  # once per process; off unless NETRA_AI_AUTORUN=1
    return fe


def _require_user(request: Request) -> dict:
    from web.app import PREVIEW, _user

    if PREVIEW:
        return {"email": "preview@ops.example.org", "tiers": {"rbac_admin"}}
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    return u


def _headers_for_fe(request: Request, u: dict) -> dict:
    from web.app import INTERNAL_KEY

    return {
        "X-Auth-Email": u["email"],
        "X-Internal-Key": request.headers.get("X-Internal-Key") or INTERNAL_KEY,
    }


@router.on_event("startup")
def _autorun_on_start() -> None:
    """Start the automatic AI audit when the pod starts, not on the first page visit."""
    _fe()


@router.get("/", response_class=HTMLResponse)
@router.get("/index.html", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    _require_user(request)
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    inject = f'<script>window.NETRA_API_PREFIX="{PUBLIC_PREFIX}";</script>\n  '
    if "NETRA_API_PREFIX" not in html:
        html = html.replace("<script src=", inject + "<script src=", 1)
    return HTMLResponse(html, headers={"Cache-Control": "private, no-store, max-age=0"})


@router.get("/api/me")
def api_me(request: Request) -> JSONResponse:
    u = _require_user(request)
    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    return JSONResponse(_fe().whoami(_headers_for_fe(request, u)))


@router.get("/api/status")
def api_status(request: Request) -> JSONResponse:
    _require_user(request)
    return JSONResponse(_fe().status())


@router.get("/api/settings")
def api_settings_get(request: Request) -> JSONResponse:
    _require_user(request)
    return JSONResponse(_fe().load_settings())


@router.post("/api/settings")
async def api_settings_post(request: Request) -> JSONResponse:
    u = _require_user(request)
    fe = _fe()
    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    me = fe.whoami(_headers_for_fe(request, u))
    if not me.get("admin"):
        return JSONResponse({"ok": False, "error": "Only admins can change settings."}, status_code=403)
    body = await request.json()
    if not isinstance(body, dict) or not isinstance(body.get("parameters"), list):
        return JSONResponse({"ok": False, "error": "bad settings"}, status_code=400)
    fe.save_settings(body)
    return JSONResponse({"ok": True})


@router.get("/api/day")
def api_day(request: Request, date: str = "") -> JSONResponse:
    u = _require_user(request)
    fe = _fe()
    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    me = fe.whoami(_headers_for_fe(request, u))
    day = date or __import__("datetime").datetime.now(fe.IST).strftime("%Y-%m-%d")
    try:
        __import__("datetime").date.fromisoformat(day)
    except ValueError:
        return JSONResponse({"error": "bad date"}, status_code=400)
    try:
        out = fe.day_for_browser(day, bool(me.get("aiReport")))
    except fe.TokenExpired:
        return JSONResponse({"error": "token_expired"}, status_code=401)
    except Exception as e:
        return JSONResponse({"error": f"{type(e).__name__}: {e}"[:300]}, status_code=502)
    depts = _departments({p["empId"] for p in out["people"] if p.get("empId")})
    for p in out["people"]:
        p["dept"] = depts.get(p.get("empId"))
    return JSONResponse(out)


def _departments(emp_ids: set) -> dict:
    """Employee code -> TrainingAcademy department, from the same table netra/cohorts.py reads
    (netra_reference.specialist_classification). An unknown or conflicting department is left out, so the
    browser shows "Not known" instead of guessing At-home. {} when the RBAC database is not set up."""
    from web import db

    if not emp_ids or not db.rbac_dsn():
        return {}
    try:
        rows = db.fetchall_rbac("SELECT employee_code, department_canonical FROM netra_reference.specialist_classification "
                                "WHERE employee_code = ANY(%s)", (sorted(emp_ids),))
    except Exception:  # a lookup failure must not hide the day
        return {}
    seen: dict = {}
    for r in rows:
        if r.get("department_canonical"):
            seen.setdefault(str(r["employee_code"]), set()).add(r["department_canonical"])
    return {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}


def _me(request: Request):
    u = _require_user(request)
    fe = _fe()
    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    return fe, fe.whoami(_headers_for_fe(request, u))


@router.get("/api/claims")
def api_claims(request: Request, date: str = "") -> JSONResponse:
    _me(request)
    import reviews  # type: ignore  # noqa: E402

    try:
        return JSONResponse(reviews.claims_for(date))
    except ValueError:
        return JSONResponse({"error": "bad date"}, status_code=400)


@router.get("/api/calibration")
def api_calibration(request: Request, frm: str = Query("", alias="from"), to: str = "") -> JSONResponse:
    """Admin: locked reviews over a range plus Netra's answers for those cases (per-reviewer agreement,
    disagreements by check, and the labelled-case export)."""
    _, me = _me(request)
    if not me.get("admin"):
        return JSONResponse({"ok": False, "error": "Only admins see reviewer calibration."}, status_code=403)
    import reviews  # type: ignore  # noqa: E402

    try:
        return JSONResponse(reviews.calibration(frm, to))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)[:200]}, status_code=400)


async def _body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        body = {}
    return body if isinstance(body, dict) else {}


@router.post("/api/claim")
async def api_claim(request: Request) -> JSONResponse:
    """An auditor opens a case: it is theirs until they lock it (one selfie, one reviewer)."""
    _, me = _me(request)
    if not me.get("auditor"):
        return JSONResponse({"ok": False, "error": "Only auditors open cases for review."}, status_code=403)
    import reviews  # type: ignore  # noqa: E402

    res = reviews.claim(str((await _body(request)).get("id") or ""), me["email"], me["auditor"])
    return JSONResponse(res, status_code=res.pop("code", 200))


@router.post("/api/claim/release")
async def api_claim_release(request: Request) -> JSONResponse:
    _, me = _me(request)
    if not me.get("admin"):
        return JSONResponse({"ok": False, "error": "Only admins can release a case."}, status_code=403)
    import reviews  # type: ignore  # noqa: E402

    res = reviews.release(str((await _body(request)).get("id") or ""))
    return JSONResponse(res, status_code=res.pop("code", 200))


@router.post("/api/exceptions")
async def api_exceptions(request: Request) -> JSONResponse:
    """Admin: add, end or remove an approved exception, shared with auditors and the AI routing."""
    fe, me = _me(request)
    if not me.get("admin"):
        return JSONResponse({"ok": False, "error": "Only admins can change exceptions."}, status_code=403)
    res = fe.exception_action(await _body(request), me["email"])
    return JSONResponse(res, status_code=res.pop("code", 200))


@router.get("/api/ai/status")
def api_ai_status(request: Request, date: str = "") -> JSONResponse:
    u = _require_user(request)
    fe = _fe()
    import ai_audit  # type: ignore  # noqa: E402

    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    me = fe.whoami(_headers_for_fe(request, u))
    if not me.get("aiReport"):
        return JSONResponse({"ok": False, "error": "Only admins see the AI panel."}, status_code=403)
    return JSONResponse({**ai_audit.status(date, with_why=True, people=fe._DAY.get(date)), "auto": fe.autorun_info()})


@router.get("/api/img")
def api_img(request: Request, u: str = "") -> Response:
    _require_user(request)
    fe = _fe()
    try:
        body, ctype = fe.fetch_image(u)
    except fe.TokenExpired:
        raise HTTPException(status_code=401, detail="token_expired") from None
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e)[:120]) from None
    return Response(content=body, media_type=ctype,
                    headers={"Cache-Control": "private, max-age=3600"})


@router.post("/api/token")
async def api_token(request: Request) -> JSONResponse:
    u = _require_user(request)
    fe = _fe()
    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    me = fe.whoami(_headers_for_fe(request, u))
    # Admins, super admins and the auditors in access.json tokenRefreshers can refresh the shared Scheduler token.
    if not me.get("token"):
        return JSONResponse({"ok": False, "error": "You cannot refresh the Scheduler token. Ask an admin."}, status_code=403)
    body = await request.json()
    who = (body or {}).get("set_by") or me.get("email") or me.get("name") or "unknown"
    res = fe.save_token((body or {}).get("token", ""), set_by=str(who))
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@router.post("/api/ai/key")
async def api_ai_key(request: Request) -> JSONResponse:
    u = _require_user(request)
    fe = _fe()
    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    me = fe.whoami(_headers_for_fe(request, u))
    if not me.get("superAdmin"):
        return JSONResponse({"ok": False, "error": "Only super admins can do this."}, status_code=403)
    body = await request.json()
    import ai_audit  # type: ignore

    res = ai_audit.save_key((body or {}).get("key", ""))
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


async def _super_admin(request: Request):
    """(fe, signed-in me, JSON body) for a super admin; a 403 response for anyone else."""
    u = _require_user(request)
    fe = _fe()
    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    me = fe.whoami(_headers_for_fe(request, u))
    if not me.get("superAdmin"):
        return JSONResponse({"ok": False, "error": "Only super admins can do this."}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    return fe, me, body if isinstance(body, dict) else {}


@router.post("/api/review")
async def api_review(request: Request) -> JSONResponse:
    """An auditor locks a review. Saved on the server (and S3), so calibration and penalties can use it."""
    u = _require_user(request)
    fe = _fe()
    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    me = fe.whoami(_headers_for_fe(request, u))
    if not me.get("auditor"):
        return JSONResponse({"ok": False, "error": "Only auditors lock reviews."}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    import reviews  # type: ignore  # noqa: E402

    res = reviews.save(str(body.get("id") or ""), body.get("review"), me["email"], me["auditor"])
    return JSONResponse(res, status_code=res.pop("code", 200))


@router.post("/api/ai/rules")
async def api_ai_rules(request: Request) -> JSONResponse:
    got = await _super_admin(request)
    if isinstance(got, JSONResponse):
        return got
    fe, me, body = got
    import ai_audit  # type: ignore  # noqa: E402

    res = ai_audit.save_rules(body.get("rules"), me["email"], body.get("note", ""))
    return JSONResponse(res, status_code=200 if res["ok"] else 400)


@router.post("/api/ai/rules/preview")
async def api_ai_rules_preview(request: Request) -> JSONResponse:
    got = await _super_admin(request)
    if isinstance(got, JSONResponse):
        return got
    fe, me, body = got
    import ai_audit  # type: ignore  # noqa: E402

    date = str(body.get("date") or "")
    res = ai_audit.preview_rules(date, fe._DAY.get(date), body.get("rules"))
    return JSONResponse(res, status_code=200 if res["ok"] else 400)


@router.get("/api/ai/nails-trial")
def api_nails_trial_report(request: Request, frm: str = Query("", alias="from"), to: str = "") -> JSONResponse:
    """Admins: the nails check vs the chat model's nail answers vs the auditors, on locked selfies."""
    fe, me = _me(request)
    if not me.get("aiReport"):
        return JSONResponse({"ok": False, "error": "Only admins see the AI panel."}, status_code=403)
    try:
        return JSONResponse(fe.nails_trial_report(frm, to))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)[:200]}, status_code=400)


@router.post("/api/ai/nails-trial")
async def api_nails_trial_start(request: Request) -> JSONResponse:
    """Super admins: run the nails check (paid) on locked selfies that do not have it yet."""
    fe, me = _me(request)
    if not me.get("superAdmin"):
        return JSONResponse({"ok": False, "error": "Only super admins can do this."}, status_code=403)
    body = await _body(request)
    res = fe.nails_trial_start(str(body.get("from") or ""), str(body.get("to") or ""), body.get("limit") or 0)
    return JSONResponse(res, status_code=res.pop("code", 200))


@router.post("/api/ai/run")
async def api_ai_run(request: Request) -> JSONResponse:
    u = _require_user(request)
    fe = _fe()
    os.environ["NETRA_BEHIND_LOGIN"] = "1"
    me = fe.whoami(_headers_for_fe(request, u))
    if not me.get("superAdmin"):
        return JSONResponse({"ok": False, "error": "Only super admins can do this."}, status_code=403)
    body = await request.json()
    date = str((body or {}).get("date") or "")
    try:
        __import__("datetime").date.fromisoformat(date)
        people = fe._DAY.get(date) or fe.fetch_day(date)["people"]
    except fe.TokenExpired:
        return JSONResponse({"ok": False, "error": "token_expired"}, status_code=401)
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}, status_code=400)
    fe._DAY[date] = people
    import ai_audit  # type: ignore

    limit = (body or {}).get("limit")
    res = ai_audit.start(date, people, fe.fetch_image,
                         limit=int(limit) if str(limit or "").isdigit() else None)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@router.get("/{path:path}")
def static_file(request: Request, path: str) -> FileResponse:
    _require_user(request)
    name = Path(path).name
    if name in BLOCKED_NAMES or path.endswith(".py") or path.startswith(("secrets/", "data/")):
        raise HTTPException(status_code=404)
    target = (FRONTEND_DIR / path).resolve()
    try:
        target.relative_to(FRONTEND_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=404) from None
    if not target.is_file() or target.suffix.lower() not in ALLOWED_STATIC:
        raise HTTPException(status_code=404)
    return FileResponse(target)
