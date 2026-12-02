#!/usr/bin/env python3
"""netra-demo.py — Zero-credential local demonstration of Netra's declarative YAML rubric & CANNOT_ASSESS fair scoring."""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from netra.rubric_loader import load_rubric  # noqa: E402

rubric = load_rubric(REPO / "config" / "rubric.example.yaml")
sample_verdicts = {
    "id_badge_visible": "PASS",
    "safety_vest_or_uniform": "PASS",
    "protective_footwear": "CANNOT_ASSESS",  # cropped frame -> excluded from denominator rather than unfair FAIL
    "gloves_or_hand_hygiene": "FAIL",
}
print(json.dumps({
    "domain": rubric.domain,
    "verdicts": sample_verdicts,
    "score": rubric.compute_score(uploaded=True, verdicts=sample_verdicts),
}, indent=2))
