"""Tests for database module (Result, init_db, upsert_result, etc.)."""
from __future__ import annotations

import json
import sqlite3

import pytest

from netra.config import ALL_CELLS, UPLOADED_CELL, VISION_CELLS
from netra.database import Result, init_db, session, upsert_result, upsert_hashes, prior_hashes, add_to_review, connect


class TestResultDataclass:
    """Test Result dataclass and its computed properties."""

    def test_result_creation(self):
        """Result can be instantiated with required fields."""
        result = Result(
            employee_id="EMP123",
            submission_date="2025-07-08",
            name="John Doe",
            cells={UPLOADED_CELL: "PASS"},
        )

        assert result.employee_id == "EMP123"
        assert result.submission_date == "2025-07-08"
        assert result.name == "John Doe"

    def test_result_required_property(self):
        """Result.required always equals REQUIRED_SCORE (10)."""
        result = Result(
            employee_id="EMP123",
            submission_date="2025-07-08",
            name="Test",
            cells={},
        )

        assert result.required == 10

    def test_result_scored_empty_cells(self):
        """Result with empty cells → scored = 0."""
        result = Result(
            employee_id="EMP123",
            submission_date="2025-07-08",
            name="Test",
            cells={},
        )

        assert result.scored == 0

    def test_result_percentage_calculation(self):
        """Result.percentage = (scored / required) * 100."""
        result = Result(
            employee_id="EMP123",
            submission_date="2025-07-08",
            name="Test",
            cells={UPLOADED_CELL: "PASS", "nail_trimmed": "PASS"},
        )

        # PASS on uploaded (2) + PASS on nail_trimmed (1) = 3/10 * 100 = 30.0
        assert result.percentage == 30.0


class TestInitDb:
    """Test database initialization."""

    def test_init_db_creates_schema(self, tmp_db):
        """init_db creates the compliance_results table."""
        conn = connect(tmp_db)
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='compliance_results'"
        )
        rows = cursor.fetchall()
        assert len(rows) == 1

    def test_init_db_creates_image_hashes_table(self, tmp_db):
        """init_db creates the image_hashes table."""
        conn = connect(tmp_db)
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='image_hashes'"
        )
        rows = cursor.fetchall()
        assert len(rows) == 1

    def test_init_db_creates_review_queue_table(self, tmp_db):
        """init_db creates the review_queue table."""
        conn = connect(tmp_db)
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='review_queue'"
        )
        rows = cursor.fetchall()
        assert len(rows) == 1


class TestUpsertResult:
    """Test Result upsert into database."""

    def test_upsert_result_inserts(self, tmp_db):
        """upsert_result inserts a new Result."""
        result = Result(
            employee_id="EMP123",
            submission_date="2025-07-08",
            name="John Doe",
            hub="BLR",
            city="BLR",
            cells={UPLOADED_CELL: "PASS", "nail_trimmed": "PASS"},
            reasons={"nail_trimmed": "Short clean nails"},
        )

        with session(tmp_db) as conn:
            upsert_result(conn, result)

        # Verify it was inserted
        with session(tmp_db) as conn:
            cursor = conn.execute(
                "SELECT employee_id, submission_date FROM compliance_results WHERE employee_id = ?",
                ("EMP123",),
            )
            row = cursor.fetchone()
            assert row is not None
            assert row["employee_id"] == "EMP123"

    def test_upsert_result_idempotent(self, tmp_db):
        """upsert_result twice on same (emp_id, date) → idempotent (one row)."""
        result1 = Result(
            employee_id="EMP123",
            submission_date="2025-07-08",
            name="John Doe",
            cells={UPLOADED_CELL: "PASS"},
        )
        result2 = Result(
            employee_id="EMP123",
            submission_date="2025-07-08",
            name="Jane Doe",  # Different name
            cells={UPLOADED_CELL: "FAIL"},
        )

        with session(tmp_db) as conn:
            upsert_result(conn, result1)
            upsert_result(conn, result2)

        # Should be 1 row (idempotent)
        with session(tmp_db) as conn:
            cursor = conn.execute(
                "SELECT COUNT(*) as cnt FROM compliance_results WHERE employee_id = ?",
                ("EMP123",),
            )
            count = cursor.fetchone()["cnt"]
            assert count == 1


class TestUpsertHashes:
    """Test image hash upsert."""

    def test_upsert_hashes_stores(self, tmp_db):
        """upsert_hashes stores full and nails pHashes."""
        with session(tmp_db) as conn:
            upsert_hashes(conn, "EMP123", "2025-07-08", "hash_full_abc", "hash_nails_xyz")

        with session(tmp_db) as conn:
            cursor = conn.execute(
                "SELECT full_hash, nails_hash FROM image_hashes WHERE employee_id = ?",
                ("EMP123",),
            )
            row = cursor.fetchone()
            assert row["full_hash"] == "hash_full_abc"
            assert row["nails_hash"] == "hash_nails_xyz"

    def test_upsert_hashes_idempotent(self, tmp_db):
        """upsert_hashes twice → idempotent (one row, updated)."""
        with session(tmp_db) as conn:
            upsert_hashes(conn, "EMP123", "2025-07-08", "hash1", "hash2")
            upsert_hashes(conn, "EMP123", "2025-07-08", "hash3", "hash4")

        with session(tmp_db) as conn:
            cursor = conn.execute(
                "SELECT COUNT(*) as cnt FROM image_hashes WHERE employee_id = ?",
                ("EMP123",),
            )
            count = cursor.fetchone()["cnt"]
            # Should be 1 row (idempotent)
            assert count == 1
            cursor = conn.execute(
                "SELECT full_hash FROM image_hashes WHERE employee_id = ?",
                ("EMP123",),
            )
            row = cursor.fetchone()
            # Latest hashes should be stored
            assert row["full_hash"] == "hash3"


class TestPriorHashes:
    """Test retrieving prior submission hashes."""

    def test_prior_hashes_empty(self, tmp_db):
        """prior_hashes on new employee → []."""
        with session(tmp_db) as conn:
            hashes = prior_hashes(conn, "EMP_NEW", "2025-07-08")

        assert hashes == []

    def test_prior_hashes_returns_older_dates(self, tmp_db):
        """prior_hashes returns submissions BEFORE the given date."""
        with session(tmp_db) as conn:
            # Insert submissions on two dates
            upsert_hashes(conn, "EMP123", "2025-07-06", "h1", "h2")
            upsert_hashes(conn, "EMP123", "2025-07-07", "h3", "h4")
            upsert_hashes(conn, "EMP123", "2025-07-08", "h5", "h6")

        # Query for submissions before 2025-07-08
        with session(tmp_db) as conn:
            hashes = prior_hashes(conn, "EMP123", "2025-07-08")

        # Should return 2025-07-06 and 2025-07-07, not 2025-07-08
        assert len(hashes) == 2
        dates = [h["submission_date"] for h in hashes]
        assert "2025-07-06" in dates
        assert "2025-07-07" in dates
        assert "2025-07-08" not in dates


class TestAddToReview:
    """Test review queue."""

    def test_add_to_review_inserts(self, tmp_db):
        """add_to_review inserts a row into review_queue."""
        with session(tmp_db) as conn:
            add_to_review(conn, "EMP123", "2025-07-08", "LOW_CONFIDENCE", "gender=unknown")

        with session(tmp_db) as conn:
            cursor = conn.execute(
                "SELECT employee_id, reason FROM review_queue WHERE employee_id = ?",
                ("EMP123",),
            )
            row = cursor.fetchone()
            assert row is not None
            assert row["reason"] == "LOW_CONFIDENCE"
