"""Scheduler penalty client — the home-cohort human ground truth + write-back.

The scheduler stores each human auditor's grooming verdict as a PENALTY: an
auditor looks at the FieldSpecialist's selfie and clicks "Add Penalty" for each violation.
So, per FieldSpecialist per date:
  - a grooming penalty of type T  →  the human said FAIL on the cell T maps to
  - no penalty for a cell          →  the human said PASS on that cell
  - an "Unable To Audit" penalty   →  the human said CANNOT_ASSESS

This is the ground truth Netra's >=98% gate is measured against, for the SAME
FieldSpecialist + SAME images Netra scores (person-keyed home cohort).

READ:  GET /api/v1/specialist/{id}/penalty/list/?specialist_id={id}&start_date&end_date
       (the id is the scheduler `id` — same as attendance `id`, NOT emp_id)
WRITE: POST /api/v1/specialist/penalty/   (see .rebase-quarantine/2026-07-29/docs/penalty-writeback-spec.md — spec-only, not implemented)

Verified live 2026-06-24: 442 penalties across 50/57 BLR home FieldSpecialist, Apr–Jun.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import requests

from netra.config import CONFIG
from netra.token_store import TokenExpired

logger = logging.getLogger("netra.penalty_client")

_HTTP_TIMEOUT = 30

# Scheduler penalty-type name (substring, lowercased) -> Netra cell key.
# Matched by substring so minor label drift ("No shave" vs "no-shave") survives.
# Order matters: more specific first. A penalty on a cell = human FAIL on it.
PENALTY_TO_CELL: list[tuple[str, str]] = [
    ("nail", "nail_trimmed"),            # "Long nails / Nail Polish"
    ("beard", "clean_shave"),            # "Untrimmed beard/ No shave"
    ("shave", "clean_shave"),
    ("mustache", "clean_shave"),
    ("hair", "hair_groomed"),            # "Unkempt hair"
    ("ironed", "uf_ironed"),             # "Uniform Not Ironed"
    ("belt", "neat_uf"),                 # "Belt"
    ("jewellery", "jewellery"),          # "Unwanted jewellery"
    ("jewelry", "jewellery"),
    ("henna", "nail_trimmed"),           # henna on hands → nails/hands cell
    ("socks", "shoes_type"),             # "Socks" (footwear)
    ("shoe", "shoe_polished"),
    ("uniform", "neat_uf"),              # generic uniform issue
]

# WRITE side: Netra cell -> scheduler penalty_type_id. Ids read live from
# GET /api/v1/penalty/list/ on 2026-07-29; all are penalty_category 1 ("Grooming
# Violation"), issue_type 2 (NON_FATAL). The scheduler's grooming catalogue is
# SMALLER than Netra's 8 vision cells: there is no "unkempt hair", "not ironed",
# or "jewellery" type. Those cells fall back to Others-Remarks (68), which is what
# a human auditor picks for the same violations, with the cell named in remarks.
CELL_TO_PENALTY_TYPE_ID: dict[str, int] = {
    "clean_shave": 71,     # Mustache
    "nail_trimmed": 66,    # Dirty Nails
    "neat_uf": 67,         # Belt
    "shoes_type": 70,      # Socks
    "hair_groomed": 68,    # Others-Remarks (no dedicated type)
    "uf_ironed": 68,       # Others-Remarks (no dedicated type)
    "jewellery": 68,       # Others-Remarks (no dedicated type)
    "shoe_polished": 68,   # Others-Remarks (no dedicated type)
}

# Used when Netra could not assess the submission at all (unusable images).
CANNOT_ASSESS_PENALTY_TYPE_ID = 20  # "Unable To Audit"

# Human-readable VIOLATION phrase per cell, for the penalty remarks.
#
# The cell keys name the PASSING state ("uf_ironed" = the uniform IS ironed), but a
# penalty records a FAILURE. Writing the raw key into remarks therefore states the
# opposite of what happened — "uf_ironed" on a penalty reads as though the uniform
# was fine. These phrases name the violation itself, in the SOP's own wording
# (netra/rubric.py), so the FieldSpecialist and the auditor read the same sentence.
CELL_VIOLATION_TEXT: dict[str, str] = {
    "nail_trimmed": "nails not trimmed / not clean (or nail polish worn)",
    "hair_groomed": "hair not groomed as per SOP",
    "clean_shave": "not clean-shaven (beard/stubble/moustache present)",
    "neat_uf": "uniform not worn neatly / incomplete (missing belt, ID or correct uniform)",
    "uf_ironed": "uniform not ironed (creased/wrinkled)",
    "jewellery": "unpermitted jewellery worn",
    "shoes_type": "incorrect footwear (not black formal shoes)",
    "shoe_polished": "shoes not clean / not polished",
}


def cell_violation_text(cell: str) -> str:
    """The violation phrase for a failed cell. Falls back to a readable form of the
    key (never the bare key) so an unmapped cell still reads as a failure."""
    return CELL_VIOLATION_TEXT.get(cell) or f"{cell.replace('_', ' ')} — not as per SOP"

# Penalties that mean "could not assess", not a cell FAIL.
_CANNOT_ASSESS_MARKERS = ("unable to audit", "unable to assess")

# Penalties Netra does NOT score (behavioural / non-grooming) — ignored for the
# grooming-cell comparison so they don't pollute agreement.
_NON_GROOMING_MARKERS = ("sop breach", "hematoma", "reschedule", "consent",
                          "without a bag", "behav")


@dataclass
class PenaltyVerdict:
    """One FieldSpecialist's human verdict for one date, derived from penalties."""
    specialist_id: str          # scheduler id
    date: str               # YYYY-MM-DD
    failed_cells: set[str] = field(default_factory=set)   # cells the human FAILED
    cannot_assess: bool = False
    raw_types: list[str] = field(default_factory=list)    # penalty names (audit)


def penalty_name_to_cell(name: str) -> str | None:
    """Map a scheduler penalty-type name to a Netra cell key, or None if it's
    not a grooming-cell penalty (CANNOT_ASSESS markers and non-grooming return
    None; the caller handles those separately)."""
    n = (name or "").lower()
    if any(m in n for m in _CANNOT_ASSESS_MARKERS):
        return None
    if any(m in n for m in _NON_GROOMING_MARKERS):
        return None
    for needle, cell in PENALTY_TO_CELL:
        if needle in n:
            return cell
    # "Others-Remarks" and anything unmapped: a real grooming fail but no specific
    # cell — return a sentinel the caller can treat as a generic neat_uf fail.
    return "neat_uf"


class PenaltyClient:
    """Reads home-cohort human penalties (ground truth) + posts write-back."""

    def __init__(self, token: str, api_base: str | None = None):
        if not token:
            raise ValueError("PenaltyClient requires a JWT token.")
        self._base = (api_base or CONFIG.scheduler_api_base).rstrip("/")
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Origin": "https://scheduler.ops.example.org",
            "Referer": "https://scheduler.ops.example.org/",
        })

    def fetch_penalties(self, specialist_id: int | str, start_date: str, end_date: str) -> list[dict]:
        """Raw penalty instances for one FieldSpecialist over a date range."""
        url = f"{self._base}/api/v1/specialist/{specialist_id}/penalty/list/"
        params = {"specialist_id": specialist_id, "limit": 200, "offset": 0,
                  "start_date": start_date, "end_date": end_date}
        resp = self._session.get(url, params=params, timeout=_HTTP_TIMEOUT)
        if resp.status_code in (401, 403):
            raise TokenExpired(f"penalty read {resp.status_code} — token expired/invalid")
        resp.raise_for_status()
        return resp.json().get("data", []) or []

    def verdicts_for_range(
        self, specialist_ids: list[int | str], start_date: str, end_date: str
    ) -> dict[tuple[str, str], PenaltyVerdict]:
        """Human verdicts keyed by (specialist_id, date) for a roster + range.

        Only GROOMING penalties drive failed_cells. 'Unable To Audit' →
        cannot_assess. Behavioural/non-grooming penalties are recorded in
        raw_types but do NOT mark a cell fail.
        """
        out: dict[tuple[str, str], PenaltyVerdict] = {}
        for eid in specialist_ids:
            try:
                rows = self.fetch_penalties(eid, start_date, end_date)
            except Exception as e:
                logger.warning("penalty fetch failed for %s: %s", eid, e)
                continue
            for p in rows:
                date = p.get("penalty_date") or (p.get("created_at") or "")[:10]
                if not date:
                    continue
                pt = p.get("penalty_type") or {}
                name = pt.get("name") if isinstance(pt, dict) else str(pt)
                cat = (pt.get("penalty_category_name") or "") if isinstance(pt, dict) else ""
                key = (str(eid), date)
                v = out.setdefault(key, PenaltyVerdict(str(eid), date))
                v.raw_types.append(name or "")
                # only grooming-category penalties map to grooming cells
                if "grooming" not in cat.lower() and cat:
                    continue
                n = (name or "").lower()
                if any(m in n for m in _CANNOT_ASSESS_MARKERS):
                    v.cannot_assess = True
                    continue
                cell = penalty_name_to_cell(name)
                if cell:
                    v.failed_cells.add(cell)
        return out

    # -- write-back ---------------------------------------------------------- #
    def already_penalized(
        self, specialist_id: int | str, date: str, penalty_type_id: int
    ) -> bool:
        """True if a penalty of this type already exists for (specialist, date).

        The scheduler keys a penalty on (specialist_id, penalty_date) + type — there is
        no attendance_id in the create payload — so this triple is the idempotency
        key. Checked before every write so a retried batch cannot double-penalize
        a real person.
        """
        for p in self.fetch_penalties(specialist_id, date, date):
            if (p.get("penalty_date") or (p.get("created_at") or "")[:10]) != date:
                continue
            pt = p.get("penalty_type") or {}
            pid = pt.get("id") if isinstance(pt, dict) else None
            if pid == penalty_type_id:
                return True
        return False

    def penalize_confirmed_cells(
        self,
        specialist_id: int | str,
        date: str,
        failed_cells: set[str] | list[str],
        shift_label: str = "",
        proofs: list[tuple[str, bytes, str]] | None = None,
        dry_run: bool | None = None,
    ) -> list[dict]:
        """Write one penalty per reviewer-CONFIRMED failed cell.

        Several Netra cells share a scheduler type (the catalogue has no dedicated
        'unkempt hair'/'not ironed'/'jewellery' type, so all three map to
        Others-Remarks). Cells are therefore grouped BY TYPE and written once per
        type, with every contributing cell named in the remarks — writing one
        penalty per cell would stack duplicate Others-Remarks rows on one person.

        Call this only with cells a human reviewer confirmed, never raw Netra output.
        """
        by_type: dict[int, list[str]] = {}
        for cell in sorted(failed_cells):
            tid = CELL_TO_PENALTY_TYPE_ID.get(cell)
            if tid is None:
                logger.warning("no penalty type for cell %r — skipped", cell)
                continue
            by_type.setdefault(tid, []).append(cell)

        results = []
        for tid, cells in by_type.items():
            head = f"Shift: {shift_label} · " if shift_label else ""
            violations = "; ".join(cell_violation_text(c) for c in cells)
            remarks = (f"{head}Date: {date}\n"
                       f"Grooming violation confirmed on review: {violations}.\n"
                       f"Audited by Netra (automated grooming audit), confirmed by a reviewer.")
            results.append(self.create_penalty(
                specialist_id, date, tid, remarks, proofs=proofs, dry_run=dry_run))
        return results

    def create_penalty(
        self,
        specialist_id: int | str,
        date: str,
        penalty_type_id: int,
        remarks: str,
        proofs: list[tuple[str, bytes, str]] | None = None,
        dry_run: bool | None = None,
    ) -> dict:
        """Create one penalty on the scheduler. Returns the API body, or a dry-run
        description when write-back is disabled.

        Contract captured live from the scheduler web app (2026-07-29): the human
        auditor's "Add Penalty" button issues
            POST {api}/api/v1/specialist/penalty/
        as **multipart/form-data** (NOT JSON) with fields
            specialist_id · penalty_type_id · penalty_date · remarks · proofs (files)

        `proofs` is a list of (filename, bytes, mime); the API accepts
        jpeg/jpg/png/pdf only. `specialist_id` is the scheduler id (attendance `id`),
        never `emp_id`.

        Dry-run (the default, unless PENALTY_WRITEBACK=1) performs the idempotency
        read but makes NO write, so the intended payload can be reviewed first.
        """
        if dry_run is None:
            dry_run = not CONFIG.penalty_writeback_enabled

        if self.already_penalized(specialist_id, date, penalty_type_id):
            logger.info("penalty already exists for %s on %s (type %s) — skipping",
                        specialist_id, date, penalty_type_id)
            return {"skipped": "already_penalized", "specialist_id": specialist_id,
                    "penalty_date": date, "penalty_type_id": penalty_type_id}

        payload = {
            "specialist_id": str(specialist_id),
            "penalty_type_id": str(penalty_type_id),
            "penalty_date": date,
            "remarks": remarks,
        }

        if dry_run:
            logger.info("DRY-RUN penalty (no write): %s proofs=%d",
                        payload, len(proofs or []))
            return {"dry_run": True, **payload, "proof_count": len(proofs or [])}

        files = [("proofs", (fn, data, mime)) for fn, data, mime in (proofs or [])]
        url = f"{self._base}/api/v1/specialist/penalty/"
        # requests must set its own multipart Content-Type (with the boundary);
        # the session's application/json default would make the API reject the body.
        headers = {"Accept": "application/json", "Content-Type": None}
        resp = self._session.post(url, data=payload, files=files or None,
                                  headers=headers, timeout=_HTTP_TIMEOUT)
        if resp.status_code in (401, 403):
            raise TokenExpired(f"penalty write {resp.status_code} — token expired/invalid")
        resp.raise_for_status()
        logger.info("penalty created: specialist=%s date=%s type=%s",
                    specialist_id, date, penalty_type_id)
        return resp.json()


if __name__ == "__main__":  # mapping smoke check (no network)
    cases = {
        "Untrimmed beard/ No shave": "clean_shave",
        "Long nails / Nail Polish": "nail_trimmed",
        "Unkempt hair": "hair_groomed",
        "Uniform Not Ironed": "uf_ironed",
        "Belt": "neat_uf",
        "Unwanted jewellery": "jewellery",
        "Socks": "shoes_type",
    }
    for name, want in cases.items():
        got = penalty_name_to_cell(name)
        assert got == want, f"FAIL {name!r}: got {got}, want {want}"
    assert penalty_name_to_cell("Unable To Audit") is None, "Unable-To-Audit must be None (cannot_assess)"
    assert penalty_name_to_cell("Hematoma") is None, "non-grooming must be None"

    # WRITE side: every vision cell must map to a real scheduler type id, and the
    # ids must be ones the live catalogue actually has (grooming category only).
    from netra.config import VISION_CELLS
    _LIVE_GROOMING_TYPE_IDS = {71, 70, 69, 68, 67, 66, 20}
    for cell in VISION_CELLS:
        tid = CELL_TO_PENALTY_TYPE_ID.get(cell)
        assert tid is not None, f"FAIL: vision cell {cell!r} has no penalty type id"
        assert tid in _LIVE_GROOMING_TYPE_IDS, f"FAIL: {cell!r} -> unknown type id {tid}"
    assert CANNOT_ASSESS_PENALTY_TYPE_ID in _LIVE_GROOMING_TYPE_IDS

    # Grouping: the three no-dedicated-type cells must collapse to ONE write.
    _groups: dict[int, list[str]] = {}
    for c in ("hair_groomed", "uf_ironed", "jewellery"):
        _groups.setdefault(CELL_TO_PENALTY_TYPE_ID[c], []).append(c)
    assert list(_groups) == [68] and len(_groups[68]) == 3, \
        "FAIL: hair/ironed/jewellery must group into a single Others-Remarks penalty"

    # Remarks must never carry a raw cell key: the keys name the PASSING state
    # ("uf_ironed"), so on a penalty they read as the opposite of the violation.
    # ('jewellery' is both a key AND ordinary English, so only snake_case keys can
    # be detected as leaked — a bare word in a real sentence is fine.)
    for cell in VISION_CELLS:
        txt = cell_violation_text(cell)
        assert "_" not in txt, f"FAIL: raw cell key {cell!r} leaked into remarks text"
        assert cell in CELL_VIOLATION_TEXT, f"FAIL: {cell!r} has no violation phrase"
        assert txt and txt[0].islower(), f"FAIL: {cell!r} phrase should read as a clause"
    assert cell_violation_text("brand_new_cell").startswith("brand new cell"), \
        "FAIL: unmapped cell must still degrade to readable text, not the raw key"

    print("OK penalty_client: penalty→cell mapping + write-side type map + "
          "violation wording all pass")
