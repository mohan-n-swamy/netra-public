"""Image processing operations for Netra: pHash, Laplacian variance, EXIF extraction.

Provides photo validation (sharpness, size) and perceptual hash for recycle detection.
No external vision API — all local computation via Pillow + imagehash + numpy convolution.
"""
from __future__ import annotations

from pathlib import Path

import imagehash
import numpy as np
from PIL import Image

from netra.config import CONFIG


def phash_hex(path: str) -> str:
    """Perceptual hash of image as hex string.

    Args:
        path: image file path

    Returns:
        hex string (e.g. "a1b2c3d4...")

    Raises:
        PIL.UnidentifiedImageError: if image cannot be opened
    """
    img = Image.open(path)
    h = imagehash.phash(img)
    return str(h)


def hamming(hex_a: str, hex_b: str) -> int:
    """Hamming distance between two perceptual hashes (hex strings).

    Args:
        hex_a: first pHash as hex
        hex_b: second pHash as hex

    Returns:
        Hamming distance (int)
    """
    hash_a = imagehash.hex_to_hash(hex_a)
    hash_b = imagehash.hex_to_hash(hex_b)
    return int(hash_a - hash_b)


def exif_capture_date(path: str) -> str | None:
    """Extract EXIF capture date (DateTimeOriginal, tag 36867) from image.

    Args:
        path: image file path

    Returns:
        YYYY-MM-DD string, or None if absent/unreadable
    """
    try:
        img = Image.open(path)
        # Pillow >= 8.2 uses img._getexif() (deprecated but works)
        exif = img._getexif()
        if exif is None:
            return None
        # Tag 36867 = DateTimeOriginal
        dt_original = exif.get(36867)
        if not dt_original:
            return None
        # Format: "YYYY:MM:DD HH:MM:SS"
        date_part = dt_original.split()[0]  # "YYYY:MM:DD"
        return date_part.replace(":", "-")  # "YYYY-MM-DD"
    except Exception:
        return None


def preflight(path: str) -> dict:
    """Preflight checks: can open, size, blur detection.

    Args:
        path: image file path

    Returns:
        dict with keys: ok (bool), width (int), height (int), blur_var (float), reason (str)
        - ok=True → all checks passed
        - ok=False → width, height, blur_var, reason indicate the failure
    """
    try:
        img = Image.open(path)
        width, height = img.size
    except Exception as e:
        return {
            "ok": False,
            "width": 0,
            "height": 0,
            "blur_var": 0.0,
            "reason": f"Cannot open image: {e}",
        }

    # Check width
    if width < CONFIG.min_image_width:
        return {
            "ok": False,
            "width": width,
            "height": height,
            "blur_var": 0.0,
            "reason": f"Width {width} < min {CONFIG.min_image_width}",
        }

    # Compute Laplacian variance (blur detection)
    # Convert to grayscale, apply Laplacian kernel, measure variance
    gray_img = img.convert("L")
    gray_array = np.array(gray_img, dtype=np.float32)

    # Laplacian kernel
    laplacian_kernel = np.array([[0, -1, 0], [-1, 4, -1], [0, -1, 0]], dtype=np.float32)

    # Convolve: pad the array to handle edges
    padded = np.pad(gray_array, pad_width=1, mode="edge")
    h, w = padded.shape
    laplacian_response = np.zeros_like(gray_array)

    for i in range(height):
        for j in range(width):
            # Extract 3x3 patch from padded image
            patch = padded[i : i + 3, j : j + 3]
            laplacian_response[i, j] = np.sum(patch * laplacian_kernel)

    blur_var = float(np.var(laplacian_response))

    # Check blur
    if blur_var < CONFIG.blur_laplacian_min:
        return {
            "ok": False,
            "width": width,
            "height": height,
            "blur_var": blur_var,
            "reason": f"Blur variance {blur_var:.2f} < min {CONFIG.blur_laplacian_min}",
        }

    return {
        "ok": True,
        "width": width,
        "height": height,
        "blur_var": blur_var,
        "reason": "",
    }


if __name__ == "__main__":
    """Smoke test: synthetic sharp + blurry images."""
    import tempfile

    # Create a sharp image: vertical gradient
    sharp = Image.new("RGB", (800, 600), color="white")
    pix = sharp.load()
    for y in range(600):
        for x in range(800):
            pix[x, y] = (x % 256, y % 256, 128)
    sharp_path = "/tmp/test_sharp.png"
    sharp.save(sharp_path)

    # Create a blurry image: uniform color
    blurry = Image.new("RGB", (800, 600), color=(128, 128, 128))
    blurry_path = "/tmp/test_blurry.png"
    blurry.save(blurry_path)

    # Test preflight
    result_sharp = preflight(sharp_path)
    result_blurry = preflight(blurry_path)

    assert result_sharp["ok"], f"Sharp image should pass: {result_sharp}"
    assert not result_blurry["ok"], f"Blurry image should fail: {result_blurry}"
    assert "Blur variance" in result_blurry["reason"], f"Reason should mention blur: {result_blurry['reason']}"

    # Test phash + hamming
    h1 = phash_hex(sharp_path)
    h2 = phash_hex(blurry_path)
    dist = hamming(h1, h2)
    assert isinstance(dist, int) and dist >= 0, f"Hamming distance should be non-negative int: {dist}"

    # Test EXIF (won't have date in synthetic images)
    date_sharp = exif_capture_date(sharp_path)
    assert date_sharp is None, f"Synthetic image should have no EXIF date, got {date_sharp}"

    print("✓ image_ops smoke test passed")
