"""Optional human observations and product feedback; never changes audit outcomes."""
from __future__ import annotations

from collections import Counter
import csv
from datetime import date
import io
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from web import db

router = APIRouter()


def _access(request: Request, *, write: bool = False, admin: bool = False):
    from web import app as main
    user = main._user(request)
    if user is None:
        raise HTTPException(401, "Not authenticated")
    allowed = ("rbac_admin" in main._user_tiers(user) if admin else main._can_review(user)
               if write else main._can_review(user) or main._can_adjudicate(user))
    if not allowed:
        raise HTTPException(403, "This action requires the appropriate Netra role")
    return user


def _item(item_id: int):
    row = db.fetchone("SELECT id FROM netra.review_item WHERE id=%s", (item_id,))
    if not row:
        raise HTTPException(404, "Review not found")


class CommentInput(BaseModel):
    body: str = Field(min_length=1, max_length=2000)
    request_id: UUID


class ObservationInput(BaseModel):
    codes: list[str] = Field(min_length=1, max_length=40)


class IssueInput(BaseModel):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    label: str = Field(min_length=1, max_length=160)


class IssueState(BaseModel):
    active: bool


@router.get("/api/review/{item_id}/feedback")
def case_feedback(item_id: int, request: Request):
    user = _access(request)
    _item(item_id)
    # Own annotations only: another reviewer must not prime a blind case.
    return {
        "issues": db.fetchall("SELECT code,label FROM netra.grooming_issue WHERE active ORDER BY label"),
        "observations": db.fetchall("""SELECT issue_code,issue_label,created_at FROM netra.review_observation
            WHERE review_item_id=%s AND author=%s ORDER BY id""", (item_id, user["email"])),
        "comments": db.fetchall("""SELECT body,created_at FROM netra.review_comment
            WHERE review_item_id=%s AND author=%s ORDER BY id""", (item_id, user["email"])),
    }


@router.post("/api/review/{item_id}/comments")
def add_comment(item_id: int, payload: CommentInput, request: Request):
    user = _access(request, write=True)
    _item(item_id)
    body = payload.body.strip()
    if not body:
        raise HTTPException(400, "Enter a comment before saving")
    with db.conn() as connection:
        row = connection.execute("""INSERT INTO netra.review_comment
            (review_item_id,body,author,request_id) VALUES (%s,%s,%s,%s)
            ON CONFLICT(author,request_id) DO NOTHING RETURNING id""",
            (item_id, body, user["email"], payload.request_id)).fetchone()
        if not row:
            old = connection.execute("""SELECT id,review_item_id,body FROM netra.review_comment
                WHERE author=%s AND request_id=%s""", (user["email"], payload.request_id)).fetchone()
            if not old or old["review_item_id"] != item_id or old["body"] != body:
                raise HTTPException(409, "This comment request was already used; reload before saving")
            row = old
    return {"ok": True, "id": row["id"]}


@router.post("/api/review/{item_id}/observations")
def add_observations(item_id: int, payload: ObservationInput, request: Request):
    user = _access(request, write=True)
    _item(item_id)
    codes = sorted(set(payload.codes))
    with db.conn() as connection:
        issues = connection.execute("""SELECT code,label FROM netra.grooming_issue
            WHERE code=ANY(%s) AND active FOR SHARE""", (codes,)).fetchall()
        if {row["code"] for row in issues} != set(codes):
            raise HTTPException(400, "Choose active grooming issues from the list")
        for row in issues:
            connection.execute("""INSERT INTO netra.review_observation
                (review_item_id,issue_code,issue_label,author) VALUES (%s,%s,%s,%s)
                ON CONFLICT(review_item_id,issue_code,author) DO NOTHING""",
                (item_id, row["code"], row["label"], user["email"]))
    return {"ok": True, "saved": len(codes)}


@router.post("/api/grooming-issues")
def add_issue(payload: IssueInput, request: Request):
    user = _access(request, admin=True)
    label = payload.label.strip()
    if not label:
        raise HTTPException(400, "Issue label is required")
    with db.conn() as connection:
        row = connection.execute("""INSERT INTO netra.grooming_issue(code,label,created_by)
            VALUES (%s,%s,%s) ON CONFLICT(code) DO NOTHING RETURNING code""",
            (payload.code, label, user["email"])).fetchone()
        if not row:
            raise HTTPException(409, "Issue code already exists; use a new code to preserve history")
    return {"ok": True}


@router.post("/api/grooming-issues/{code}/state")
def issue_state(code: str, payload: IssueState, request: Request):
    _access(request, admin=True)
    with db.conn() as connection:
        row = connection.execute("UPDATE netra.grooming_issue SET active=%s WHERE code=%s RETURNING code",
                                 (payload.active, code)).fetchone()
        if not row:
            raise HTTPException(404, "Issue not found")
    return {"ok": True}


def feedback_rows(user: dict, start: str = "", end: str = "", city: str = "", cohort: str = "", shifts=None):
    from web import app as main
    from web.audit_reporting import shift_filter
    try:
        if start:
            date.fromisoformat(start)
        if end:
            date.fromisoformat(end)
        if start and end and start > end:
            raise ValueError
        if start and end and (date.fromisoformat(end) - date.fromisoformat(start)).days > 365:
            raise ValueError
        shifts = shift_filter(shifts)
    except ValueError:
        raise HTTPException(400, "Choose valid shifts and a date range of at most 366 days")
    if len(city) > 128 or cohort not in {"", "At Home", "ServiceHub", "Other", "Unknown"}:
        raise HTTPException(400, "Invalid city or category")
    author = "" if main._can_adjudicate(user) else user["email"]
    rows = db.fetchall("""SELECT f.kind,f.id,f.review_item_id,ri.status,s.emp_id,s.sub_date::text AS date,
        s.city,COALESCE(a.cohort,'Unknown') AS cohort,COALESCE(a.shifts,ARRAY['Unknown']::text[]) AS shifts,
        f.issue_code,f.text,f.author,f.created_at
        FROM (
            SELECT 'comment' AS kind,id,review_item_id,NULL::text AS issue_code,body AS text,author,created_at
            FROM netra.review_comment
            UNION ALL
            SELECT 'issue',id,review_item_id,issue_code,issue_label,author,created_at FROM netra.review_observation
        ) f JOIN netra.review_item ri ON ri.id=f.review_item_id
        JOIN netra.submission s ON s.id=ri.submission_id
        LEFT JOIN netra.audit_attendance a ON a.emp_id=s.emp_id AND a.audit_date=s.sub_date
        WHERE (%s='' OR f.author=%s) AND (%s='' OR s.sub_date>=%s::date)
          AND (%s='' OR s.sub_date<=%s::date) AND (%s='' OR s.city=%s)
          AND (%s='' OR COALESCE(a.cohort,'Unknown')=%s)
          AND (%s::text[]='{}' OR COALESCE(a.shifts,ARRAY['Unknown']::text[]) && %s::text[])
        ORDER BY f.created_at DESC,f.kind,f.id DESC""",
        (author, author, start, start or None, end, end or None, city, city, cohort, cohort, shifts, shifts))
    return rows


def feedback_csv(rows: list[dict]) -> str:
    output = io.StringIO(newline="")
    fields = ["kind", "id", "review_item_id", "emp_id", "date", "city", "cohort", "shifts", "issue_code", "text", "author", "created_at"]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        values = {key: row.get(key) for key in fields}
        for key, value in values.items():
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                values[key] = "'" + value
        writer.writerow(values)
    return output.getvalue()


@router.get("/feedback")
def feedback_page(request: Request, start: str = "", end: str = "", city: str = "", cohort: str = ""):
    from web import app as main
    from urllib.parse import urlencode
    user = _access(request)
    from web.audit_reporting import shift_filter
    try:
        shifts = shift_filter([] if request.query_params.get("all_shifts") == "1" else request.query_params.getlist("shifts"))
    except ValueError:
        raise HTTPException(400, "Unknown shift filter")
    rows = feedback_rows(user, start, end, city, cohort, shifts)
    distinct = {(row["issue_code"], row["text"], row["cohort"], row["review_item_id"])
                for row in rows if row["kind"] == "issue"}
    counts = Counter(key[:3] for key in distinct)
    filters = dict(start=start, end=end, city=city, cohort=cohort, shifts=shifts)
    return main.templates.TemplateResponse(request, "feedback.html", {
        **main._ctx(user), "active": "feedback", "filters": filters,
        "csv_query": urlencode(filters, doseq=True), "rows": rows[:500], "total": len(rows),
        "cities": [row["city"] for row in db.fetchall("SELECT DISTINCT city FROM netra.submission WHERE city IS NOT NULL ORDER BY city")],
        "issue_counts": [{"code": key[0], "label": key[1], "cohort": key[2], "count": count}
                         for key, count in sorted(counts.items())],
        "all_feedback": main._can_adjudicate(user), "can_manage_issues": "rbac_admin" in main._user_tiers(user),
        "issues": db.fetchall("SELECT code,label,active FROM netra.grooming_issue ORDER BY label")
                  if "rbac_admin" in main._user_tiers(user) else [],
    }, headers={"Cache-Control": "private, no-store"})


@router.get("/feedback.csv")
def feedback_export(request: Request, start: str = "", end: str = "", city: str = "", cohort: str = ""):
    user = _access(request)
    shifts = [] if request.query_params.get("all_shifts") == "1" else request.query_params.getlist("shifts")
    return Response(feedback_csv(feedback_rows(user, start, end, city, cohort, shifts)), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="netra-reviewer-feedback.csv"',
                             "Cache-Control": "private, no-store"})
