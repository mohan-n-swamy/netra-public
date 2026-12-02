"""Read queries for the webapp pages. Each returns plain dicts. When no Postgres is
configured (local design preview), returns representative SAMPLE data so every page
renders — the prod path runs the same function against the DB. Toggle by DB presence.
"""
from __future__ import annotations

import json
import os


def _has_db() -> bool:
    return bool(os.environ.get("NETRA_DATABASE_URL") or os.environ.get("NETRA_PG_PASSWORD"))


_CURRENT_PENDING = """ri.status='pending' AND
    (ri.evidence_id=s.current_evidence_id OR
     (s.current_evidence_id IS NULL AND ri.rubric_version IS NULL))"""


# ── Dashboard ────────────────────────────────────────────────────────────────
def dashboard(days: int = 14) -> dict:
    if not _has_db():
        return _sample_dashboard()
    from web.db import fetchall, fetchone
    today = fetchone(
        """SELECT count(*) AS volume,
                  count(*) FILTER (WHERE overall_status='FAIL') AS fails,
                  count(*) FILTER (WHERE overall_status='CANNOT_ASSESS') AS indet,
                  coalesce(sum(cost_usd),0) AS cost_usd
           FROM netra.submission
           WHERE sub_date = (now() AT TIME ZONE 'Asia/Kolkata')::date""") or {}
    pending = pending_count()
    cal = fetchall(
        """SELECT cal_date, volume, agreement_pct, sidelane_agreement, cost_inr
           FROM netra.daily_calibration ORDER BY cal_date DESC LIMIT %s""", (days,))
    # Only surface reviewable cases: pending AND has at least one photo (a photo-less
    # submission can't be scored). Newest first, then bucket — so a reviewer never lands on
    # a stale/blank case ahead of today's work.
    worklist = fetchall(
        f"""SELECT ri.id, s.emp_id, s.sub_date, s.city, ri.bucket
           FROM netra.review_item ri JOIN netra.submission s ON s.id=ri.submission_id
            WHERE {_CURRENT_PENDING}
             AND (ri.rubric_version IS NOT NULL OR s.full_image IS NOT NULL OR s.nails_image IS NOT NULL)
           ORDER BY s.sub_date DESC, ri.bucket LIMIT 200""")
    vol = today.get("volume") or 0
    cost_usd = float(today.get("cost_usd") or 0)
    return {
        "volume": vol, "fails": today.get("fails") or 0, "indet": today.get("indet") or 0,
        "pending": pending, "cost_usd": cost_usd, "cost_inr": cost_usd * 100,
        "cost_per_specialist_inr": round(cost_usd * 100 / vol, 2) if vol else 0,
        "agreement_pct": (cal[0]["agreement_pct"] if cal else None),
        "sidelane_agreement": (cal[0]["sidelane_agreement"] if cal else None),
        "chart": list(reversed([{"d": str(r["cal_date"]), "inr": float(r["cost_inr"] or 0),
                                 "per": round(float(r["cost_inr"] or 0) / (r["volume"] or 1), 2)} for r in cal])),
        "worklist": worklist,
    }


def _sample_dashboard() -> dict:
    import datetime
    base = datetime.date(2026, 6, 13)
    chart = []
    for i in range(14):
        d = base + datetime.timedelta(days=i)
        vol = 50 + (i * 3) % 25
        inr = vol * 1.7
        chart.append({"d": d.isoformat(), "inr": round(inr, 2), "per": round(inr / vol, 2)})
    work = [
        {"id": 1, "emp_id": "4948", "sub_date": "2026-06-26", "city": "Bengaluru", "bucket": "sidelane_penalty"},
        {"id": 2, "emp_id": "2399", "sub_date": "2026-06-26", "city": "Bengaluru", "bucket": "sidelane_penalty"},
        {"id": 3, "emp_id": "3001", "sub_date": "2026-06-26", "city": "Mumbai", "bucket": "indeterminate"},
        {"id": 4, "emp_id": "5055", "sub_date": "2026-06-26", "city": "Delhi", "bucket": "control_pass"},
        {"id": 5, "emp_id": "1846", "sub_date": "2026-05-02", "city": "Hyderabad", "bucket": "historical_drift"},
    ]
    return {"volume": 58, "fails": 11, "indet": 4, "pending": len(work),
            "cost_usd": 0.99, "cost_inr": 99.0, "cost_per_specialist_inr": 1.71,
            "agreement_pct": 73.0, "sidelane_agreement": 81.0, "chart": chart, "worklist": work}


# ── Archive ──────────────────────────────────────────────────────────────────
def archive(limit: int = 200) -> list[dict]:
    if not _has_db():
        return [
            {"item_id": 1, "emp_id": "4948", "sub_date": "2026-06-25", "city": "Bengaluru", "bucket": "sidelane_penalty",
             "reviewer": "staff2@ops.example.org", "reviewed_at": "2026-06-25 18:20", "verdict": "FAIL"},
            {"item_id": 2, "emp_id": "2731", "sub_date": "2026-06-25", "city": "Mumbai", "bucket": "control_pass",
             "reviewer": "staff2@ops.example.org", "reviewed_at": "2026-06-25 18:11", "verdict": "PASS"},
        ]
    from web.db import fetchall
    return fetchall(
        """SELECT ri.id AS item_id, s.emp_id, s.sub_date, s.city, ri.bucket,
                  r.reviewer_email AS reviewer, r.reviewed_at,
                  (SELECT string_agg(rc.cell||':'||rc.verdict, ', ') FROM netra.review_cell rc
                     WHERE rc.review_id=r.id AND rc.verdict='FAIL') AS fails
           FROM netra.review r
           JOIN netra.review_item ri ON ri.id=r.review_item_id
           JOIN netra.submission s ON s.id=ri.submission_id
           ORDER BY r.reviewed_at DESC LIMIT %s""", (limit,))


def archive_case(item_id: int) -> dict | None:
    """One SETTLED (reviewed) case for the read-only archive drill-in: header + each
    cell's HUMAN (reviewer) verdict alongside NETRA's original verdict, side by side.
    Returns None if the item doesn't exist or isn't reviewed yet."""
    if not _has_db():
        # sample mirrors the archive() no-db rows (item_id 1/2)
        hdr = {1: ("4948", "2026-06-25", "Bengaluru", "sidelane_penalty", "staff2@ops.example.org", "2026-06-25 18:20"),
               2: ("2731", "2026-06-25", "Mumbai", "control_pass", "staff2@ops.example.org", "2026-06-25 18:11")}.get(item_id)
        if not hdr:
            return None
        emp, date, city, bucket, reviewer, when = hdr
        demo = {"nail_trimmed": ("PASS", "PASS"), "hair_groomed": ("PASS", "PASS"),
                "clean_shave": ("FAIL", "PASS"), "neat_uf": ("PASS", "PASS"),
                "uf_ironed": ("PASS", "PASS"), "jewellery": ("PASS", "FAIL"),
                "shoes_type": ("PASS", "PASS"), "shoe_polished": ("PASS", "PASS")}
        cells = [{"key": k, "label": _CELL_LABELS.get(k, k), "human": h, "netra": n}
                 for k, (h, n) in demo.items()]
        return {"item_id": item_id, "emp_id": emp, "sub_date": date, "city": city,
                "bucket": bucket, "reviewer": reviewer, "reviewed_at": when,
                "has_full": True, "has_nails": True, "cells": cells}
    from web.db import fetchone, fetchall
    hdr = fetchone(
        """SELECT ri.id AS item_id, s.id AS submission_id, s.emp_id, s.sub_date::text AS sub_date, s.city, ri.bucket,
                  r.reviewer_email AS reviewer, r.reviewed_at, r.rubric_version, r.request_fingerprint, r.review_mode,
                  (CASE WHEN ri.evidence_id IS NULL THEN s.full_image ELSE e.full_image END IS NOT NULL) AS has_full,
                  (CASE WHEN ri.evidence_id IS NULL THEN s.nails_image ELSE e.nails_image END IS NOT NULL) AS has_nails
           FROM netra.review r
           JOIN netra.review_item ri ON ri.id=r.review_item_id
           JOIN netra.submission s ON s.id=ri.submission_id
           LEFT JOIN netra.audit_evidence e ON e.id=ri.evidence_id
           WHERE ri.id=%s""", (item_id,))
    if not hdr:
        return None
    # per-cell: human (review_cell) LEFT JOIN Netra (cell_result), one row per cell.
    rows = fetchall(
        """SELECT rc.cell AS key, rc.verdict AS human, rc.reason_code, rc.reason_text, cr.verdict AS netra
           FROM netra.review_item ri
           JOIN netra.submission s ON s.id=ri.submission_id
           JOIN netra.review rv ON rv.review_item_id=ri.id
           JOIN netra.review_cell rc ON rc.review_id=rv.id
           LEFT JOIN netra.cell_result cr ON cr.submission_id=s.id AND cr.cell=rc.cell
           WHERE ri.id=%s
           ORDER BY array_position(%s::text[], rc.cell), rc.cell""",
        (item_id, list(_CELL_LABELS.keys())))
    from web.audit_reporting import slot_labels, slot_names
    audits = {}
    if hdr.get("rubric_version"):
        audits = {a["model"]: a for a in fetchall("""SELECT DISTINCT ON (model) model,status,api_called,answers
            FROM netra.model_audit WHERE submission_id=%s AND rubric_version=%s AND request_fingerprint=%s
            ORDER BY model,id DESC""", (hdr["submission_id"], hdr["rubric_version"], hdr["request_fingerprint"]))}
    picks = slot_names(audits)
    hdr["model_labels"] = slot_labels(picks.values())
    answers = {slot: audits[name]["answers"] if name else {} for slot, name in picks.items()}
    hdr["cells"] = [{"key": r["key"], "label": _CELL_LABELS.get(r["key"], r["key"].replace("_", " ")),
                     "human": r["human"], "netra": r["netra"], "reason": r["reason_code"],
                     "reason_text": r.get("reason_text"),
                     "decisions": answers["decisions"].get(r["key"], {}).get("verdict"),
                     "chat": answers["chat"].get(r["key"], {}).get("verdict")}
                    for r in rows]
    from web.audit_review import FOCUSED_REVIEW
    from netra.appearance import QUESTIONS
    hdr["review_mode"] = "focused" if hdr.get("review_mode") == FOCUSED_REVIEW else "blind"
    hdr["omitted_cell_count"] = (len(QUESTIONS) + 1 - len(rows)) if hdr["review_mode"] == "focused" else 0
    return hdr


# ── FieldSpecialist Explorer / Daily Audit (read-only) ───────────────────────────────
# These pages intentionally use submission grain. They never create review, proposal,
# Scheduler, or photo state; they only make existing evidence easier to find.
_EXPLORER_SAMPLE = [
    {"submission_id": 101, "emp_id": "4948", "name": "Rahul Kumar", "city": "Bengaluru", "hub": "Southgate", "sub_date": "2026-07-18", "overall_status": "FAIL", "has_full": True, "has_nails": True, "penalty_state": "NO_PERSISTED_PROPOSAL", "cells_summary": "Clean shave, Shoes polished"},
    {"submission_id": 102, "emp_id": "4948", "name": "Rahul Kumar", "city": "Bengaluru", "hub": "Southgate", "sub_date": "2026-07-17", "overall_status": "PASS", "has_full": True, "has_nails": True, "penalty_state": "NO_PERSISTED_PROPOSAL", "cells_summary": "All eight fields pass"},
    {"submission_id": 103, "emp_id": "7721", "name": "Rahul Kumar", "city": "Mumbai", "hub": "Westgate", "sub_date": "2026-07-18", "overall_status": "PASS", "has_full": True, "has_nails": False, "penalty_state": "NO_PERSISTED_PROPOSAL", "cells_summary": "All eight fields pass"},
]


def _sample_penalty_state(submission_id: int) -> str:
    row = next((r for r in _EXPLORER_SAMPLE if r["submission_id"] == submission_id), None)
    return row["penalty_state"] if row else "NO_PERSISTED_PROPOSAL"


def explorer_search(term: str, limit: int = 50) -> list[dict]:
    """Search one FieldSpecialist identity by ID/name. City/hub are mandatory result fields."""
    term = term.strip()
    if not term:
        return []
    if not _has_db():
        needle = term.lower()
        matches: dict[tuple[str, str | None, str | None], dict] = {}
        for r in _EXPLORER_SAMPLE:
            if needle not in r["emp_id"].lower() and not r["name"].lower().startswith(needle):
                continue
            key = (r["emp_id"], r["city"], r["hub"])
            item = matches.setdefault(key, {"emp_id": r["emp_id"], "name": r["name"], "city": r["city"], "hub": r["hub"], "latest_date": r["sub_date"], "submission_count": 0})
            item["submission_count"] += 1
        return list(matches.values())[:limit]
    from web.db import fetchall
    # Escape SQL LIKE metacharacters: a literal '%' or '_' must never turn an
    # identity lookup into a directory enumeration.
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = f"{escaped}%"
    return fetchall(
        """SELECT s.emp_id, max(s.name) AS name, s.city, s.hub,
                  max(s.sub_date)::text AS latest_date, count(*)::int AS submission_count
           FROM netra.submission s
           WHERE s.emp_id ILIKE %s ESCAPE E'\\\\' OR coalesce(s.name, '') ILIKE %s ESCAPE E'\\\\'
           GROUP BY s.emp_id, s.city, s.hub
           ORDER BY max(s.sub_date) DESC, s.emp_id, s.city, s.hub
           LIMIT %s""", (like, like, limit))


def explorer_history(emp_id: str, city: str | None = None, hub: str | None = None, limit: int = 200) -> dict | None:
    """Identity plus date-wise submissions. No record is averaged or merged."""
    if not _has_db():
        rows = [dict(r) for r in _EXPLORER_SAMPLE if r["emp_id"] == emp_id and (city is None or r["city"] == city) and (hub is None or r["hub"] == hub)][:limit]
        if not rows:
            return None
        first = rows[0]
        return {"emp_id": emp_id, "name": first["name"], "city": first["city"], "hub": first["hub"], "rows": rows}
    from web.db import fetchall
    where = ["s.emp_id=%s"]
    params: list[object] = [emp_id]
    if city is not None:
        where.append("s.city IS NOT DISTINCT FROM %s")
        params.append(city)
    if hub is not None:
        where.append("s.hub IS NOT DISTINCT FROM %s")
        params.append(hub)
    params.append(limit)
    rows = fetchall(
        """SELECT s.id AS submission_id, s.emp_id, s.name, s.city, s.hub, s.sub_date::text AS sub_date,
                  s.overall_status, (s.full_image IS NOT NULL) AS has_full,
                  (s.nails_image IS NOT NULL) AS has_nails,
                  coalesce(string_agg(DISTINCT (cr.cell || ': ' || cr.verdict), ', ' ORDER BY (cr.cell || ': ' || cr.verdict)), '') AS cells_summary,
                  CASE WHEN count(p.id)=0 THEN 'NO_PERSISTED_PROPOSAL'
                       WHEN bool_or(p.state='UNMAPPED') THEN 'UNMAPPED'
                       WHEN bool_or(p.state='VOIDED') THEN 'VOIDED'
                       WHEN bool_or(p.state='UNKNOWN') THEN 'UNKNOWN'
                       WHEN bool_or(p.state='IDENTITY_DATE_MISMATCH') THEN 'IDENTITY_DATE_MISMATCH'
                       WHEN bool_or(p.state='POST_VERIFY_MISMATCH') THEN 'POST_VERIFY_MISMATCH'
                       WHEN bool_or(p.state='FAILED') THEN 'WRITE_FAILED'
                       WHEN bool_or(p.state IN ('POST_PENDING','POSTING')) THEN 'WRITE_PENDING'
                       WHEN bool_or(p.state='SUCCEEDED') THEN 'WRITE_SUCCEEDED'
                       ELSE 'PROPOSAL_STATE_MIXED' END AS penalty_state
           FROM netra.submission s
           LEFT JOIN netra.cell_result cr ON cr.submission_id=s.id
           LEFT JOIN netra.review_item ri ON ri.submission_id=s.id
           LEFT JOIN netra.review rv ON rv.review_item_id=ri.id
           LEFT JOIN netra.penalty_proposal p ON p.review_id=rv.id
           WHERE {' AND '.join(where)}
           GROUP BY s.id
           ORDER BY s.sub_date DESC, s.id DESC
           LIMIT %s""", tuple(params))
    if not rows:
        return None
    first = rows[0]
    return {"emp_id": emp_id, "name": first.get("name"), "city": first.get("city"), "hub": first.get("hub"), "rows": rows}


def explorer_cities() -> list[str]:
    if not _has_db():
        return sorted({r["city"] for r in _EXPLORER_SAMPLE if r.get("city")})
    from web.db import fetchall
    return [r["city"] for r in fetchall("SELECT DISTINCT city FROM netra.submission WHERE city IS NOT NULL AND city<>'' ORDER BY city")]


def audit_day(sub_date: str, city: str | None = None, outcome: str | None = None, limit: int = 200) -> list[dict]:
    """Selected day's submission evidence. `city`/`outcome` have route-level allowlists."""
    if not _has_db():
        rows = [dict(r) for r in _EXPLORER_SAMPLE if r["sub_date"] == sub_date]
        if city:
            rows = [r for r in rows if r["city"] == city]
        if outcome:
            rows = [r for r in rows if r["overall_status"] == outcome]
        return rows[:limit]
    from web.db import fetchall
    where = ["s.sub_date=%s"]
    params: list[object] = [sub_date]
    if city:
        where.append("s.city=%s")
        params.append(city)
    if outcome:
        where.append("s.overall_status=%s")
        params.append(outcome)
    params.append(limit)
    return fetchall(
        f"""SELECT s.id AS submission_id, s.emp_id, s.name, s.city, s.hub, s.sub_date::text AS sub_date,
                   s.overall_status, (s.full_image IS NOT NULL) AS has_full,
                   (s.nails_image IS NOT NULL) AS has_nails,
                   coalesce(string_agg(DISTINCT (cr.cell || ': ' || cr.verdict), ', ' ORDER BY (cr.cell || ': ' || cr.verdict)), '') AS cells_summary,
                   CASE WHEN count(p.id)=0 THEN 'NO_PERSISTED_PROPOSAL'
                        WHEN bool_or(p.state='UNMAPPED') THEN 'UNMAPPED'
                        WHEN bool_or(p.state='VOIDED') THEN 'VOIDED'
                        WHEN bool_or(p.state='UNKNOWN') THEN 'UNKNOWN'
                        WHEN bool_or(p.state='IDENTITY_DATE_MISMATCH') THEN 'IDENTITY_DATE_MISMATCH'
                        WHEN bool_or(p.state='POST_VERIFY_MISMATCH') THEN 'POST_VERIFY_MISMATCH'
                        WHEN bool_or(p.state='FAILED') THEN 'WRITE_FAILED'
                        WHEN bool_or(p.state IN ('POST_PENDING','POSTING')) THEN 'WRITE_PENDING'
                        WHEN bool_or(p.state='SUCCEEDED') THEN 'WRITE_SUCCEEDED'
                        ELSE 'PROPOSAL_STATE_MIXED' END AS penalty_state
            FROM netra.submission s
            LEFT JOIN netra.cell_result cr ON cr.submission_id=s.id
            LEFT JOIN netra.review_item ri ON ri.submission_id=s.id
            LEFT JOIN netra.review rv ON rv.review_item_id=ri.id
            LEFT JOIN netra.penalty_proposal p ON p.review_id=rv.id
            WHERE {' AND '.join(where)}
            GROUP BY s.id
            ORDER BY s.id DESC
            LIMIT %s""", tuple(params))


def explorer_evidence(submission_id: int, evidence_id: int | None = None) -> dict | None:
    """One read-only evidence record: Netra cells, locked reviewer cells, proposal/write facts."""
    if not _has_db():
        if evidence_id is not None:
            return None
        hdr = next((dict(r) for r in _EXPLORER_SAMPLE if r["submission_id"] == submission_id), None)
        if not hdr:
            return None
        cells = [{"key": key, "label": _CELL_LABELS[key], "netra": "FAIL" if key in {"clean_shave", "shoe_polished"} and hdr["overall_status"] == "FAIL" else "PASS", "reviewer": None}
                 for key in _CELL_LABELS]
        return {**hdr, "cells": cells, "proposals": []}
    from web.db import fetchall, fetchone
    hdr = fetchone(
        """SELECT s.id AS submission_id,e.id AS evidence_id,e.rubric_version,e.request_fingerprint,
                  s.emp_id, s.name, s.city, s.hub, s.sub_date::text AS sub_date,
                  s.overall_status, (CASE WHEN e.id IS NULL THEN s.full_image ELSE e.full_image END IS NOT NULL) AS has_full,
                  (CASE WHEN e.id IS NULL THEN s.nails_image ELSE e.nails_image END IS NOT NULL) AS has_nails
           FROM netra.submission s LEFT JOIN netra.audit_evidence e
           ON e.id=COALESCE(%s,s.current_evidence_id) AND e.submission_id=s.id
           WHERE s.id=%s AND (%s::bigint IS NULL OR e.id=%s)""", (evidence_id, submission_id, evidence_id, evidence_id))
    if not hdr:
        return None
    cells = fetchall(
        """SELECT cr.cell AS key, cr.verdict AS netra, rc.verdict AS reviewer
           FROM netra.cell_result cr
           LEFT JOIN netra.review_item ri ON ri.submission_id=cr.submission_id AND ri.rubric_version IS NULL
           LEFT JOIN netra.review rv ON rv.review_item_id=ri.id
           LEFT JOIN netra.review_cell rc ON rc.review_id=rv.id AND rc.cell=cr.cell
           WHERE cr.submission_id=%s
           ORDER BY array_position(%s::text[], cr.cell)""", (submission_id, list(_CELL_LABELS.keys())))
    proposals = fetchall(
        """SELECT p.cell, p.reason_code, p.state, p.mapping_version, p.scheduler_type_id,
                  w.state AS write_state, w.finished_at::text AS written_at, w.error_detail
           FROM netra.penalty_proposal p
           JOIN netra.review rv ON rv.id=p.review_id
           JOIN netra.review_item ri ON ri.id=rv.review_item_id
           LEFT JOIN LATERAL (SELECT state, finished_at, error_detail FROM netra.penalty_write
                              WHERE proposal_id=p.id ORDER BY id DESC LIMIT 1) w ON TRUE
           WHERE ri.submission_id=%s AND ri.evidence_id IS NOT DISTINCT FROM %s
           ORDER BY p.id""", (submission_id, hdr["evidence_id"]))
    hdr["cells"] = [{"key": r["key"], "label": _CELL_LABELS.get(r["key"], r["key"]), "netra": r["netra"], "reviewer": r["reviewer"]} for r in cells]
    audits = fetchall("""SELECT DISTINCT ON (m.model) m.model,m.rubric_version,m.request_fingerprint,m.status,m.api_called,m.answers
        FROM netra.model_audit m JOIN netra.audit_evidence e ON e.submission_id=m.submission_id
        WHERE m.submission_id=%s AND e.id=%s
        AND m.rubric_version=e.rubric_version AND m.request_fingerprint=e.request_fingerprint
        ORDER BY m.model,m.id DESC""", (submission_id, hdr["evidence_id"]))
    if hdr.get("rubric_version"):
        from netra.appearance import FIXED_MESSAGES
        from web.audit_reporting import slot_labels, slot_names
        picks = slot_names({a["model"]: a for a in audits})
        hdr["model_labels"] = slot_labels(picks.values())
        answers = {slot: next((a["answers"] for a in audits if a["model"] == name), {}) for slot, name in picks.items()}
        human = fetchall("""SELECT rc.cell,rc.verdict FROM netra.review_cell rc
            JOIN netra.review rv ON rv.id=rc.review_id JOIN netra.review_item ri ON ri.id=rv.review_item_id
            WHERE ri.submission_id=%s AND rv.rubric_version=%s AND rv.request_fingerprint=%s AND ri.evidence_id=%s""",
            (submission_id, hdr["rubric_version"], hdr["request_fingerprint"], hdr["evidence_id"]))
        truth = {r["cell"]: r["verdict"] for r in human}
        names = dict.fromkeys(code for audit in answers.values() for code in audit)
        names.update(dict.fromkeys(truth))
        hdr["cells"] = [{"key": code, "label": code.replace("_", " "),
            "decisions": answers["decisions"].get(code, {}).get("verdict"),
            "chat": answers["chat"].get(code, {}).get("verdict"),
            "reviewer": truth.get(code), "reason": FIXED_MESSAGES.get(code)} for code in names]
    hdr["proposals"] = proposals
    return hdr


def explorer_photo_bytes(submission_id: int, which: str, evidence_id: int | None = None) -> bytes | None:
    """Submission-keyed PII photo bytes; column comes only from the fixed allowlist."""
    col = _PHOTO_COL.get(which)
    if col is None or not _has_db():
        return None
    from web.db import fetchone
    if evidence_id is not None:
        row = fetchone(f"SELECT {col} AS img FROM netra.audit_evidence WHERE id=%s AND submission_id=%s",
                       (evidence_id, submission_id))
    else:
        row = fetchone(f"""SELECT CASE WHEN e.id IS NULL THEN s.{col} ELSE e.{col} END AS img
            FROM netra.submission s LEFT JOIN netra.audit_evidence e ON e.id=s.current_evidence_id
            WHERE s.id=%s""", (submission_id,))
    return bytes(row["img"]) if row and row.get("img") is not None else None


# ── Adjudicate ───────────────────────────────────────────────────────────────
_CELL_LABELS = {
    "nail_trimmed": "Nails short & clean", "hair_groomed": "Hair groomed",
    "clean_shave": "Face clean-shaven", "neat_uf": "Uniform neat",
    "uf_ironed": "Uniform ironed", "jewellery": "Wrists bare", "shoes_type": "Black formal shoes",
    "shoe_polished": "Shoes polished",
}


# bucket (review_item.bucket) → case.html .bucket CSS class + reviewer-facing copy.
_BUCKET_UI = {
    "sidelane_penalty":  {"cls": "penalty", "label": "Penalty Review",
                          "why": "Netra flagged FAIL — verify before this costs the FieldSpecialist ₹500."},
    "control_pass":      {"cls": "control", "label": "Control — Pass Check",
                          "why": "Netra passed this — a spot-check that clean cases really are clean."},
    "indeterminate":     {"cls": "indet", "label": "Indeterminate",
                          "why": "Netra was unsure — your call sets the record."},
    "historical_drift":  {"cls": "hist", "label": "Historical Drift",
                          "why": "An old human-scored case — re-score to measure label drift."},
}
_BUCKET_DEFAULT = {"cls": "penalty", "label": "Review", "why": "Score each item independently."}


def bucket_ui(bucket: str | None) -> dict:
    return _BUCKET_UI.get(bucket or "", _BUCKET_DEFAULT)


def review_case(item_id: int) -> dict | None:
    """One pending review_item joined to its submission — identity + photo presence.
    Returns None if the id doesn't exist. `reviewed` True if already locked (one review
    per item). Sample when no DB (mirrors the worklist sample ids 1-5)."""
    if not _has_db():
        sample = {1: ("4948", "2026-06-26", "Bengaluru", "sidelane_penalty"),
                  2: ("2399", "2026-06-26", "Bengaluru", "sidelane_penalty"),
                  3: ("3001", "2026-06-26", "Mumbai", "indeterminate"),
                  4: ("5055", "2026-06-26", "Delhi", "control_pass"),
                  5: ("1846", "2026-05-02", "Hyderabad", "historical_drift")}.get(item_id)
        if not sample:
            return None
        emp, date, city, bucket = sample
        return {"id": item_id, "emp_id": emp, "sub_date": date, "city": city,
                "bucket": bucket, "has_full": True, "has_nails": True, "reviewed": False}
    from web.db import fetchone, fetchall
    row = fetchone(
        """SELECT ri.id, ri.status, ri.evidence_id, e.upload_facts, s.id AS submission_id, s.emp_id, s.sub_date::text AS sub_date, s.city, ri.bucket,
                  COALESCE(a.cohort,'Unknown') AS cohort,
                  s.scheduler_specialist_id,
                  (CASE WHEN ri.evidence_id IS NULL THEN s.full_image ELSE e.full_image END IS NOT NULL) AS has_full,
                  (CASE WHEN ri.evidence_id IS NULL THEN s.nails_image ELSE e.nails_image END IS NOT NULL) AS has_nails
           FROM netra.review_item ri JOIN netra.submission s ON s.id=ri.submission_id
           LEFT JOIN netra.audit_evidence e ON e.id=ri.evidence_id
           LEFT JOIN netra.audit_attendance a ON a.emp_id=s.emp_id AND a.audit_date=s.sub_date
           WHERE ri.id=%s AND ri.status <> 'archived'""", (item_id,))
    if not row:
        return None
    row["reviewed"] = (row.pop("status", None) == "reviewed")
    from web.audit_reporting import get_case_rubric
    row["rubric"] = get_case_rubric(row["submission_id"], item_id=item_id)
    if row.get("evidence_id"):
        row["upload"] = row.pop("upload_facts")
    elif row["rubric"]:
        row["upload"] = fetchone("""SELECT a.presence_status,a.full_uploaded,a.nails_uploaded,a.observed_at,
            COALESCE(f.succeeded AND a.observed_at >= f.created_at, false) AS source_known
            FROM netra.submission s LEFT JOIN netra.audit_attendance a
            ON a.emp_id=s.emp_id AND a.audit_date=s.sub_date
            LEFT JOIN LATERAL (SELECT succeeded,created_at FROM netra.audit_source_fetch
                WHERE audit_date=s.sub_date AND city=s.city ORDER BY id DESC LIMIT 1) f ON true
            WHERE s.id=%s""", (row["submission_id"],)) or {}
    from web.sampling import independent_review_sample
    from netra.appearance import SLOT_MODELS
    slots = {name: slot for slot, names in SLOT_MODELS.items() for name in names}
    if (row["rubric"] and row["bucket"] == "control_pass"
            and independent_review_sample(row["emp_id"], row["sub_date"])):
        from netra.appearance import QUESTIONS
        # Blind payload gets readiness only. Answers remain inside PostgreSQL.
        readiness = fetchone(f"""SELECT count(DISTINCT slot) FILTER (WHERE ok)={len(SLOT_MODELS)} AS ready
            FROM (SELECT DISTINCT ON (model)
                status IN ('ok','missing_photos') AND api_called AND answers ?& %s::text[] AS ok,
                %s::jsonb->>model AS slot
                FROM netra.model_audit WHERE submission_id=%s AND model=ANY(%s) AND rubric_version=%s
                AND request_fingerprint=%s ORDER BY model,id DESC) latest""",
            ([q["name"] for q in QUESTIONS], json.dumps(slots), row["submission_id"], list(slots),
             row["rubric"]["rubric_version"], row["rubric"]["request_fingerprint"]))
        row["independent_models_ready"] = bool(readiness and readiness["ready"])
    elif row["rubric"] and row["bucket"] not in {"control_pass", "historical_drift"}:
        row["model_results"] = fetchall("""SELECT DISTINCT ON (model)
            id,model,rubric_version,request_fingerprint,status,api_called,answers
            FROM netra.model_audit WHERE submission_id=%s AND rubric_version=%s
            AND request_fingerprint=%s AND status IN ('ok','missing_photos') AND api_called
            AND model=ANY(%s) ORDER BY model,id DESC""",
            (row["submission_id"], row["rubric"]["rubric_version"], row["rubric"]["request_fingerprint"], list(slots)))
    return row


def latest_report_date() -> str | None:
    if not _has_db():
        return None
    from web.db import fetchone
    row = fetchone("""SELECT max(day) AS day FROM (
        SELECT max(audit_date) AS day FROM netra.audit_attendance
        UNION ALL SELECT max(sub_date) AS day FROM netra.submission) dates""")
    return str(row["day"]) if row and row.get("day") else None


def review_filter_options() -> dict:
    from web.audit_reporting import SHIFTS
    if not _has_db():
        return {"latest_date": None, "cities": [], "shifts": list(SHIFTS)}
    from web.db import fetchall, fetchone
    rows = fetchall(f"""SELECT s.sub_date,COALESCE(a.city,s.city,'Unknown') AS city
        FROM netra.review_item ri JOIN netra.submission s ON s.id=ri.submission_id
        LEFT JOIN netra.audit_attendance a ON a.emp_id=s.emp_id AND a.audit_date=s.sub_date
        WHERE {_CURRENT_PENDING}
        AND (ri.rubric_version IS NOT NULL OR s.full_image IS NOT NULL OR s.nails_image IS NOT NULL)""")
    latest = max((str(row["sub_date"]) for row in rows), default=None)
    if latest is None:
        latest = (fetchone("SELECT max(sub_date) AS day FROM netra.submission") or {}).get("day")
    return {"latest_date": str(latest) if latest else None,
            "cities": sorted({row["city"] for row in rows}), "shifts": list(SHIFTS)}


def _pending_filters(start=None, end=None, city="", cohort="", shifts=None):
    from web.audit_reporting import shift_filter
    shifts = shift_filter(shifts)
    return """AND (%s::date IS NULL OR s.sub_date>=%s::date)
        AND (%s::date IS NULL OR s.sub_date<=%s::date)
        AND (%s='' OR COALESCE(a.city,s.city,'Unknown')=%s)
        AND (%s='' OR COALESCE(a.cohort,'Unknown')=%s)
        AND (%s::text[]='{}' OR COALESCE(a.shifts,ARRAY['Unknown']::text[]) && %s::text[])
        AND (ri.rubric_version IS NOT NULL OR s.full_image IS NOT NULL OR s.nails_image IS NOT NULL)""", (
            start, start, end, end, city, city, cohort, cohort, shifts, shifts)


def pending_count(*, start=None, end=None, city="", cohort="", shifts=None) -> int:
    """Lightweight count of pending review items (for the case-page progress footer) —
    cheaper than building the whole dashboard just to read one number."""
    if not _has_db():
        return 0
    from web.db import fetchone
    predicate, params = _pending_filters(start, end, city, cohort, shifts)
    row = fetchone(f"""SELECT count(DISTINCT ri.submission_id) AS n FROM netra.review_item ri
        JOIN netra.submission s ON s.id=ri.submission_id
        LEFT JOIN netra.audit_attendance a ON a.emp_id=s.emp_id AND a.audit_date=s.sub_date
        WHERE {_CURRENT_PENDING} {predicate}""", params)
    return (row or {}).get("n", 0) or 0


def pending_cases(limit: int = 200, *, start=None, end=None, city="", cohort="", shifts=None) -> list[dict]:
    """Neutral queue identities only; no model result or selection reason is returned."""
    if not _has_db():
        return []
    from web.db import fetchall
    predicate, params = _pending_filters(start, end, city, cohort, shifts)
    return fetchall(f"""SELECT ri.id,s.emp_id,s.sub_date,COALESCE(a.city,s.city,'Unknown') AS city,
        COALESCE(a.cohort,'Unknown') AS cohort,COALESCE(a.shifts,ARRAY['Unknown']::text[]) AS shifts
        FROM netra.review_item ri JOIN netra.submission s ON s.id=ri.submission_id
        LEFT JOIN netra.audit_attendance a ON a.emp_id=s.emp_id AND a.audit_date=s.sub_date
        WHERE {_CURRENT_PENDING} {predicate}
        ORDER BY s.sub_date DESC,ri.id LIMIT %s""", params + (limit,))


# Column whitelist: `which` MUST map through this — never interpolate raw input.
_PHOTO_COL = {"full": "full_image", "nails": "nails_image"}


def review_photo_bytes(item_id: int, which: str) -> bytes | None:
    """Raw image bytes (full|nails) for a review_item's submission, or None.
    `which` is validated against _PHOTO_COL at the function boundary (defense-in-depth —
    don't trust the caller); the column name is never raw input."""
    col = _PHOTO_COL.get(which)
    if col is None or not _has_db():
        return None
    from web.db import fetchone
    # col is one of two literal trusted values from _PHOTO_COL — safe to format.
    row = fetchone(
        f"""SELECT CASE WHEN ri.evidence_id IS NULL THEN s.{col} ELSE e.{col} END AS img FROM netra.review_item ri
            JOIN netra.submission s ON s.id=ri.submission_id
            LEFT JOIN netra.audit_evidence e ON e.id=ri.evidence_id WHERE ri.id=%s""", (item_id,))
    return bytes(row["img"]) if row and row.get("img") is not None else None


def adjudication_disagreements(limit: int = 100) -> list[dict]:
    """Netra-vs-human disagreements not yet adjudicated. Sample when no DB."""
    if not _has_db():
        return [
            {"emp": "2399", "date": "2026-06-17", "cell_key": "clean_shave", "cell": "Face clean-shaven", "netra": "FAIL", "human": "PASS", "reviewer": "FAIL", "item_id": None},
            {"emp": "5055", "date": "2026-06-18", "cell_key": "nail_trimmed", "cell": "Nails short & clean", "netra": "FAIL", "human": "PASS", "reviewer": None, "item_id": None},
            {"emp": "3001", "date": "2026-06-21", "cell_key": "jewellery", "cell": "Wrists bare", "netra": "FAIL", "human": "PASS", "reviewer": "PASS", "item_id": None},
            {"emp": "4948", "date": "2026-06-17", "cell_key": "neat_uf", "cell": "Uniform neat", "netra": "PASS", "human": "FAIL", "reviewer": None, "item_id": None},
        ][:limit]
    from web.db import fetchall
    # The "human" verdict in the live (API-source) cohort is the REVIEWER's blind score
    # (netra.review_cell) — NOT netra.human_score, which only ever held the OLD sheet cohort
    # and is empty here (verified 2026-07-05: human_score=0 rows, review_cell=544). Comparing
    # Netra (cell_result) vs the reviewer surfaces the real disagreement queue to adjudicate.
    # Deduped against already-adjudicated cells.
    rows = fetchall(
        """SELECT s.emp_id AS emp, s.sub_date::text AS date, cr.cell AS cell_key,
                  cr.verdict AS netra, rc.verdict AS human, rc.verdict AS reviewer,
                  ri.id AS item_id
           FROM netra.cell_result cr
           JOIN netra.submission s ON s.id=cr.submission_id
           JOIN netra.review_item ri ON ri.submission_id=s.id AND ri.rubric_version IS NULL
           JOIN netra.review rv ON rv.review_item_id=ri.id
           JOIN netra.review_cell rc ON rc.review_id=rv.id AND rc.cell=cr.cell
           LEFT JOIN netra.adjudication a
                  ON a.emp_id=s.emp_id AND a.sub_date=s.sub_date AND a.cell=cr.cell
           WHERE upper(cr.verdict) <> upper(rc.verdict) AND a.id IS NULL
           ORDER BY s.sub_date DESC LIMIT %s""", (limit,))
    for r in rows:
        r["cell"] = _CELL_LABELS.get(r["cell_key"], r["cell_key"])
    # photo URLs are built in the route (needs ROOT_PATH); query just carries item_id.
    return rows


# ── Manager Intelligence (read-only) ─────────────────────────────────────────
_INTELLIGENCE_VIEWS = {"manager", "rnr", "ledger", "reports"}
# floor: web image intentionally excludes the scorer package; mirror the Scheduler source roster
# here and update this tuple with netra.config.CITY_ID_TO_NAME when a city is added.
_EXPECTED_CITY_ROWS = ((1, "BLR"), (2, "DEL"), (3, "NOA"), (5, "HYD"), (7, "MUM"), (10, "PNQ"))


def intelligence(view: str = "manager", month: str | None = None) -> dict:
    """Read persisted Intelligence facts only. No mock fallback and no writer side effects."""
    from web.intelligence import credit_health, empty_view, manager_summary, proposal_view, rnr_summary, run_reconciliation
    if view not in _INTELLIGENCE_VIEWS:
        raise ValueError("unknown intelligence view")
    if not _has_db():
        empty = empty_view("No database configured for Manager Intelligence")
        return {"view": view, "manager": empty, "rnr": empty, "ledger": [], "reports": {"runs": [], "credit": empty}}

    from web.db import fetchall, fetchone
    reviewer_rows = fetchall(
        """SELECT s.id AS submission_id, s.emp_id, s.name, s.city, s.hub, s.sub_date::text AS sub_date,
                  cr.cell, cr.verdict AS netra, rc.verdict AS reviewer
           FROM netra.review rv
           JOIN netra.review_item ri ON ri.id=rv.review_item_id
           JOIN netra.submission s ON s.id=ri.submission_id
           JOIN netra.cell_result cr ON cr.submission_id=s.id
           JOIN netra.review_cell rc ON rc.review_id=rv.id AND rc.cell=cr.cell
           WHERE rv.reviewed_at >= now() - interval '30 days'
           ORDER BY s.sub_date DESC, s.emp_id, cr.cell""")
    manager = manager_summary(reviewer_rows)

    study_params: tuple = ()
    study_where = ""
    if month:
        study_where = "WHERE study_month = %s::date"
        study_params = (f"{month}-01",)
    study = fetchone(
        f"""SELECT id, study_month::text AS study_month, state, invalid_reason, revealed_at
            FROM netra.rnr_study {study_where} ORDER BY study_month DESC LIMIT 1""", study_params)
    rnr: dict = empty_view("No persisted monthly R&R study")
    if study:
        rnr = {"empty": False, "study": study, "summary": None,
               "reveal_blocked": study["state"] == "LOCKED"}
        if study["state"] == "LOCKED" and study["revealed_at"] is not None:
            reveal = fetchone(
                """SELECT (SELECT count(*) FROM netra.rnr_case WHERE study_id=%s)=100
                           AND (SELECT count(*) FROM netra.rnr_case WHERE study_id=%s AND cohort='FULL_PASS')=33
                           AND (SELECT count(*) FROM netra.rnr_case WHERE study_id=%s AND cohort='AGREEMENT')=33
                           AND (SELECT count(*) FROM netra.rnr_case WHERE study_id=%s AND cohort='DISAGREEMENT')=34
                           AND NOT EXISTS (
                     SELECT 1 FROM netra.rnr_case c
                     WHERE c.study_id=%s AND (
                       c.reviewer_locked_at IS NULL OR c.adjudicator_locked_at IS NULL
                       OR c.reviewer_email IS NULL OR c.adjudicator_email IS NULL
                       OR lower(c.reviewer_email)=lower(c.adjudicator_email)
                       OR (SELECT count(*) FROM netra.cell_result n
                           WHERE n.submission_id=c.submission_id AND n.verdict IN ('PASS','FAIL')) <> 8
                       OR (SELECT count(*) FROM netra.rnr_mark m
                           JOIN netra.cell_result n ON n.submission_id=c.submission_id AND n.cell=m.cell
                           WHERE m.rnr_case_id=c.id AND m.verdict IN ('PASS','FAIL')) <> 16
                       OR EXISTS (SELECT 1 FROM netra.rnr_mark m WHERE m.rnr_case_id=c.id
                                  AND ((m.role='reviewer' AND lower(m.marked_by) <> lower(c.reviewer_email))
                                    OR (m.role='adjudicator' AND lower(m.marked_by) <> lower(c.adjudicator_email))))
                       OR NOT netra.rnr_case_is_eligible(c.id)
                     )
                   ) AS complete""", (study["id"], study["id"], study["id"], study["id"], study["id"]))
            if reveal and reveal["complete"]:
                revealed = fetchall(
                    """SELECT n.verdict AS netra, rm_r.verdict AS reviewer, rm_a.verdict AS adjudicator
                       FROM netra.rnr_case c
                       JOIN netra.cell_result n ON n.submission_id=c.submission_id
                       JOIN netra.rnr_mark rm_r ON rm_r.rnr_case_id=c.id
                         AND rm_r.role='reviewer' AND rm_r.cell=n.cell
                       JOIN netra.rnr_mark rm_a ON rm_a.rnr_case_id=c.id
                         AND rm_a.role='adjudicator' AND rm_a.cell=n.cell
                       WHERE c.study_id=%s""", (study["id"],))
                rnr["summary"] = rnr_summary(revealed)
                rnr["reveal_blocked"] = False
            else:
                rnr["reveal_blocked"] = True

    proposals = fetchall(
        """SELECT p.id, p.cell, p.scheduler_specialist_id, p.submission_date::text AS submission_date,
                  p.reason_code, p.scheduler_type_id, p.confirmed_at, p.mapping_version, p.state,
                  w.state AS write_state, w.finished_at AS written_at, w.error_detail
           FROM netra.penalty_proposal p
           LEFT JOIN LATERAL (
             SELECT state, finished_at, error_detail FROM netra.penalty_write
             WHERE proposal_id=p.id ORDER BY id DESC LIMIT 1
           ) w ON TRUE
           ORDER BY p.submission_date DESC, p.id DESC LIMIT 200""")
    ledger = [proposal_view(row) for row in proposals]

    cities_sql = ",".join(f"({city_id},'{city}')" for city_id, city in _EXPECTED_CITY_ROWS)
    runs = fetchall(
        f"""WITH latest AS (
                 SELECT id, scheduled_for FROM netra.ingestion_run
                 WHERE scope='ALL_CITIES' ORDER BY scheduled_for DESC, id DESC LIMIT 1
               ), cities(city_id, city) AS (VALUES {cities_sql})
           SELECT latest.scheduled_for, cities.city, cities.city_id, COALESCE(r.source, 'api') AS source,
                  CASE WHEN r.id IS NULL THEN 'MISSING' ELSE r.state END AS state,
                  r.started_at, r.finished_at, COALESCE(r.source_returned,0) AS source_returned,
                  COALESCE(r.new_cases,0) AS new_cases, COALESCE(r.already_known,0) AS already_known,
                  COALESCE(r.source_rejected,0) AS source_rejected, COALESCE(r.scored_pass,0) AS scored_pass,
                  COALESCE(r.scored_fail,0) AS scored_fail,
                  COALESCE(r.true_indeterminate,0) AS true_indeterminate,
                  COALESCE(r.deferred,0) AS deferred, COALESCE(r.processing_failed,0) AS processing_failed,
                  COALESCE(r.retries,0) AS retries, COALESCE(r.cost_usd,0) AS cost_usd, r.error_code
           FROM latest CROSS JOIN cities
           LEFT JOIN netra.ingestion_run_city r
             ON r.run_id=latest.id AND r.city_id=cities.city_id
           ORDER BY cities.city_id""")
    for run in runs:
        run["reconciliation"] = run_reconciliation(run)
    credit = fetchone(
        """SELECT captured_at, source_state, source_detail, remaining_usd, month_cost_usd,
                  daily_burn_usd, model FROM netra.credit_snapshot
           ORDER BY captured_at DESC LIMIT 1""") or empty_view("No persisted credit snapshot")
    if not credit.get("empty"):
        credit["health"] = credit_health(credit)
    return {"view": view, "manager": manager, "rnr": rnr, "ledger": ledger,
            "reports": {"runs": runs, "credit": credit}}
