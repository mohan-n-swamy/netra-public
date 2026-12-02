"""SQLite system-of-record for Netra.

Three tables:
  compliance_results — one row per (employee, date): the 9-cell grid + reasons,
                       derived score/%, remark, inferred gender, self-audit flags.
  image_hashes       — per (employee, date) pHashes, for recycle detection.
  review_queue       — submissions needing a human eye (CANNOT_ASSESS, low conf,
                       2-pass disagreement, recycled/stale).

SQLite is the source of truth; the output Google Sheet is a human-facing export
derived from this. All writes are idempotent upserts keyed (employee_id, date).
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterator

from netra.config import ALL_CELLS, CONFIG, VISION_CELLS

SCHEMA = """
CREATE TABLE IF NOT EXISTS compliance_results (
    employee_id      TEXT NOT NULL,
    submission_date  TEXT NOT NULL,           -- YYYY-MM-DD (audit date)
    name             TEXT,
    hub              TEXT,
    city             TEXT,
    processed_at     TEXT DEFAULT (datetime('now')),
    gender           TEXT,                    -- 'male' | 'female' | 'unknown'
    gender_conf      REAL,
    cells_json       TEXT NOT NULL,           -- {cell: "PASS|FAIL|CANNOT_ASSESS"}
    reasons_json     TEXT NOT NULL,           -- {cell: "one-line reason"}
    scored           INTEGER NOT NULL,
    required         INTEGER NOT NULL,
    percentage       REAL NOT NULL,
    remark           TEXT,
    flags_json       TEXT,                    -- ["RECYCLED_PHOTO", "STALE_PHOTO", ...]
    overall_status   TEXT NOT NULL,           -- PASS | FAIL | CANNOT_ASSESS
    vision_calls     INTEGER DEFAULT 0,       -- cost accounting
    cached_tokens    INTEGER DEFAULT 0,
    PRIMARY KEY (employee_id, submission_date)
);

CREATE TABLE IF NOT EXISTS image_hashes (
    employee_id      TEXT NOT NULL,
    submission_date  TEXT NOT NULL,
    full_hash        TEXT,                    -- pHash hex of full-body image
    nails_hash       TEXT,                    -- pHash hex of nails image
    PRIMARY KEY (employee_id, submission_date)
);
CREATE INDEX IF NOT EXISTS idx_hash_emp ON image_hashes(employee_id);

CREATE TABLE IF NOT EXISTS review_queue (
    employee_id      TEXT NOT NULL,
    submission_date  TEXT NOT NULL,
    reason           TEXT NOT NULL,           -- why it needs a human
    detail           TEXT,
    created_at       TEXT DEFAULT (datetime('now')),
    resolved         INTEGER DEFAULT 0,
    PRIMARY KEY (employee_id, submission_date, reason)
);
"""


@dataclass
class Result:
    """One audited submission. Mirrors a compliance_results row."""
    employee_id: str
    submission_date: str
    name: str = ""
    hub: str = ""
    city: str = ""
    gender: str = "unknown"
    gender_conf: float = 0.0
    cells: dict[str, str] = field(default_factory=dict)     # cell -> verdict str
    reasons: dict[str, str] = field(default_factory=dict)
    remark: str = ""
    flags: list[str] = field(default_factory=list)
    vision_calls: int = 0
    cached_tokens: int = 0
    prompt_tokens: int = 0      # total input tokens (incl. cached) — for exact cost
    completion_tokens: int = 0  # output tokens — for exact cost
    # Runtime-only (NOT persisted to sqlite): the photo BYTES, read in the worker thread
    # (while the /tmp files still exist — cleanup runs in the worker's finally, BEFORE the
    # main thread sees the result) so the main-thread PG dual-write can cache them. None
    # when images weren't downloaded (dry-run / unreachable). upsert_result ignores these.
    full_bytes: bytes | None = None
    nails_bytes: bytes | None = None

    # --- derived ---------------------------------------------------------- #
    @property
    def scored(self) -> int:
        from netra.config import CELL_WEIGHTS
        return sum(CELL_WEIGHTS[c] for c, v in self.cells.items() if v == "PASS")

    @property
    def required(self) -> int:
        from netra.config import REQUIRED_SCORE
        return REQUIRED_SCORE

    @property
    def percentage(self) -> float:
        return round(100.0 * self.scored / self.required, 2) if self.required else 0.0

    @property
    def overall_status(self) -> str:
        vals = list(self.cells.values())
        if any(v == "FAIL" for v in vals):
            return "FAIL"
        if any(v == "CANNOT_ASSESS" for v in vals):
            return "CANNOT_ASSESS"
        return "PASS"


def connect(path: str | None = None) -> sqlite3.Connection:
    db_path = path or CONFIG.database_path
    # timeout: under the ThreadPool batch, N threads each open their OWN
    # connection (sqlite connections are not threadsafe to share). WAL allows
    # concurrent readers, but writers still serialize — busy_timeout makes a
    # blocked writer WAIT up to 30s instead of raising SQLITE_BUSY mid-batch.
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(path: str | None = None) -> None:
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.commit()


@contextmanager
def session(path: str | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Writes — all idempotent upserts on (employee_id, submission_date)
# --------------------------------------------------------------------------- #
def upsert_result(conn: sqlite3.Connection, r: Result) -> None:
    conn.execute(
        """
        INSERT INTO compliance_results
          (employee_id, submission_date, name, hub, city, gender, gender_conf,
           cells_json, reasons_json, scored, required, percentage, remark,
           flags_json, overall_status, vision_calls, cached_tokens)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(employee_id, submission_date) DO UPDATE SET
          name=excluded.name, hub=excluded.hub, city=excluded.city,
          gender=excluded.gender, gender_conf=excluded.gender_conf,
          cells_json=excluded.cells_json, reasons_json=excluded.reasons_json,
          scored=excluded.scored, required=excluded.required,
          percentage=excluded.percentage, remark=excluded.remark,
          flags_json=excluded.flags_json, overall_status=excluded.overall_status,
          vision_calls=excluded.vision_calls, cached_tokens=excluded.cached_tokens,
          processed_at=datetime('now')
        """,
        (
            r.employee_id, r.submission_date, r.name, r.hub, r.city, r.gender,
            r.gender_conf, json.dumps(r.cells), json.dumps(r.reasons),
            r.scored, r.required, r.percentage, r.remark, json.dumps(r.flags),
            r.overall_status, r.vision_calls, r.cached_tokens,
        ),
    )


def upsert_hashes(
    conn: sqlite3.Connection, employee_id: str, date: str,
    full_hash: str | None, nails_hash: str | None,
) -> None:
    conn.execute(
        """
        INSERT INTO image_hashes (employee_id, submission_date, full_hash, nails_hash)
        VALUES (?,?,?,?)
        ON CONFLICT(employee_id, submission_date) DO UPDATE SET
          full_hash=excluded.full_hash, nails_hash=excluded.nails_hash
        """,
        (employee_id, date, full_hash, nails_hash),
    )


def add_to_review(
    conn: sqlite3.Connection, employee_id: str, date: str, reason: str, detail: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO review_queue (employee_id, submission_date, reason, detail)
        VALUES (?,?,?,?)
        ON CONFLICT(employee_id, submission_date, reason) DO UPDATE SET
          detail=excluded.detail, resolved=0
        """,
        (employee_id, date, reason, detail),
    )


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #
def prior_hashes(conn: sqlite3.Connection, employee_id: str, before_date: str) -> list[sqlite3.Row]:
    """All of an employee's stored hashes from dates strictly before `before_date`."""
    cur = conn.execute(
        """
        SELECT submission_date, full_hash, nails_hash FROM image_hashes
        WHERE employee_id = ? AND submission_date < ?
        ORDER BY submission_date DESC
        """,
        (employee_id, before_date),
    )
    return cur.fetchall()


def scored_employee_ids(conn: sqlite3.Connection, date: str) -> set[str]:
    """Employee ids already handled for `date` (idempotency key).

    Done = PASS/FAIL, or CANNOT_ASSESS that vision actually looked at
    (vision_calls > 0) — re-paying for the same photos gives the same answer, and
    reviewers get every CANNOT_ASSESS anyway. Only CANNOT_ASSESS with no vision
    call (deferred on budget, or stopped at the free pre-flight) re-runs. This is
    what makes frequent incremental runs (every 15 min, 2026-10-09) cost only the
    new submissions.
    """
    rows = conn.execute(
        "SELECT employee_id FROM compliance_results "
        "WHERE submission_date = ? AND (overall_status IN ('PASS','FAIL') "
        "OR (overall_status = 'CANNOT_ASSESS' AND vision_calls > 0))",
        (date,),
    ).fetchall()
    return {str(r[0]) for r in rows}


def results_for_date(conn: sqlite3.Connection, date: str, city: str | None = None) -> list[sqlite3.Row]:
    q = "SELECT * FROM compliance_results WHERE submission_date = ?"
    args: list[str] = [date]
    if city:
        q += " AND city = ?"
        args.append(city)
    q += " ORDER BY employee_id"
    return conn.execute(q, args).fetchall()


def open_review_items(conn: sqlite3.Connection, date: str | None = None) -> list[sqlite3.Row]:
    q = "SELECT * FROM review_queue WHERE resolved = 0"
    args: list[str] = []
    if date:
        q += " AND submission_date = ?"
        args.append(date)
    q += " ORDER BY submission_date DESC, employee_id"
    return conn.execute(q, args).fetchall()


if __name__ == "__main__":  # `python -m netra.database` initializes the DB
    init_db()
    print(f"Initialized DB at {Path(CONFIG.database_path).resolve()}")
