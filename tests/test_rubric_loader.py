import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from netra.rubric_loader import load_rubric


def test_declarative_rubric_excludes_cannot_assess_from_denominator():
    r = load_rubric(REPO / "config" / "rubric.example.yaml")
    assert r.max_score == 6
    res = r.compute_score(
        uploaded=True,
        verdicts={
            "id_badge_visible": "PASS",
            "safety_vest_or_uniform": "PASS",
            "protective_footwear": "CANNOT_ASSESS",
            "gloves_or_hand_hygiene": "FAIL",
        },
    )
    # uploaded(2) + badge(1) + uniform(1) = 4 earned out of 5 assessed (footwear CANNOT_ASSESS excluded) -> 80.0%
    assert res["earned"] == 4 and res["assessed_max"] == 5 and res["compliance_pct"] == 80.0


def test_netra_demo_cli():
    out = subprocess.run([sys.executable, str(REPO / "bin" / "netra-demo.py")], capture_output=True, text=True, check=True)
    assert '"compliance_pct": 80.0' in out.stdout
