"""Immutable photos and upload facts; the current FieldSpecialist-day may advance separately."""
from __future__ import annotations

from psycopg.types.json import Jsonb
from web import db

UNKNOWN_UPLOAD = {"source_known": False, "presence_status": "unknown", "full_uploaded": None, "nails_uploaded": None}


def upload_facts(upload: dict) -> dict:
    if upload.get("source_known") is not True:
        return dict(UNKNOWN_UPLOAD)
    presence = upload.get("presence_status")
    if presence not in {"present", "absent", "unknown"}:
        raise ValueError("Invalid snapshot attendance")
    if type(upload.get("full_uploaded")) is not bool or type(upload.get("nails_uploaded")) is not bool:
        raise ValueError("Known snapshot needs both upload facts")
    return {"source_known": True, "presence_status": presence,
            "full_uploaded": upload["full_uploaded"], "nails_uploaded": upload["nails_uploaded"]}


def _insert(connection, submission_id, full, nails, facts, version, fingerprint):
    row = connection.execute("""INSERT INTO netra.audit_evidence
        (submission_id,rubric_version,request_fingerprint,full_image,nails_image,upload_facts)
        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
        (submission_id, version, fingerprint, full, nails, Jsonb(facts))).fetchone()
    if row:
        return row["id"]
    return connection.execute("""SELECT id FROM netra.audit_evidence WHERE submission_id=%s
        AND rubric_version=%s AND request_fingerprint=%s AND upload_facts=%s""",
        (submission_id, version, fingerprint, Jsonb(facts))).fetchone()["id"]


def preserve_evidence(connection, submission_id: int) -> None:
    """Bind pre-snapshot cases before any writer replaces their photos.

    Existing model identities are accepted only when the stored bytes reproduce them.
    An unrecoverable paid/locked pair blocks replacement rather than forging evidence.
    """
    from netra.appearance import RUBRIC_VERSION, request_fingerprint
    sub = connection.execute("SELECT full_image,nails_image FROM netra.submission WHERE id=%s FOR UPDATE",
                             (submission_id,)).fetchone()
    if not sub:
        return
    full = bytes(sub["full_image"]) if sub["full_image"] is not None else None
    nails = bytes(sub["nails_image"]) if sub["nails_image"] is not None else None
    reconstructable = {request_fingerprint(full, nails): (full, nails), request_fingerprint(None, None): (None, None)}
    pairs = connection.execute("""SELECT DISTINCT rubric_version,request_fingerprint FROM netra.model_audit m
        WHERE submission_id=%s AND NOT EXISTS (SELECT 1 FROM netra.audit_evidence e
          WHERE e.submission_id=m.submission_id AND e.rubric_version=m.rubric_version
          AND e.request_fingerprint=m.request_fingerprint)""", (submission_id,)).fetchall()
    for pair in pairs:
        if pair["rubric_version"] != RUBRIC_VERSION or pair["request_fingerprint"] not in reconstructable:
            raise ValueError("Historical audit photos cannot be verified; current evidence was preserved")
        old_full, old_nails = reconstructable[pair["request_fingerprint"]]
        _insert(connection, submission_id, old_full, old_nails, UNKNOWN_UPLOAD,
                pair["rubric_version"], pair["request_fingerprint"])
    items = connection.execute("""SELECT ri.id, rv.id AS review_id,rv.rubric_version,rv.request_fingerprint
        FROM netra.review_item ri LEFT JOIN netra.review rv ON rv.review_item_id=ri.id
        WHERE ri.submission_id=%s AND ri.evidence_id IS NULL FOR UPDATE OF ri""", (submission_id,)).fetchall()
    for item in items:
        pair = item if item["rubric_version"] else None
        if not pair and item["review_id"] is None:
            pair = connection.execute("""SELECT rubric_version,request_fingerprint FROM netra.model_audit
                WHERE submission_id=%s ORDER BY id DESC LIMIT 1""", (submission_id,)).fetchone()
        if pair:
            evidence = connection.execute("""SELECT id FROM netra.audit_evidence WHERE submission_id=%s
                AND rubric_version=%s AND request_fingerprint=%s ORDER BY id LIMIT 1""",
                (submission_id, pair["rubric_version"], pair["request_fingerprint"])).fetchone()
            if not evidence:
                raise ValueError("Locked review evidence is unavailable; current photos were preserved")
            evidence_id, version = evidence["id"], pair["rubric_version"]
        else:
            evidence_id = _insert(connection, submission_id, full, nails, UNKNOWN_UPLOAD, None, None)
            version = None
        connection.execute("UPDATE netra.review_item SET evidence_id=%s,rubric_version=%s WHERE id=%s",
                           (evidence_id, version, item["id"]))


def save_snapshot(submission_id: int, full: bytes | None, nails: bytes | None, upload: dict,
                  *, rubric_version: str, request_fingerprint: str) -> dict:
    from netra.appearance import RUBRIC_VERSION, request_fingerprint as fingerprint_for
    if rubric_version != RUBRIC_VERSION or request_fingerprint != fingerprint_for(full, nails):
        raise ValueError("Snapshot identity does not match its photos and rubric")
    facts = upload_facts(upload)
    with db.conn() as connection:
        preserve_evidence(connection, submission_id)
        evidence_id = _insert(connection, submission_id, full, nails, facts, rubric_version, request_fingerprint)
        connection.execute("UPDATE netra.submission SET current_evidence_id=%s WHERE id=%s", (evidence_id, submission_id))
    return {"id": evidence_id, "rubric_version": rubric_version,
            "request_fingerprint": request_fingerprint, "upload_facts": facts}
