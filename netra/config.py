"""Central config + shared data contracts for Project Netra.

All env-driven. Reads OpenAI key from a file path (rig convention) or a direct
env var. Everything credential/path-related lives here so no other module
hard-codes a secret or a magic number.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


# --------------------------------------------------------------------------- #
# Verdict + the 9-cell grid (single source of truth — mirrors the human tab)
# --------------------------------------------------------------------------- #
class Verdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    CANNOT_ASSESS = "CANNOT_ASSESS"


# Cell 1 ("uploaded") is DERIVED from the sheet, weight 2, never sent to vision.
# Cells 2-9 are vision-scored, weight 1 each. Order + keys match the human grid.
UPLOADED_CELL = "uploaded"

VISION_CELLS: tuple[str, ...] = (
    "nail_trimmed",        # 2 — nails short/clean, no polish  (nails image)
    "hair_groomed",        # 3 — Women bun+net / Men hair cut
    "clean_shave",         # 4 — clean-shave or beard <=0.5mm (men); clean face
    "neat_uf",             # 5 — uniform neat + complete (stripes/belt/ID via remark)
    "uf_ironed",           # 6 — not wrinkled
    "jewellery",           # 7 — only allowed studs/chain
    "shoes_type",          # 8 — black formal, not casual/sports
    "shoe_polished",       # 9 — polished, not dirty/torn
)

ALL_CELLS: tuple[str, ...] = (UPLOADED_CELL,) + VISION_CELLS

CELL_WEIGHTS: dict[str, int] = {UPLOADED_CELL: 2, **{c: 1 for c in VISION_CELLS}}
REQUIRED_SCORE: int = sum(CELL_WEIGHTS.values())  # == 10


# --------------------------------------------------------------------------- #
# Submission — the shared input contract. BOTH sources (sheet + scheduler API)
# yield this same shape; the rest of the pipeline is source-agnostic. Lives here
# (not in a source client) because it is the contract, not a source detail.
# --------------------------------------------------------------------------- #
@dataclass
class Submission:
    """One employee's grooming audit submission (source-agnostic)."""

    employee_id: str
    name: str
    hub: str
    city: str
    audit_date: str  # YYYY-MM-DD, normalised from sheet (DD/MM/YYYY)
    full_body_file_id: str | None = None
    nails_file_id: str | None = None
    raw_row: list = field(default_factory=list)  # original row for debugging
    # API source (scheduler attendance API) populates these instead of Drive ids:
    # signed media URLs + the sheet-free uploaded fact. None = sheet source.
    full_body_url: str | None = None
    nails_url: str | None = None
    uploaded_ok: bool | None = None  # API attendance_given==true && date match
    # The scheduler's OWN FieldSpecialist id (attendance `id`), which is NOT emp_id — e.g.
    # id=1768 has emp_id=2923. The penalty write-back API identifies a person by
    # this id, so it must survive from the attendance read to the penalty POST.
    # None on the legacy sheet source (that cohort has no scheduler identity).
    scheduler_specialist_id: int | None = None

# Human-readable labels for dashboard / output sheet (drop-in for "Audit Score").
CELL_LABELS: dict[str, str] = {
    "uploaded": "Uploaded",
    "nail_trimmed": "Nail trimmed (No Nail Polish)",
    "hair_groomed": "Hair well groomed",
    "clean_shave": "Clean shave / Clean face",
    "neat_uf": "Neat UF",
    "uf_ironed": "UF Ironed",
    "jewellery": "Unwanted jewellery",
    "shoes_type": "Shoes (Sports or Dark Coloured)",
    "shoe_polished": "Shoe Polished/Clean",
}

CITIES: tuple[str, ...] = ("BLR", "MUM", "DEL", "NOA", "HYD", "PNQ")

# Scheduler attendance API city_id ↔ ORG city. DERIVED + VERIFIED 2026-07-05 by
# joining scheduler emp_ids → VOC CT hub_org.hub_specialists → hub.city_code (15/15 per
# city). The scheduler city_id scheme is its OWN (NOT VOC CT's city_id_snowflake).
#
# CORRECTION: city_id=7 is MUMBAI, not BLR. The old {7:"BLR"} was wrong — it came from
# the scheduler sample URL and was assumed to be Bengaluru; the hub join proves 7=MUM,
# 1=BLR. All Netra scans before 2026-07-05 labeled "BLR" were actually Mumbai data.
CITY_ID_TO_NAME: dict[int, str] = {
    1: "BLR",   # Bengaluru  (298/day)
    2: "DEL",   # Gurugram   (55/day)
    3: "NOA",   # Noida      (44/day)
    5: "HYD",   # Hyderabad  (115/day)
    7: "MUM",   # Mumbai     (74/day)  ← was mislabeled BLR
    10: "PNQ",  # Pune       (5/day, added 2026-06-19)
}
# All scheduler city_ids Netra scores when looping all cities.
ALL_CITY_IDS: tuple[int, ...] = (1, 2, 3, 5, 7, 10)

# Host allowlist for downloading API-supplied signed image URLs (SSRF guard).
# Only ORG's media service is ever a legitimate docs[].url host.
MEDIA_URL_ALLOWED_HOSTS: tuple[str, ...] = ("media.ops.example.org",)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _env(key: str, default: str | None = None) -> str | None:
    val = os.getenv(key, default)
    return val.strip() if isinstance(val, str) else val


def _resolve_openai_key() -> str:
    """Key from OPENAI_API_KEY, else read OPENAI_API_KEY_FILE. Never logged."""
    direct = _env("OPENAI_API_KEY")
    if direct:
        return direct
    key_file = _env("OPENAI_API_KEY_FILE")
    if key_file:
        p = Path(os.path.expanduser(key_file))
        if p.is_file():
            return p.read_text(encoding="utf-8").strip()
    raise RuntimeError(
        "No OpenAI key: set OPENAI_API_KEY or point OPENAI_API_KEY_FILE at a "
        "readable file (e.g. ~/.config/netra/openai_key)."
    )


@dataclass(frozen=True)
class Config:
    # OpenAI
    openai_model: str = field(default_factory=lambda: _env("OPENAI_MODEL", "gpt-4o") or "gpt-4o")
    max_concurrent: int = field(default_factory=lambda: int(_env("MAX_CONCURRENT_API_CALLS", "8") or 8))

    # On-demand /api/trigger gate. Per security audit, the SCHEDULED S2S run is
    # the primary LLM path; the manual trigger is OFF by default (no public
    # amplification surface). Set TRIGGER_ENABLED=1 to allow spot-check triggers.
    trigger_enabled: bool = field(
        default_factory=lambda: (_env("TRIGGER_ENABLED", "0") or "0").lower() in ("1", "true", "yes")
    )

    # Daily LLM-spend circuit breaker (spend_quota.py). Both unset → no cap
    # (unbounded; the explicit dev/backtest opt-out). Either set → hard ceiling.
    daily_vision_call_cap: int | None = field(
        default_factory=lambda: int(_env("DAILY_VISION_CALL_CAP") or 0) or None
        if _env("DAILY_VISION_CALL_CAP") else None
    )
    daily_vision_spend_cap_usd: float | None = field(
        default_factory=lambda: float(_env("DAILY_VISION_SPEND_CAP_USD") or 0.0) or None
        if _env("DAILY_VISION_SPEND_CAP_USD") else None
    )
    # Per-call cost estimate used to debit the USD cap before the real cost is
    # known. ~$0.02 ≈ one clean 1-call submission at high detail (see CLAUDE.md).
    vision_call_cost_estimate_usd: float = field(
        default_factory=lambda: float(_env("VISION_CALL_COST_ESTIMATE_USD", "0.02") or 0.02)
    )

    # Scheduler attendance API (alternate source for submissions + grooming pics)
    scheduler_api_base: str = field(
        default_factory=lambda: _env("SCHEDULER_API_BASE", "https://scheduler-api.ops.example.org")
        or "https://scheduler-api.ops.example.org"
    )

    # Penalty write-back. OFF by default: a penalty is a real HR artifact against a
    # named FieldSpecialist, so the write path stays dry-run until deliberately enabled.
    # PENALTY_WRITEBACK=1 arms real POSTs; anything else logs the intended payload.
    penalty_writeback_enabled: bool = field(
        default_factory=lambda: (_env("PENALTY_WRITEBACK", "0") or "0").strip() in ("1", "true", "yes")
    )

    # Google
    google_credentials_file: str = field(
        default_factory=lambda: os.path.expanduser(
            _env("GOOGLE_CREDENTIALS_FILE", "../voc-dashboard/service-account.json") or ""
        )
    )
    source_sheet_id: str = field(default_factory=lambda: _env("SOURCE_SHEET_ID", "") or "")
    output_sheet_id: str = field(default_factory=lambda: _env("OUTPUT_SHEET_ID", "") or "")

    # Self-audit thresholds
    phash_hamming_threshold: int = field(default_factory=lambda: int(_env("PHASH_HAMMING_THRESHOLD", "5") or 5))
    blur_laplacian_min: float = field(default_factory=lambda: float(_env("BLUR_LAPLACIAN_MIN", "80.0") or 80.0))
    min_image_width: int = field(default_factory=lambda: int(_env("MIN_IMAGE_WIDTH", "720") or 720))

    # Flask
    flask_secret_key: str = field(default_factory=lambda: _env("FLASK_SECRET_KEY", "dev") or "dev")
    flask_port: int = field(default_factory=lambda: int(_env("FLASK_PORT", "5000") or 5000))
    dashboard_user: str = field(default_factory=lambda: _env("DASHBOARD_USER", "admin") or "admin")
    dashboard_password: str = field(default_factory=lambda: _env("DASHBOARD_PASSWORD", "") or "")
    trigger_token: str = field(default_factory=lambda: _env("TRIGGER_TOKEN", "") or "")

    # Database
    database_path: str = field(default_factory=lambda: _env("DATABASE_PATH", "netra.db") or "netra.db")

    # Scheduler token store (paste-and-persist; see token_store.py)
    scheduler_token_path: str = field(
        default_factory=lambda: _env("SCHEDULER_TOKEN_PATH", "data/scheduler-token.json")
        or "data/scheduler-token.json"
    )

    # Temp photo dir (deleted after each batch — never persisted)
    tmp_dir: str = "/tmp/netra_photos"

    def openai_key(self) -> str:
        return _resolve_openai_key()


# Module-level singleton. Import `from netra.config import CONFIG`.
CONFIG = Config()
