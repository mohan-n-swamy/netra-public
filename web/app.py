"""Netra Review & Calibration webapp — FastAPI + Jinja.

P0: Google OAuth (ORG-domain) + landing page + session-gated shell + /healthz.
Single FastAPI app (not the multi-service auth_gate split) — routes are protected
by an in-app `require_session` dependency, not an nginx auth_request subrequest.
Later phases add dashboard / review / archive / adjudicate pages.
"""
from __future__ import annotations

import logging
import os
import re
import urllib.parse
from pathlib import Path
from typing import Optional

import json

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from web import queries
from web.audit_review import FOCUSED_REVIEW, review_scope
from web.reasons import REASON_TAXONOMY, CA_DEFAULT

CONTENT = json.loads((Path(__file__).parent / "content.json").read_text())
ROOT_PATH = os.environ.get("NETRA_ROOT_PATH", "/netra")


def _root_ctx(request: Request) -> dict:
    # 'root' = URL prefix for browser-facing links/assets. Empty in preview (served at /
    # locally); '/netra' in prod where it is mounted under VOC CT.
    # IMPORTANT: Starlette applies context_processors LAST (context.update(proc(req))),
    # so ANY key returned here OVERWRITES the route's value — it does NOT default it.
    # Therefore return ONLY 'root' (no route sets it). tier/can_review/can_adjudicate/
    # can_write are per-user and MUST come from the route's _ctx(u); listing them here
    # would clobber them to falsy and hide the Review/Adjudicate tabs. Jinja treats a
    # missing var as falsy, so an error page that omits them simply shows no write tabs.
    return {"root": _url_prefix()}


def _url_prefix() -> str:
    """Browser-facing URL prefix: empty in preview (app serves clean '/' paths),
    ROOT_PATH ('/netra') in prod (nginx mounts the app there). Single source — the
    photo-URL builders and _root_ctx must agree, or <img src> 404s in one mode."""
    return "" if os.environ.get("NETRA_PREVIEW") == "1" else ROOT_PATH


def _photo_pair(item_id) -> list[dict]:
    """The full-body + nails selfie links for a review_item, prefix-correct in BOTH
    preview and prod. Used by the review-case, archive-case, and adjudicate views."""
    p = _url_prefix()
    return [{"cap": "FULL-BODY SELFIE", "url": f"{p}/review/photo/{item_id}/full"},
            {"cap": "NAILS / FACE CLOSE-UP", "url": f"{p}/review/photo/{item_id}/nails"}]


def _evidence_photo_pair(submission_id: int, evidence_id: int | None = None) -> list[dict]:
    """Explorer evidence links, keyed directly by immutable submission identity."""
    p = _url_prefix()
    suffix = f"?evidence_id={evidence_id}" if evidence_id is not None else ""
    return [{"cap": "FULL-BODY SELFIE", "url": f"{p}/evidence/photo/{submission_id}/full{suffix}"},
            {"cap": "NAILS / FACE CLOSE-UP", "url": f"{p}/evidence/photo/{submission_id}/nails{suffix}"}]


templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"),
                            context_processors=[_root_ctx])

BASE = Path(__file__).parent
STATIC_DIR = BASE / "static"
ASSETS_DIR = BASE.parent / "web" / "assets"


def _build_id() -> str:
    env = os.environ.get("NETRA_BUILD_ID", "").strip()
    if env:
        return env
    try:
        import subprocess
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=BASE,
                             capture_output=True, text=True, timeout=2, check=False).stdout.strip()
        return sha or "dev"
    except Exception:
        return "dev"


BUILD_ID = _build_id()

# Mounted INSIDE voc-control-tower at app.example.org/netra — VOC CT's nginx auth_request
# gate guards every route and forwards the signed-in user as the X-Auth-Email header.
# This app trusts that header (it is never reachable except behind the gate). root_path
# makes FastAPI generate correct /netra/* URLs.
# nginx strips the /netra/ prefix before proxying (proxy_pass with trailing slash), so
# the app serves clean '/' paths. Templates use {{ root }} for browser-facing links so the
# browser requests /netra/... which nginx maps back. No FastAPI root_path needed.
app = FastAPI(title="netra-review", version="0.1.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")

PREVIEW = os.environ.get("NETRA_PREVIEW") == "1"


# ── Auth: trust the X-Auth-Email header set by VOC CT's auth-gate ─────────────
def _gate(request: Request):
    """Return {email} from the gate header. Preview mode bypasses (local design)."""
    if PREVIEW:
        return {"email": "preview@ops.example.org"}
    email = request.headers.get("X-Auth-Email")
    if not email:
        return None
    return {"email": email}


class _ProbeAccessFilter(logging.Filter):
    """Drop uvicorn access lines for kubelet probes."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        # uvicorn.access args: (client_addr, method, full_path, http_version, status_code)
        if isinstance(args, tuple) and len(args) >= 3:
            path = str(args[2]).split("?", 1)[0].rstrip("/")
            return path.rsplit("/", 1)[-1] not in {"healthz", "readyz", "livez", "health"}
        return True


logging.getLogger("uvicorn.access").addFilter(_ProbeAccessFilter())


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "service": "netra-review", "build": BUILD_ID}


# ── Review case page (design preview — sample data; real data wired in P4) ───
_BUCKET_CLS = {"sidelane_penalty": "penalty", "control_pass": "control",
               "indeterminate": "indet", "historical_drift": "hist"}


@app.get("/review/sample", response_class=HTMLResponse)
def review_sample(request: Request) -> HTMLResponse:
    """Design-preview of the review case page with real eval photos + council copy.
    No auth gate on the preview so we can review the design; real /review is gated in P4."""
    bucket = {"cls": "penalty", "label": "Penalty Review",
              "why": "Netra flagged FAIL — verify before this costs the FieldSpecialist ₹500."}
    cells = _review_cells()
    case = {"id": "2399", "emp_id": "2399", "date": "2026-06-17", "city": "Bengaluru",
            "photos": [{"cap": "FULL-BODY SELFIE", "url": "/sample-photo/full"},
                       {"cap": "NAILS / FACE CLOSE-UP", "url": "/sample-photo/nails"}]}
    return templates.TemplateResponse(request, "case.html",
                                      {"case": case, "bucket": bucket, "cells": cells, "pos": 3, "total": 27})


@app.get("/sample-photo/{which}")
def sample_photo(which: str) -> Response:
    """Serve a real eval photo for the design preview (local adjudication set)."""
    from fastapi.responses import FileResponse
    fn = {"full": "/tmp/netra-adjudicate/img/full_2399_2026-06-17.jpg",
          "nails": "/tmp/netra-adjudicate/img/nails_2399_2026-06-17.jpg"}.get(which)
    if which not in ("full", "nails"):
        raise HTTPException(status_code=404, detail="unknown sample photo")
    if fn and Path(fn).exists():
        return FileResponse(fn, media_type="image/jpeg")
    # Eval photos are a local artifact (may be absent) — fall back to a bundled asset so
    # the design preview shows a real image instead of a broken thumbnail. Prod never hits
    # this route (live rows stream from /review/photo).
    placeholder = Path(__file__).parent / "assets" / "netra-hero.png"
    if placeholder.exists():
        return FileResponse(str(placeholder), media_type="image/png")
    raise HTTPException(status_code=404, detail="sample photo not found")


@app.get("/scheduler-token", response_class=HTMLResponse)
def scheduler_token_page(request: Request) -> Response:
    """Paste-and-persist the scheduler JWT (it expires ~24h). Any write-tier user may
    refresh it — the scorer's next run depends on a live token. Shows current age."""
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    if not (_can_review(u) or _can_adjudicate(u)):
        raise HTTPException(status_code=403, detail="refreshing the token needs a review role")
    from web import token_store
    st = token_store.status()
    return templates.TemplateResponse(request, "token.html",
                                      {**_ctx(u), "active": "token", "st": st})


class TokenPaste(BaseModel):
    token: str


@app.post("/api/scheduler-token")
def scheduler_token_save(req: TokenPaste, request: Request) -> JSONResponse:
    u = _user(request)
    if u is None:
        return JSONResponse(status_code=401, content={"error": "not authenticated"})
    if not (_can_review(u) or _can_adjudicate(u)):
        return JSONResponse(status_code=403, content={"error": "refreshing the token needs a review role"})
    from web import token_store
    try:
        token_store.set_token(req.token, set_by=u["email"])
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    return JSONResponse(content={"ok": True})


def _review_cells(rubric: dict | None = None, *, one_image: bool = False) -> list[dict]:
    """Versioned questions and fixed reason codes; selection happens in review_scope."""
    ca_reasons = [r for r in CA_DEFAULT if one_image or r['code'] != 'ca_one_image_submitted']
    if rubric:
        from netra.appearance import QUESTIONS, FIXED_MESSAGES, RUBRIC_VERSION, REVIEW_ONLY_CODES
        if rubric["rubric_version"] != RUBRIC_VERSION:
            raise HTTPException(status_code=409, detail="This rubric version is not supported by the review form")
        groups = {"face": "Face", "head": "Hair", "hair": "Hair", "dress": "Uniform",
                  "uf": "Uniform", "nail": "Nails", "jw": "Jewellery",
                  "shoe": "Shoes", "polish": "Shoes", "sock": "Socks"}
        labels = {"uf_not_ohl": "Uniform identification", "jw_wrist": "Wrist jewellery",
                  "jw_ring": "Rings", "jw_unprof": "Large or dangling jewellery",
                  "polish_dirty": "Dirty shoes", "polish_scuffed": "Scuffed shoes",
                  "polish_torn": "Damaged shoes"}
        upload = {"key": "uploaded", "label": "Both required photos uploaded", "group": "Upload compliance",
                  "check": "Check the Scheduler upload record below. A photo retrieval failure is not a missing upload. Confirm a missing upload only when attendance is present and the Scheduler record is known.",
                  "fail_reasons": [{"code": "upload_missing_both", "label": "Both required photos were not uploaded."},
                                   {"code": "upload_missing_full", "label": "The full-body photo was not uploaded."},
                                   {"code": "upload_missing_closeup", "label": "The hands/face photo was not uploaded."}],
                  "ca_reasons": [{"code": "ca_source_unknown", "label": "Scheduler attendance or upload record is unavailable."},
                                 {"code": "ca_not_expected", "label": "Attendance does not establish an expected upload for this date."}]}
        if one_image:
            upload['ca_reasons'].append({'code': 'ca_one_image_submitted', 'label': 'One image submitted'})
            upload['check'] = "The Scheduler records one uploaded image. Choose Can't tell → One image submitted to record the incomplete submission, or Fail with the specific missing-upload reason to confirm that issue."
        visual = [{"key": q["name"], "label": labels.get(q["name"], q["name"].replace("_", " ").capitalize()),
                 "group": groups[q["name"].split("_")[0]],
                 "check": q["instructions"].replace("PRESENT", "FAIL").replace("ABSENT", "PASS").replace("CANNOT_ASSESS", "Can't tell"),
                 "review_only": q["name"] in REVIEW_ONLY_CODES,
                 "fail_reasons": [{"code": q["name"], "label": FIXED_MESSAGES[q["name"]]}],
                 "ca_reasons": ca_reasons} for q in QUESTIONS]
        order = ("Face", "Hair", "Nails", "Uniform", "Jewellery", "Shoes", "Socks")
        return [upload] + sorted(visual, key=lambda c: order.index(c["group"]))
    cells = []
    for key, meta in CONTENT["cells"].items():
        cells.append({"key": key, "label": meta["label"], "check": meta["check"],
                      "fail_reasons": REASON_TAXONOMY.get(key, {}).get("FAIL", []),
                      "ca_reasons": [r for r in REASON_TAXONOMY.get(key, {}).get("CANNOT_ASSESS", CA_DEFAULT)
                                     if one_image or r['code'] != 'ca_one_image_submitted']})
    return cells


@app.get("/review/case/{item_id}", response_class=HTMLResponse)
def review_case(item_id: int, request: Request) -> Response:
    """The per-case review screen for one worklist item. Gated to reviewers. Real
    submission + photos; reviewer scores blind. Already-reviewed items are locked →
    bounce back to the worklist (one settled review per item)."""
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    if not _can_review(u):
        raise HTTPException(status_code=403, detail="reviewing requires the reviewer role")
    # floor: no per-cohort/city scoping — any reviewer can open any pending item, matching
    # the existing /review worklist (also unscoped). Tighten to assigned cohort once the
    # scheduler team ships an assignments table (docs/scheduler-team-questions.md).
    c = queries.review_case(item_id)
    if c is None:
        raise HTTPException(status_code=404, detail="review item not found")
    filter_kwargs, filters = _review_filter_values(request, {'latest_date': c['sub_date']})
    review_query = urllib.parse.urlencode(filters, doseq=True)
    queue_url = f"{_url_prefix()}/review?{review_query}"
    if c.get("reviewed"):
        # locked — nothing to do here; send them back to the worklist
        return RedirectResponse(url=queue_url, status_code=303)
    full, nails = _photo_pair(item_id)
    upload = c.get("upload") or {}
    photos = [{**full, "available": c["has_full"], "missing": bool(upload.get("source_known") and upload.get("full_uploaded") is False)},
              {**nails, "available": c["has_nails"], "missing": bool(upload.get("source_known") and upload.get("nails_uploaded") is False)}]
    # case.html header uses BOTH case.emp_id (name) and case.id (eid).
    case = {"id": c["emp_id"], "emp_id": c["emp_id"], "date": c["sub_date"],
            "city": c["city"], "cohort": c.get('cohort') or 'Unknown', "photos": photos, "upload": upload}
    total = queries.pending_count(**filter_kwargs)
    queue = queries.pending_cases(**filter_kwargs)
    scope = review_scope(c)
    all_cells = _review_cells(c.get("rubric"), one_image=scope.get('one_image', False))
    focused = scope["mode"] == FOCUSED_REVIEW
    cells = [{**cell, "review_reasons": scope["reasons"][cell["key"]]} for cell in all_cells
             if cell["key"] in scope["reasons"]] if focused else all_cells
    response = templates.TemplateResponse(request, "case.html",
                                      {**_ctx(u), "active": "review", "case": case,
                                       "bucket": {"cls": "indet" if focused else "hist",
                                                  "label": "Checks needing attention" if focused else "Independent review",
                                                  "why": "Review only the checks listed below." if focused else "Judge the visible evidence for each question."},
                                       "cells": cells, "review_item_id": item_id,
                                       "review_mode": "focused" if focused else "blind", "review_ready": scope["ready"],
                                       "one_image_review": scope.get('one_image', False),
                                       "review_scope_token": scope["token"], "omitted_cell_count": len(all_cells) - len(cells),
                                       "rubric": c.get("rubric"),
                                       "review_query": review_query, "queue_url": queue_url,
                                       "pos": 1, "total": total, "queue": queue,
                                       "next_item": next((w for w in queue if w["id"] != item_id), None)})
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response


@app.get("/review/photo/{item_id}/{which}")
def review_photo(item_id: int, which: str, request: Request) -> Response:
    """Stream a submission's cached photo (full|nails) for a review_item. Gated to
    reviewers — the bytes are PII (FieldSpecialist selfies)."""
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    # Reviewers see photos on the worklist; adjudicators need the same photos to
    # resolve Netra-vs-human disagreements. Either write capability may stream the bytes.
    if not (_can_review(u) or _can_adjudicate(u)):
        raise HTTPException(status_code=403, detail="viewing photos requires the reviewer or adjudicator role")
    if which not in ("full", "nails"):
        raise HTTPException(status_code=404, detail="unknown photo")
    img = queries.review_photo_bytes(item_id, which)
    if img is None:
        # In preview there's no DB, so no bytes — serve the bundled placeholder so the
        # review/archive/adjudicate photo UI renders. In prod a missing photo is a real 404.
        if PREVIEW:
            from fastapi.responses import FileResponse
            ph = Path(__file__).parent / "assets" / "netra-hero.png"
            if ph.exists():
                return FileResponse(str(ph), media_type="image/png")
        raise HTTPException(status_code=404, detail="photo not found")
    # PII (FieldSpecialist selfie) — no-store so it never lands on a shared-clinic disk cache.
    return Response(content=img, media_type="image/jpeg",
                    headers={"Cache-Control": "private, no-store, max-age=0"})


# ── Roles (reuse VOC CT RBAC) — strict split, capability-based ───────────────
# THREE tiers, two distinct write capabilities (Mohan 2026-06-29):
#   reviewer   → may REVIEW (blind-score the sampled worklist). May NOT adjudicate.
#   adjudicator → may ADJUDICATE (resolve Netra-vs-human disagreements into truth labels,
#                 the step AFTER review). May NOT review.
#   everyone else (org_viewer) → VIEW only (dashboard + archive, read-only).
# rbac_admin keeps both capabilities (superuser — never lock the admin out).
# Legacy `audit_reviewer` grantees map to REVIEWER (review is the higher-volume daily
# action; safer default than silently granting the new adjudication gate).
# Tier resolved from VOC CT's rbac.user_role (same DB the auth-gate reads). RBAC-only —
# no env reviewer list (Mohan: assignment via VOC CT RBAC tiers only, 2026-06-29).
REVIEW_TIERS = {"reviewer", "audit_reviewer", "rbac_admin"}
ADJUDICATE_TIERS = {"adjudicator", "rbac_admin"}


def _tiers(email: str) -> set[str]:
    """Resolve ALL active tiers granted to the user from VOC CT RBAC.
    A user may hold several rows (e.g. both reviewer AND adjudicator) — capabilities are
    the UNION of all granted tiers, so strict-split stays at the capability level (a lone
    `reviewer` row still cannot adjudicate) while a deliberate double-grant gets both.
    Never raises — degrade to empty set (= viewer)."""
    try:
        from web.db import fetchall_rbac
        # rbac.user_role lives in VOC CT's DB — read over the cross-DB RBAC DSN, not netra-db.
        rows = fetchall_rbac(
            "SELECT tier FROM rbac.user_role "
            "WHERE lower(email)=lower(%s) AND active AND (expires_at IS NULL OR expires_at > now())",
            (email,))
        return {r["tier"] for r in (rows or []) if r.get("tier")}
    except Exception:
        return set()


# Defense-in-depth (security review 2026-06-26): the app trusts X-Auth-Email ONLY when the
# request also carries a shared X-Internal-Key that ONLY nginx knows + injects (mirrors VOC
# CT's X-Internal-Key pattern). Without it, a compromised container on voc-ct-net that reaches
# netra-app:8011 directly could spoof X-Auth-Email and bypass auth. If NETRA_INTERNAL_KEY is
# unset (legacy/single-host), we fail OPEN to header-trust but LOG a warning — set it in prod.
import logging as _logging
_log = _logging.getLogger("netra.auth")
INTERNAL_KEY = os.environ.get("NETRA_INTERNAL_KEY", "")


def _user(request: Request) -> dict | None:
    """The signed-in user (email from VOC CT gate header) + resolved tier.
    Preview mode → a synthetic rbac_admin for local design."""
    if PREVIEW:
        # synthetic superuser for local design — sees both Review + Adjudicate tabs
        return {"email": "preview@ops.example.org", "tiers": {"rbac_admin"}}
    if INTERNAL_KEY:
        provided = request.headers.get("X-Internal-Key", "")
        import hmac as _hmac
        if not _hmac.compare_digest(provided, INTERNAL_KEY):
            _log.warning("netra request missing/wrong X-Internal-Key from %s", request.client.host if request.client else "?")
            return None  # not coming through nginx → reject (anti header-spoof)
    else:
        _log.warning("NETRA_INTERNAL_KEY unset — trusting X-Auth-Email without internal-key gate; set it in prod")
    email = request.headers.get("X-Auth-Email")
    if not email:
        return None
    return {"email": email, "tiers": _tiers(email)}


def _user_tiers(u: dict) -> set[str]:
    """The user's granted tier set. Accepts {'tiers': set} (the live shape) or a single
    {'tier': str} (test/legacy convenience)."""
    if u.get("tiers") is not None:
        return set(u["tiers"])
    t = u.get("tier")
    return {t} if t else set()


def _can_review(u: dict) -> bool:
    return bool(_user_tiers(u) & REVIEW_TIERS)


def _can_adjudicate(u: dict) -> bool:
    return bool(_user_tiers(u) & ADJUDICATE_TIERS)


def _can_view_audits(u: dict) -> bool:
    """Model answers belong to post-review adjudication, not blind review."""
    return _can_adjudicate(u)


def _ctx(u: dict) -> dict:
    """Template context for capability-gated nav tabs (Review vs Adjudicate shown
    independently). `can_write` retained = 'shows at least one write tab'."""
    cr, ca = _can_review(u), _can_adjudicate(u)
    return {"email": u["email"], "tier": ",".join(sorted(_user_tiers(u))) or "org_viewer",
            "can_review": cr, "can_adjudicate": ca, "can_view_audits": _can_view_audits(u),
            "can_write": cr or ca}


@app.get("/", response_class=HTMLResponse)
def home(request: Request) -> Response:
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    # VoC rail hits /netra/ → this route. Send people to the new review UI.
    # Old dashboard/worklist stay at /review, /intelligence, /reports.
    return RedirectResponse(url=f"{_url_prefix()}/review-v2/", status_code=303)


@app.get("/intelligence", response_class=HTMLResponse)
def intelligence(request: Request, view: str = "manager", month: str | None = None) -> Response:
    """Read-only Manager Intelligence. Existing review and adjudication authority is unchanged."""
    u = _evidence_user(request)
    if view not in {"manager", "rnr", "ledger", "reports"}:
        raise HTTPException(status_code=400, detail="unknown intelligence view")
    if month is not None and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise HTTPException(status_code=400, detail="month must be YYYY-MM")
    return templates.TemplateResponse(request, "intelligence.html",
                                      {"active": "intelligence", **_ctx(u), "view": view,
                                       "month": month, "intel": queries.intelligence(view, month)})


def _evidence_user(request: Request) -> dict:
    """Post-review model evidence; blind reviewers keep the separate review routes."""
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    if not _can_view_audits(u):
        raise HTTPException(status_code=403, detail="Model reports and evidence require adjudicator or administrator access")
    return u


def _report_period(date: str | None, month: str | None, period: str | None = None,
                   start_date: str | None = None, end_date: str | None = None) -> tuple[str, str]:
    import calendar
    import datetime
    if start_date or end_date or period == "range":
        try:
            if not start_date or not end_date or date or month or period not in {None, "range"}:
                raise ValueError
            if not all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) for value in (start_date, end_date)):
                raise ValueError
            start, end = datetime.date.fromisoformat(start_date), datetime.date.fromisoformat(end_date)
            if not 0 <= (end - start).days <= 365:
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=400, detail="Choose a valid date range of at most 366 days")
        return start.isoformat(), end.isoformat()
    if period in {"daily", "monthly"}:
        if (period == "daily" and month) or (period == "monthly" and (date or not month)):
            raise HTTPException(status_code=400, detail="Period must match the supplied day or month")
    elif period:
        if period != "pilot" or date or month:
            raise HTTPException(status_code=400, detail="Choose a day, month, or pilot period")
        from netra.audit_notify import PILOT_START, PILOT_END
        return PILOT_START, PILOT_END
    if date and month:
        raise HTTPException(status_code=400, detail="Choose a day, month, or pilot period")
    try:
        if month:
            if not re.fullmatch(r"\d{4}-\d{2}", month):
                raise ValueError
            start = datetime.date.fromisoformat(month + "-01")
            end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        else:
            if date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                raise ValueError
            start = (datetime.date.fromisoformat(date) if date else
                     datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).date())
            end = start
    except ValueError:
        raise HTTPException(status_code=400, detail="Use a valid YYYY-MM-DD date or YYYY-MM month")
    return start.isoformat(), end.isoformat()


def _audit_report(date: str | None, month: str | None, city: str, hub: str, cohort: str = "",
                  period: str | None = None, start_date: str | None = None,
                  end_date: str | None = None, shifts=None) -> tuple[dict, dict]:
    from web.audit_reporting import get_report, shift_filter
    if not any((date, month, period, start_date, end_date)):
        date = queries.latest_report_date()
    start, end = _report_period(date, month, period, start_date, end_date)
    city, hub = city.strip(), hub.strip()
    if len(city) > 128 or len(hub) > 128:
        raise HTTPException(status_code=400, detail="City or hub filter is too long")
    if cohort not in {"", "At Home", "ServiceHub", "Other", "Unknown"}:
        raise HTTPException(status_code=400, detail="Unknown FieldSpecialist group")
    try:
        shifts = shift_filter(shifts)
    except ValueError:
        raise HTTPException(status_code=400, detail="Unknown shift filter")
    filters = {"city": city, "hub": hub, "cohort": cohort,
               **({"start_date": start, "end_date": end, "period": "range"} if start_date or end_date else
                  {"period": period} if period == "pilot" else {"month": month} if month else {"date": start})}
    grouping = {"cohort": cohort} if cohort else {}
    if shifts:
        filters["shifts"] = shifts
        grouping["shifts"] = shifts
    return get_report(start, end, city=city, hub=hub, **grouping), filters


@app.get("/reports", response_class=HTMLResponse)
def audit_reports(request: Request, date: str | None = None, month: str | None = None,
                  city: str = "", hub: str = "", page: int = 1, cohort: str = "",
                  period: str | None = None, start_date: str | None = None,
                  end_date: str | None = None) -> Response:
    u = _evidence_user(request)
    from netra.appearance import RUBRIC_VERSION
    if page < 1:
        raise HTTPException(status_code=400, detail="Page must be positive")
    report, filters = _audit_report(date, month, city, hub, cohort, period, start_date, end_date,
                                    [] if request.query_params.get("all_shifts") == "1" else request.query_params.getlist("shifts"))
    pages = max(1, (len(report["rows"]) + 199) // 200)
    if page > pages:
        raise HTTPException(status_code=400, detail="Page is outside the report")
    response = templates.TemplateResponse(request, "audit_reports.html", {
        "active": "reports", **_ctx(u), "report": report, "filters": filters,
        "audit_checks": {c["key"]: c for c in _review_cells({"rubric_version": RUBRIC_VERSION})},
        "csv_query": urllib.parse.urlencode(filters, doseq=True), "page": page, "pages": pages,
        "review_query": urllib.parse.urlencode({"start_date": report["start"], "end_date": report["end"],
            "city": filters["city"], "cohort": filters["cohort"], "shifts": filters.get("shifts", [])}, doseq=True),
        "display_rows": report["rows"][(page - 1) * 200:page * 200],
        "first_row": (page - 1) * 200 + 1 if report["rows"] else 0,
        "last_row": min(page * 200, len(report["rows"])),
    })
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response


@app.get("/reports.csv")
def audit_reports_csv(request: Request, date: str | None = None, month: str | None = None,
                      city: str = "", hub: str = "", cohort: str = "", period: str | None = None,
                      start_date: str | None = None, end_date: str | None = None) -> Response:
    _evidence_user(request)
    from web.audit_reporting import csv_report
    report, filters = _audit_report(date, month, city, hub, cohort, period, start_date, end_date,
                                    [] if request.query_params.get("all_shifts") == "1" else request.query_params.getlist("shifts"))
    filename = f"netra-specialist-{report['start']}-to-{report['end']}.csv" if period in {"pilot", "range"} or start_date else f"netra-specialist-{filters.get('month') or filters['date']}.csv"
    return Response(csv_report(report), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "private, no-store, max-age=0",
    })


@app.get("/specialist", response_class=HTMLResponse)
def specialist(request: Request, q: str = "", emp_id: str | None = None,
            city: str | None = None, hub: str | None = None) -> Response:
    u = _evidence_user(request)
    term = q.strip()
    if len(term) > 128:
        raise HTTPException(status_code=400, detail="search is too long")
    profile = None
    if emp_id is not None:
        if not emp_id.strip() or len(emp_id) > 128 or city is None or hub is None:
            raise HTTPException(status_code=400, detail="selected FieldSpecialist needs ID, city, and hub")
        profile = queries.explorer_history(emp_id.strip(), city, hub)
        if profile is None:
            raise HTTPException(status_code=404, detail="FieldSpecialist not found")
    response = templates.TemplateResponse(request, "specialist.html",
                                          {"active": "intelligence", **_ctx(u), "q": term,
                                           "rows": queries.explorer_search(term) if term else [], "profile": profile})
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response


@app.get("/audit", response_class=HTMLResponse)
def audit(request: Request, date: str | None = None, city: str = "ALL", outcome: str = "ALL") -> Response:
    u = _evidence_user(request)
    import datetime
    if date is None:
        selected_date = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).date().isoformat()
    elif not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")
    else:
        try:
            selected_date = datetime.date.fromisoformat(date).isoformat()
        except ValueError:
            raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")
    cities = queries.explorer_cities()
    if city != "ALL" and city not in cities:
        raise HTTPException(status_code=400, detail="unknown city")
    valid_outcomes = {"ALL", "PASS", "FAIL", "CANNOT_ASSESS"}
    if outcome not in valid_outcomes:
        raise HTTPException(status_code=400, detail="unknown outcome")
    rows = queries.audit_day(selected_date, None if city == "ALL" else city,
                             None if outcome == "ALL" else outcome)
    response = templates.TemplateResponse(request, "audit.html",
                                          {"active": "intelligence", **_ctx(u), "date": selected_date,
                                           "city": city, "cities": cities, "outcome": outcome, "rows": rows})
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response


@app.get("/evidence/{submission_id}", response_class=HTMLResponse)
def evidence_case(submission_id: int, request: Request, evidence_id: int | None = None) -> Response:
    u = _evidence_user(request)
    if submission_id <= 0 or (evidence_id is not None and evidence_id <= 0):
        raise HTTPException(status_code=404, detail="submission not found")
    case = (queries.explorer_evidence(submission_id, evidence_id) if evidence_id is not None
            else queries.explorer_evidence(submission_id))
    if case is None:
        raise HTTPException(status_code=404, detail="submission not found")
    full, nails = _evidence_photo_pair(submission_id, case.get("evidence_id"))
    photos = ([full] if case["has_full"] else []) + ([nails] if case["has_nails"] else [])
    response = templates.TemplateResponse(request, "evidence_case.html",
                                          {"active": "intelligence", **_ctx(u), "case": case, "photos": photos})
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response


@app.get("/evidence/photo/{submission_id}/{which}")
def evidence_photo(submission_id: int, which: str, request: Request, evidence_id: int | None = None) -> Response:
    _evidence_user(request)
    if submission_id <= 0 or which not in ("full", "nails") or (evidence_id is not None and evidence_id <= 0):
        raise HTTPException(status_code=404, detail="photo not found")
    img = (queries.explorer_photo_bytes(submission_id, which, evidence_id) if evidence_id is not None
           else queries.explorer_photo_bytes(submission_id, which))
    if img is None:
        if PREVIEW:
            from fastapi.responses import FileResponse
            ph = Path(__file__).parent / "assets" / "netra-hero.png"
            if ph.exists():
                return FileResponse(str(ph), media_type="image/png", headers={"Cache-Control": "private, no-store, max-age=0"})
        raise HTTPException(status_code=404, detail="photo not found")
    return Response(content=img, media_type="image/jpeg", headers={"Cache-Control": "private, no-store, max-age=0"})


@app.get("/archive", response_class=HTMLResponse)
def archive(request: Request) -> Response:
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    rows = queries.archive()
    if not _can_view_audits(u):
        rows = [{**row, "bucket": "Reviewed"} for row in rows]
    return templates.TemplateResponse(request, "archive.html",
                                      {"active": "archive", **_ctx(u),
                                        "rows": rows})


@app.get("/archive/case/{item_id}", response_class=HTMLResponse)
def archive_case(item_id: int, request: Request) -> Response:
    """Settled human history; model comparisons require adjudication capability."""
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    c = queries.archive_case(item_id)
    if c is None:
        raise HTTPException(status_code=404, detail="reviewed case not found")
    if not _can_view_audits(u):
        c = {**c, "bucket": "Reviewed", "cells": [
            {key: value for key, value in cell.items() if key in {"key", "label", "human", "reason", "reason_text"}}
            for cell in c["cells"]]}
    full, nails = _photo_pair(item_id)
    photos = ([full] if c["has_full"] else []) + ([nails] if c["has_nails"] else [])
    response = templates.TemplateResponse(request, "archive_case.html",
                                         {"active": "archive", **_ctx(u), "case": c, "photos": photos})
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response


@app.get("/adjudicate", response_class=HTMLResponse)
def adjudicate(request: Request, pull: int = 0) -> Response:
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    if not _can_adjudicate(u):
        raise HTTPException(status_code=403, detail="adjudication requires the adjudicator role")
    rows = queries.adjudication_disagreements(min(pull, 100)) if pull else []
    # Attach photo URLs so the adjudicator can zoom the actual selfie per disagreement.
    # Live rows → the RBAC-gated streaming endpoint (keyed by review_item id); the
    # no-DB sample → the design-preview photos (no item_id). _photo_pair carries the
    # preview-aware prefix so the <img src> resolves in BOTH preview and prod.
    p = _url_prefix()
    for r in rows:
        iid = r.get("item_id")
        if iid is not None:
            full, nails = _photo_pair(iid)
            r["full_url"], r["nails_url"] = full["url"], nails["url"]
        else:
            r["full_url"] = f"{p}/sample-photo/full"
            r["nails_url"] = f"{p}/sample-photo/nails"
    return templates.TemplateResponse(request, "adjudicate.html",
                                      {"active": "adjudicate", **_ctx(u), "rows": rows})


class AdjudicateSave(BaseModel):
    rows: list  # [{emp, date, cell, truth}]


@app.post("/api/adjudicate/save")
def adjudicate_save(req: AdjudicateSave, request: Request) -> JSONResponse:
    u = _user(request)
    if u is None or not _can_adjudicate(u):
        return JSONResponse(status_code=403, content={"error": "requires adjudicator role"})
    valid = {"PASS", "FAIL", "CANNOT_ASSESS"}
    for r in req.rows:
        if r.get("truth") not in valid:
            return JSONResponse(status_code=400, content={"error": f"bad truth for {r.get('cell')}"})
    if PREVIEW or not queries._has_db():
        return JSONResponse(content={"ok": True, "saved": len(req.rows), "preview": True})
    from web.db import conn
    with conn() as c:
        for r in req.rows:
            c.execute(
                """INSERT INTO netra.adjudication (emp_id, sub_date, cell, truth_verdict, adjudicator)
                   VALUES (%s,%s,%s,%s,%s)
                   ON CONFLICT (emp_id, sub_date, cell) DO UPDATE SET
                     truth_verdict=EXCLUDED.truth_verdict, adjudicator=EXCLUDED.adjudicator, adjudicated_at=now()""",
                (r["emp"], r["date"], r["cell"], r["truth"], u["email"]))
    return JSONResponse(content={"ok": True, "saved": len(req.rows)})


@app.get("/review", response_class=HTMLResponse)
def review_worklist(request: Request) -> Response:
    u = _user(request)
    if u is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    if not _can_review(u):
        raise HTTPException(status_code=403, detail="reviewing requires the reviewer role")
    options = queries.review_filter_options()
    kwargs, filters = _review_filter_values(request, options)
    return templates.TemplateResponse(request, "worklist.html",
                                      {"active": "review", **_ctx(u), "items": queries.pending_cases(**kwargs),
                                       "total": queries.pending_count(**kwargs), "filters": filters,
                                       "filter_options": options, "start_date": kwargs["start"], "end_date": kwargs["end"],
                                       "review_query": urllib.parse.urlencode(filters, doseq=True)})


def _review_filter_values(request: Request, options: dict | None = None) -> tuple[dict, dict]:
    from web.audit_reporting import shift_filter
    params = request.query_params
    selected = params.get("date") or None
    start, end = params.get("start_date") or None, params.get("end_date") or None
    if not selected and not start and not end:
        selected = (options if options is not None else queries.review_filter_options())["latest_date"]
    start, end = _report_period(selected, None, start_date=start, end_date=end)
    city, cohort = params.get("city", "").strip(), params.get("cohort", "")
    if len(city) > 128 or cohort not in {"", "At Home", "ServiceHub", "Other", "Unknown"}:
        raise HTTPException(status_code=400, detail="Invalid city or FieldSpecialist group filter")
    try:
        shifts = shift_filter([] if params.get("all_shifts") == "1" else params.getlist("shifts"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Unknown shift filter")
    filters = {"start_date": start, "end_date": end, "city": city, "cohort": cohort}
    if shifts:
        filters["shifts"] = shifts
    return {"start": start, "end": end, "city": city, "cohort": cohort, "shifts": shifts}, filters


class ReviewSubmit(BaseModel):
    review_item_id: int
    cells: dict  # {cell: {verdict, reason: fixed-code-or-null, reason_text: Other explanation}}
    rubric_version: str | None = None
    request_fingerprint: str | None = None
    review_scope_token: str | None = None


@app.post("/api/review/submit")
def review_submit(req: ReviewSubmit, request: Request) -> JSONResponse:
    u = _user(request)
    if u is None:
        return JSONResponse(status_code=401, content={"error": "not authenticated"})
    if not _can_review(u):
        return JSONResponse(status_code=403, content={"error": "reviewing requires the reviewer role"})
    sess = u  # downstream uses sess["email"]
    case = queries.review_case(req.review_item_id)
    if case is None:
        return JSONResponse(status_code=404, content={"error": "review item not found"})
    if case.get("reviewed"):
        return JSONResponse(status_code=409, content={"error": "already reviewed (locked)"})
    rubric = case.get("rubric")
    if rubric and (req.rubric_version != rubric["rubric_version"] or
                   req.request_fingerprint != rubric["request_fingerprint"]):
        return JSONResponse(status_code=409, content={"error": "The review evidence changed. Reload before submitting."})
    scope = review_scope(case)
    expected = {c["key"]: c for c in _review_cells(rubric, one_image=scope.get('one_image', False))}
    if not scope["ready"]:
        return JSONResponse(status_code=409, content={"error": "Both model assessments must finish before saving. Reload when AI processing completes."})
    if scope["mode"] == FOCUSED_REVIEW:
        if req.review_scope_token != scope["token"]:
            return JSONResponse(status_code=409, content={"error": "The checks needing attention changed. Reload before submitting."})
        expected = {key: cell for key, cell in expected.items() if key in scope["reasons"]}
        if not expected:
            return JSONResponse(status_code=409, content={"error": "No checks currently need review. Return to the worklist."})
    if set(req.cells) != set(expected):
        return JSONResponse(status_code=400, content={"error": "Answer every displayed question exactly once"})
    # validate verdicts + required reason codes server-side (don't trust the client)
    valid_v = {"PASS", "FAIL", "CANNOT_ASSESS"}
    for cell, v in req.cells.items():
        if not isinstance(v, dict) or not isinstance(v.get("verdict"), str) or v["verdict"] not in valid_v:
            return JSONResponse(status_code=400, content={"error": f"bad verdict for {cell}"})
        if v.get("reason") is not None and not isinstance(v["reason"], str):
            return JSONResponse(status_code=400, content={"error": f"{cell}: reason must be a fixed code"})
        if v["verdict"] in ("FAIL", "CANNOT_ASSESS") and not v.get("reason"):
            return JSONResponse(status_code=400, content={"error": f"{cell}: {v['verdict']} needs a reason code"})
        allowed_reasons = (expected[cell]["fail_reasons"] if v["verdict"] == "FAIL" else
                           expected[cell]["ca_reasons"] if v["verdict"] == "CANNOT_ASSESS" else [])
        if v.get("reason") and v["reason"] not in {r["code"] for r in allowed_reasons}:
            return JSONResponse(status_code=400, content={"error": f"{cell}: invalid reason code"})
        text = v.get('reason_text')
        if text is not None and not isinstance(text, str):
            return JSONResponse(status_code=400, content={"error": f"{cell}: explanation must be text"})
        if text is not None and len(text) > 500:
            return JSONResponse(status_code=400, content={"error": f"{cell}: explanation must be at most 500 characters"})
        text = text.strip() if text else None
        if v.get('reason') == 'ca_other':
            if not text:
                return JSONResponse(status_code=400, content={"error": f"{cell}: Other needs an explanation"})
        elif text:
            return JSONResponse(status_code=400, content={"error": f"{cell}: explanation is only allowed for Other"})
        v['reason_text'] = text or None
    if rubric and "uploaded" in expected:
        upload = case.get("upload") or {}
        actual = req.cells["uploaded"]
        if (scope.get('one_image') and actual.get('verdict') == 'CANNOT_ASSESS'
                and actual.get('reason') == 'ca_one_image_submitted'):
            required = {'verdict': 'CANNOT_ASSESS', 'reason': 'ca_one_image_submitted'}
        elif not upload.get("source_known") or upload.get("presence_status") == "unknown":
            required = {"verdict": "CANNOT_ASSESS", "reason": "ca_source_unknown"}
        elif upload.get("full_uploaded") and upload.get("nails_uploaded"):
            required = {"verdict": "PASS", "reason": None}
        elif upload.get("presence_status") != "present":
            required = {"verdict": "CANNOT_ASSESS", "reason": "ca_not_expected"}
        else:
            reason = ("upload_missing_both" if not upload.get("full_uploaded") and not upload.get("nails_uploaded") else
                      "upload_missing_full" if not upload.get("full_uploaded") else "upload_missing_closeup")
            required = {"verdict": "FAIL", "reason": reason}
        if actual.get("verdict") != required["verdict"] or actual.get("reason") != required["reason"]:
            return JSONResponse(status_code=400, content={"error": "Upload answer must match the recorded Scheduler attendance and document facts"})
    if PREVIEW or not queries._has_db():
        return JSONResponse(content={"ok": True, "preview": True, "penalty": {"status": "preview"}})
    from web.db import conn
    with conn() as c:
        if rubric:
            r = c.execute(
                """INSERT INTO netra.review (review_item_id, reviewer_email, rubric_version, request_fingerprint, review_mode)
                   VALUES (%s,%s,%s,%s,%s) ON CONFLICT (review_item_id) DO NOTHING RETURNING id""",
                (req.review_item_id, sess["email"], rubric["rubric_version"], rubric["request_fingerprint"], scope["mode"])).fetchone()
        else:
            r = c.execute(
                """INSERT INTO netra.review (review_item_id, reviewer_email) VALUES (%s,%s)
                   ON CONFLICT (review_item_id) DO NOTHING RETURNING id""",
                (req.review_item_id, sess["email"])).fetchone()
        if not r:
            return JSONResponse(status_code=409, content={"error": "already reviewed (locked)"})
        for cell, v in req.cells.items():
            c.execute("INSERT INTO netra.review_cell (review_id, cell, verdict, reason_code, reason_text) VALUES (%s,%s,%s,%s,%s)",
                      (r["id"], cell, v["verdict"], v.get("reason"), v.get('reason_text')))
        c.execute("UPDATE netra.review_item SET status='reviewed' WHERE id=%s", (req.review_item_id,))
        row = c.execute(
            """SELECT s.sub_date::text AS sub_date, s.scheduler_specialist_id
               FROM netra.review_item ri JOIN netra.submission s ON s.id=ri.submission_id
               WHERE ri.id=%s""", (req.review_item_id,)).fetchone()

    failed = [cell for cell, v in req.cells.items() if v["verdict"] == "FAIL"]
    if rubric:
        from netra.appearance import REVIEW_ONLY_CODES
        actionable = sorted(set(failed) - REVIEW_ONLY_CODES)
        penalty = {"status": "unmapped" if actionable else "review_only" if failed else "no_violations",
                   "cells": actionable}
    else:
        penalty = _write_back_penalties(row, failed, sess["email"])
    return JSONResponse(content={"ok": True, "penalty": penalty})


def _write_back_penalties(row: dict | None, failed_cells: list[str], reviewer: str) -> dict:
    """Push reviewer-CONFIRMED failures to the scheduler as penalties.

    Runs only on cells the human marked FAIL — never raw Netra output. Fail-soft:
    a scheduler outage or an expired token must not lose the review that was just
    saved, so every failure is reported in the response instead of raised.

    Returns a small status dict for the UI; `written` is what actually happened,
    so a dry-run (PENALTY_WRITEBACK unset) is visibly distinct from a real write.
    """
    if not failed_cells:
        return {"status": "no_violations"}
    if not row or not row.get("scheduler_specialist_id"):
        # Sheet-source or pre-004 rows have no scheduler identity. Skip loudly:
        # guessing an id would penalize the WRONG person.
        return {"status": "skipped", "reason": "submission has no scheduler_specialist_id"}
    import logging
    try:
        from netra.config import CONFIG
        from netra.penalty_client import PenaltyClient
        from netra.token_store import TokenStore
        token = TokenStore(CONFIG.scheduler_token_path).get_token()
        results = PenaltyClient(token).penalize_confirmed_cells(
            row["scheduler_specialist_id"], row["sub_date"], set(failed_cells))
    except Exception as e:
        logging.getLogger("netra.web").warning(
            "penalty write-back failed (reviewer=%s): %s", reviewer, e)
        return {"status": "error", "reason": type(e).__name__}
    dry = any(r.get("dry_run") for r in results)
    return {"status": "dry_run" if dry else "written", "count": len(results),
            "cells": sorted(failed_cells)}


from web.review_feedback import router as feedback_router  # noqa: E402
from web.frontend_v2 import router as frontend_v2_router  # noqa: E402
app.include_router(feedback_router)
app.include_router(frontend_v2_router)
