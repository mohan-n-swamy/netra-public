"""Shared pytest fixtures for Netra tests."""
from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest
from PIL import Image

from netra.database import init_db, session


@pytest.fixture
def tmp_db():
    """Temporary SQLite database for testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = f"{tmpdir}/test.db"
        init_db(db_path)
        yield db_path


@pytest.fixture
def tmp_images():
    """Create temporary test images (sharp and blurry) with real file paths."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)

        # Sharp image: vertical gradient
        sharp = Image.new("RGB", (800, 600), color="white")
        pix = sharp.load()
        for y in range(600):
            for x in range(800):
                pix[x, y] = (x % 256, y % 256, 128)
        sharp_path = tmpdir / "sharp.png"
        sharp.save(sharp_path)

        # Blurry image: uniform color
        blurry = Image.new("RGB", (800, 600), color=(128, 128, 128))
        blurry_path = tmpdir / "blurry.png"
        blurry.save(blurry_path)

        # Small image (below min width)
        tiny = Image.new("RGB", (400, 300), color=(200, 200, 200))
        tiny_path = tmpdir / "tiny.png"
        tiny.save(tiny_path)

        # Checkerboard: distinct pattern for hash testing
        checker = Image.new("RGB", (800, 600), color="white")
        pix_c = checker.load()
        for y in range(600):
            for x in range(800):
                if ((x // 20) + (y // 20)) % 2 == 0:
                    pix_c[x, y] = (0, 0, 0)
        checker_path = tmpdir / "checker.png"
        checker.save(checker_path)

        yield {
            "sharp": str(sharp_path),
            "blurry": str(blurry_path),
            "tiny": str(tiny_path),
            "checker": str(checker_path),
        }


@pytest.fixture
def tmp_image_with_exif():
    """Create a test image with EXIF DateTimeOriginal (requires piexif).

    Yields path to image. If piexif unavailable, skip is yielded.
    """
    try:
        import piexif
    except ImportError:
        pytest.skip("piexif not installed")

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)

        # Create image
        img = Image.new("RGB", (800, 600), color=(100, 100, 100))
        img_path = tmpdir / "with_exif.jpg"
        img.save(img_path)

        # Add EXIF DateTimeOriginal
        exif_dict = {"0th": {piexif.ImageIFD.DateTime: b"2025-07-08 14:30:00"}}
        exif_bytes = piexif.dump(exif_dict)

        img_exif = Image.open(img_path)
        img_exif.save(img_path, "jpeg", exif=exif_bytes)

        yield str(img_path)


@pytest.fixture
def db_session(tmp_db):
    """Context manager for database operations."""
    def make_session():
        return session(tmp_db)
    return make_session
