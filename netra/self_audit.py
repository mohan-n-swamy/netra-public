"""Self-audit module for Netra: recycled photo and stale photo detection.

Compares submitted image hashes to prior submissions and EXIF capture dates.
Flags recycled photos (perceptual hash match within threshold) and stale photos
(EXIF date != submission date).
"""
from __future__ import annotations

import sqlite3

from netra.config import CONFIG
from netra.database import prior_hashes
from netra.image_ops import exif_capture_date, hamming, phash_hex


def check_recycle(
    conn: sqlite3.Connection,
    employee_id: str,
    audit_date: str,
    full_hash: str,
    nails_hash: str,
) -> list[str]:
    """Check if submitted hashes match any prior-day submission for this employee.

    Args:
        conn: database connection
        employee_id: employee identifier
        audit_date: submission date (YYYY-MM-DD)
        full_hash: pHash hex of full-body image
        nails_hash: pHash hex of nails image

    Returns:
        ["RECYCLED_PHOTO"] if Hamming distance <= threshold for ANY prior hash, else []
        detail includes matched date for context
    """
    prior = prior_hashes(conn, employee_id, audit_date)
    if not prior:
        return []

    threshold = CONFIG.phash_hamming_threshold

    for row in prior:
        prior_date = row["submission_date"]
        prior_full = row["full_hash"]
        prior_nails = row["nails_hash"]

        # Check full-body hash
        if prior_full and full_hash:
            if hamming(full_hash, prior_full) <= threshold:
                return ["RECYCLED_PHOTO"]

        # Check nails hash
        if prior_nails and nails_hash:
            if hamming(nails_hash, prior_nails) <= threshold:
                return ["RECYCLED_PHOTO"]

    return []


def check_stale(audit_date: str, full_capture_date: str | None, nails_capture_date: str | None) -> list[str]:
    """Check if EXIF capture dates match the audit submission date.

    Args:
        audit_date: submission date (YYYY-MM-DD)
        full_capture_date: EXIF capture date from full-body image (YYYY-MM-DD or None)
        nails_capture_date: EXIF capture date from nails image (YYYY-MM-DD or None)

    Returns:
        ["STALE_PHOTO"] if any EXIF date != audit_date and is present, else []
        if EXIF absent → no flag (cannot prove staleness)
    """
    flags = []

    # Full-body image
    if full_capture_date and full_capture_date != audit_date:
        flags.append("STALE_PHOTO")

    # Nails image
    if nails_capture_date and nails_capture_date != audit_date:
        if "STALE_PHOTO" not in flags:
            flags.append("STALE_PHOTO")

    return flags


def audit(
    conn: sqlite3.Connection,
    sub_employee_id: str,
    audit_date: str,
    full_path: str,
    nails_path: str,
) -> tuple[list[str], str, str]:
    """Orchestrate self-audit: compute hashes, check recycle + stale.

    Args:
        conn: database connection
        sub_employee_id: employee identifier
        audit_date: submission date (YYYY-MM-DD)
        full_path: path to full-body image
        nails_path: path to nails image

    Returns:
        (flags, full_hash, nails_hash)
        flags: list of flag strings (e.g. ["RECYCLED_PHOTO", "STALE_PHOTO"])
        hashes: computed pHashes (hex strings)
    """
    # Compute hashes
    full_hash = phash_hex(full_path)
    nails_hash = phash_hex(nails_path)

    # Check for recycle
    recycle_flags = check_recycle(conn, sub_employee_id, audit_date, full_hash, nails_hash)

    # Extract EXIF dates
    full_capture_date = exif_capture_date(full_path)
    nails_capture_date = exif_capture_date(nails_path)

    # Check for stale
    stale_flags = check_stale(audit_date, full_capture_date, nails_capture_date)

    all_flags = recycle_flags + stale_flags

    return (all_flags, full_hash, nails_hash)


if __name__ == "__main__":
    """Smoke test: recycle detection via in-memory SQLite."""
    import tempfile

    from PIL import Image

    from netra.database import init_db, session, upsert_hashes

    # Create a temporary database
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = f"{tmpdir}/test.db"
        init_db(db_path)

        # Create two test images with distinct patterns
        # Image 1: black/white checkerboard (20px squares)
        img1 = Image.new("RGB", (800, 600), color="white")
        pix1 = img1.load()
        for y in range(600):
            for x in range(800):
                if ((x // 20) + (y // 20)) % 2 == 0:
                    pix1[x, y] = (0, 0, 0)
        img1_path = f"{tmpdir}/img1.png"
        img1.save(img1_path)

        # Image 2: different pattern (diagonal lines)
        img2 = Image.new("RGB", (800, 600), color="white")
        pix2 = img2.load()
        for y in range(600):
            for x in range(800):
                if (x + y) % 40 < 20:
                    pix2[x, y] = (0, 0, 0)
        img2_path = f"{tmpdir}/img2.png"
        img2.save(img2_path)

        # Test 1: insert prior hashes for 2025-01-01
        with session(db_path) as conn:
            h1 = phash_hex(img1_path)
            h2 = phash_hex(img2_path)
            upsert_hashes(conn, "emp123", "2025-01-01", h1, h2)

        # Test 2: audit same employee on 2025-01-02 with SAME image (should detect recycle)
        with session(db_path) as conn:
            flags, full_h, nails_h = audit(conn, "emp123", "2025-01-02", img1_path, img2_path)
            assert "RECYCLED_PHOTO" in flags, f"Should detect recycled photo, got {flags}"

        # Test 3: audit same employee with DIFFERENT image (should not flag)
        # Image 3: concentric circles pattern (very different from checkerboard)
        img3 = Image.new("RGB", (800, 600), color="white")
        pix3 = img3.load()
        for y in range(600):
            for x in range(800):
                dist = ((x - 400) ** 2 + (y - 300) ** 2) ** 0.5
                if int(dist // 30) % 2 == 0:
                    pix3[x, y] = (0, 0, 0)
        img3_path = f"{tmpdir}/img3.png"
        img3.save(img3_path)

        with session(db_path) as conn:
            flags, _, _ = audit(conn, "emp123", "2025-01-03", img3_path, img3_path)
            assert "RECYCLED_PHOTO" not in flags, f"Should not flag different image, got {flags}"

        # Test 4: check_stale with missing EXIF (synthetic images have no EXIF)
        flags = check_stale("2025-01-02", None, None)
        assert flags == [], f"Should not flag when EXIF absent, got {flags}"

        # Test 5: check_stale with mismatched EXIF (would be tested with real EXIF'd images)
        flags = check_stale("2025-01-02", "2025-01-01", None)
        assert "STALE_PHOTO" in flags, f"Should flag stale full photo, got {flags}"

    print("✓ self_audit smoke test passed")
