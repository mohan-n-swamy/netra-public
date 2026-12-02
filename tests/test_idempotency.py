"""Idempotency G-guard: scored_employee_ids drives skip-already-scored.

The run_batch skip is integration-level (needs vision/network), so we test the
decision primitive directly: scored_employee_ids returns the PASS/FAIL employees
plus CANNOT_ASSESS that vision already looked at, and EXCLUDES CANNOT_ASSESS with no
vision call (budget-deferred / pre-flight — those must re-run). If this
regresses, either re-triggers re-pay for finished work, or deferred submissions
get permanently stranded.
"""
from __future__ import annotations

import sqlite3

import pytest

from netra.database import init_db, scored_employee_ids, session, upsert_result, Result


@pytest.fixture
def db(tmp_path):
    p = str(tmp_path / "netra.db")
    init_db(p)
    return p


def _result(emp: str, date: str, status: str, vision_calls: int = 1) -> Result:
    # overall_status is a computed property of cells: any FAIL→FAIL, else any
    # CANNOT_ASSESS→CANNOT_ASSESS, else PASS. Craft cells to hit the target.
    cells = {
        "PASS": {"uploaded": "PASS"},
        "FAIL": {"uploaded": "FAIL"},
        "CANNOT_ASSESS": {"uploaded": "CANNOT_ASSESS"},
    }[status]
    r = Result(
        employee_id=emp, submission_date=date, name=emp, hub="H", city="BLR",
        gender="M", gender_conf=1.0, cells=cells, reasons={},
        remark="", flags=[], vision_calls=vision_calls, cached_tokens=0,
    )
    assert r.overall_status == status  # guard: cells really yield the status
    return r


def test_scored_ids_includes_pass_and_fail(db):
    with session(db) as conn:
        upsert_result(conn, _result("e1", "2026-06-23", "PASS"))
        upsert_result(conn, _result("e2", "2026-06-23", "FAIL"))
        conn.commit()
        ids = scored_employee_ids(conn, "2026-06-23")
    assert ids == {"e1", "e2"}


def test_scored_ids_excludes_unlooked_cannot_assess(db):
    # vision_calls=0: deferred on budget / stopped at pre-flight → must retry.
    with session(db) as conn:
        upsert_result(conn, _result("e1", "2026-06-23", "PASS"))
        upsert_result(conn, _result("e3", "2026-06-23", "CANNOT_ASSESS", vision_calls=0))
        conn.commit()
        ids = scored_employee_ids(conn, "2026-06-23")
    assert ids == {"e1"}, "CANNOT_ASSESS with no vision call must retry"


def test_scored_ids_includes_looked_at_cannot_assess(db):
    # vision_calls>0: vision already judged these photos → re-scoring every
    # 15-min run would re-pay for the same answer.
    with session(db) as conn:
        upsert_result(conn, _result("e4", "2026-06-23", "CANNOT_ASSESS", vision_calls=2))
        conn.commit()
        ids = scored_employee_ids(conn, "2026-06-23")
    assert ids == {"e4"}, "CANNOT_ASSESS that vision looked at must count as done"


def test_scored_ids_scoped_to_date(db):
    with session(db) as conn:
        upsert_result(conn, _result("e1", "2026-06-23", "PASS"))
        upsert_result(conn, _result("e1", "2026-06-24", "PASS"))
        conn.commit()
        assert scored_employee_ids(conn, "2026-06-23") == {"e1"}
        assert scored_employee_ids(conn, "2026-06-22") == set()
