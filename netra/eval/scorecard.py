"""Auto-comparison scorecard — measure Netra agreement vs human auditors.

Reads ground-truth human scores from the source sheet and Netra results from
the database, joins by (employee_id, audit_date), and produces a cell-level
agreement analysis. CANNOT_ASSESS verdicts are tracked separately and excluded
from strict agreement calculations.

Core outputs:
  - overall agreement % (matched cells / total compared cells)
  - per-cell agreement %
  - confusion matrix per cell (human verdict, netra verdict): count
  - worst-diverging cells (feed to tune_loop.py)
  - headline summary ("X% agreement · goal 98% · [MET|GAP -Ypp]")
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from statistics import mean
from typing import Optional

from netra.config import ALL_CELLS, CONFIG, VISION_CELLS, Verdict
from netra.database import Result, connect, results_for_date
from netra.legacy.sheets_client import SheetsClient


@dataclass
class Scorecard:
    """Aggregated comparison of Netra vs human scores."""

    n_joined: int = 0  # matched (employee_id, audit_date) pairs
    n_unmatched_netra: int = 0  # in DB but not in human scores
    n_unmatched_human: int = 0  # in human scores but not in DB
    overall_agreement_pct: float = 0.0  # matched_cells / total_compared_cells
    per_cell_agreement: dict[str, float] = field(default_factory=dict)  # cell -> %
    confusion_matrices: dict[str, dict[tuple[str, str], int]] = field(
        default_factory=dict
    )  # cell -> {(human, netra): count}
    cannot_assess_counts: dict[str, int] = field(
        default_factory=dict
    )  # cell -> count of CANNOT_ASSESS verdicts
    total_comparisons: int = 0  # total cell pairs compared (excluding CANNOT_ASSESS)
    total_cannot_assess: int = 0  # cell pairs excluded because either side = CANNOT_ASSESS

    @property
    def coverage_pct(self) -> float:
        """% of joined cells actually scored (not CANNOT_ASSESS).

        Honesty guard: 98% agreement on low coverage is NOT success. A model
        that returns CANNOT_ASSESS everywhere would show 0/0 -> high agreement
        on nothing. Coverage exposes that — the success gate needs BOTH high.
        """
        denom = self.total_comparisons + self.total_cannot_assess
        return (100.0 * self.total_comparisons / denom) if denom else 0.0

    @property
    def headline(self) -> str:
        """One-line summary — agreement AND coverage (both gate success)."""
        goal = 98.0
        gap = goal - self.overall_agreement_pct
        status = "MET" if (gap <= 0 and self.coverage_pct >= 95.0) else f"GAP -{gap:.1f}pp"
        return (
            f"Netra vs human: {self.overall_agreement_pct:.1f}% agreement "
            f"(coverage {self.coverage_pct:.1f}%) · goal {goal}% · {status}"
        )

    def worst_cells(self, k: int = 3) -> list[tuple[str, float, list[tuple[str, str, int]]]]:
        """Return top-K worst-performing cells by agreement %.

        Returns list of (cell_key, agreement_pct, confusion_samples) tuples,
        sorted by agreement ascending (worst first).

        Each confusion_sample is (human_verdict, netra_verdict, count).
        """
        cells_by_agreement = sorted(
            self.per_cell_agreement.items(), key=lambda x: x[1]
        )
        result = []
        for cell_key, agreement_pct in cells_by_agreement[:k]:
            confusion = self.confusion_matrices.get(cell_key, {})
            confusion_samples = [
                (h, n, count) for (h, n), count in sorted(confusion.items())
            ]
            result.append((cell_key, agreement_pct, confusion_samples))
        return result

    def render_console(self) -> str:
        """Human-readable table + summary for console output."""
        lines = []
        lines.append("")
        lines.append("=" * 70)
        lines.append(self.headline)
        lines.append("=" * 70)
        lines.append(f"Matched pairs (employee, date): {self.n_joined}")
        lines.append(f"Unmatched (in DB only): {self.n_unmatched_netra}")
        lines.append(f"Unmatched (in sheet only): {self.n_unmatched_human}")
        lines.append(f"Total cell comparisons: {self.total_comparisons}")
        lines.append("")

        # Per-cell table
        lines.append(f"{'Cell':<25} {'Agreement %':>15} {'CANNOT_ASSESS':>15}")
        lines.append("-" * 55)
        for cell in ALL_CELLS:
            pct = self.per_cell_agreement.get(cell, 0.0)
            ca_count = self.cannot_assess_counts.get(cell, 0)
            lines.append(f"{cell:<25} {pct:>14.1f}% {ca_count:>15}")

        # Worst cells detail
        lines.append("")
        lines.append("Worst-performing cells (confusion matrices):")
        lines.append("-" * 55)
        for cell, agreement_pct, confusion_samples in self.worst_cells(k=3):
            lines.append(f"  {cell}: {agreement_pct:.1f}%")
            for human, netra, count in confusion_samples[:3]:
                lines.append(f"    human {human} → netra {netra}: {count} cells")

        lines.append("")
        return "\n".join(lines)


def compare(netra_cells: dict[str, str], human_cells: dict[str, str]) -> dict[str, str]:
    """Compare netra and human cells for a single submission.

    Returns dict {cell: verdict} where verdict is:
      - 'MATCH' if both agree on a non-CANNOT_ASSESS value
      - 'MISMATCH' if they disagree on a non-CANNOT_ASSESS value
      - 'CANNOT_ASSESS' if either is CANNOT_ASSESS
      - 'MISSING_HUMAN' if only in netra_cells
      - 'MISSING_NETRA' if only in human_cells

    Only compares cells present in BOTH dicts (per spec: "only cells present in BOTH").
    """
    result = {}
    for cell in ALL_CELLS:
        if cell not in netra_cells or cell not in human_cells:
            continue

        n_val = netra_cells[cell]
        h_val = human_cells[cell]

        # CANNOT_ASSESS treated specially: not part of strict agreement
        if n_val == "CANNOT_ASSESS" or h_val == "CANNOT_ASSESS":
            result[cell] = "CANNOT_ASSESS"
        elif n_val == h_val:
            result[cell] = "MATCH"
        else:
            result[cell] = "MISMATCH"

    return result


def score_run(
    netra_results: list[dict],
    human_scores: list[dict],
) -> Scorecard:
    """Build a Scorecard from raw netra results and human scores.

    Args:
        netra_results: list of dicts with keys:
            {employee_id, submission_date, cells_json (or cells dict), ...}
        human_scores: list of dicts with keys:
            {employee_id, audit_date, cells, ...}

    Returns:
        Scorecard dataclass with all metrics populated.
    """
    sc = Scorecard()

    # Index by (employee_id, date) for O(1) join
    netra_idx = {}
    for res in netra_results:
        key = (res["employee_id"], res.get("submission_date") or res.get("audit_date"))
        cells = res.get("cells")
        if isinstance(cells, str):
            cells = json.loads(cells)
        netra_idx[key] = cells

    human_idx = {}
    for score in human_scores:
        key = (score["employee_id"], score["audit_date"])
        human_idx[key] = score.get("cells", {})

    # Join on (employee_id, date)
    all_keys = set(netra_idx.keys()) | set(human_idx.keys())
    joined_pairs = []

    for key in all_keys:
        if key in netra_idx and key in human_idx:
            joined_pairs.append((key, netra_idx[key], human_idx[key]))
        elif key in netra_idx:
            sc.n_unmatched_netra += 1
        else:
            sc.n_unmatched_human += 1

    sc.n_joined = len(joined_pairs)

    # Per-cell confusion matrix + agreement
    confusion_matrices: dict[str, dict[tuple[str, str], int]] = {
        c: {} for c in ALL_CELLS
    }
    cannot_assess_counts: dict[str, int] = {c: 0 for c in ALL_CELLS}
    cell_match_counts: dict[str, int] = {c: 0 for c in ALL_CELLS}
    cell_total_counts: dict[str, int] = {c: 0 for c in ALL_CELLS}

    for _key, netra_cells, human_cells in joined_pairs:
        comparison = compare(netra_cells, human_cells)

        for cell, verdict in comparison.items():
            netra_val = netra_cells.get(cell)
            human_val = human_cells.get(cell)

            if verdict == "CANNOT_ASSESS":
                cannot_assess_counts[cell] += 1
            else:
                # Only count non-CANNOT_ASSESS comparisons toward agreement
                cell_total_counts[cell] += 1
                if verdict == "MATCH":
                    cell_match_counts[cell] += 1

                # Record confusion matrix entry
                key = (human_val, netra_val)
                confusion_matrices[cell][key] = (
                    confusion_matrices[cell].get(key, 0) + 1
                )

    # Compute per-cell agreement
    per_cell_agreement = {}
    for cell in ALL_CELLS:
        total = cell_total_counts[cell]
        if total > 0:
            per_cell_agreement[cell] = 100.0 * cell_match_counts[cell] / total
        else:
            per_cell_agreement[cell] = 0.0

    # Overall agreement
    total_comparisons = sum(cell_total_counts.values())
    total_matches = sum(cell_match_counts.values())
    overall = (100.0 * total_matches / total_comparisons) if total_comparisons > 0 else 0.0

    # Populate scorecard
    sc.per_cell_agreement = per_cell_agreement
    sc.confusion_matrices = confusion_matrices
    sc.cannot_assess_counts = cannot_assess_counts
    sc.total_cannot_assess = sum(cannot_assess_counts.values())
    sc.overall_agreement_pct = overall
    sc.total_comparisons = total_comparisons

    return sc


def from_db_and_sheet(
    date_or_none: str | None,
    db_path: str,
    spreadsheet_id: str,
) -> Scorecard:
    """Load Netra results from DB and human scores from sheet, build Scorecard.

    This is the network-laden path (sheet read). Inject fixtures for testing.

    Args:
        date_or_none: if provided, filter to this date (YYYY-MM-DD);
                      if None, load all dates
        db_path: path to netra.db
        spreadsheet_id: Google Sheets ID for the source sheet

    Returns:
        Scorecard dataclass.

    Raises:
        Exception: on Google Sheets API error (403, 404, network).
    """
    # Load from DB
    with connect(db_path) as conn:
        if date_or_none:
            rows = results_for_date(conn, date_or_none)
        else:
            # Load all results
            rows = conn.execute("SELECT * FROM compliance_results ORDER BY employee_id, submission_date").fetchall()

        netra_results = []
        for row in rows:
            netra_results.append({
                "employee_id": row["employee_id"],
                "submission_date": row["submission_date"],
                "cells": row["cells_json"],
            })

    # Load from sheet
    from netra.legacy.sheets_client import SheetsClient
    try:
        client = SheetsClient(CONFIG.google_credentials_file)
        human_scores = client.read_human_scores(spreadsheet_id)
    except Exception as e:
        raise Exception(f"Failed to read human scores from sheet: {e}") from e

    return score_run(netra_results, human_scores)


# --------------------------------------------------------------------------- #
# __main__ — synthetic offline test
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    # Synthetic test data — no network
    synthetic_netra = [
        {
            "employee_id": "E001",
            "submission_date": "2026-06-10",
            "cells": json.dumps({
                "uploaded": "PASS",
                "nail_trimmed": "PASS",
                "hair_groomed": "PASS",
                "clean_shave": "PASS",
                "neat_uf": "PASS",
                "uf_ironed": "PASS",
                "jewellery": "PASS",
                "shoes_type": "PASS",
                "shoe_polished": "PASS",
            }),
        },
        {
            "employee_id": "E002",
            "submission_date": "2026-06-10",
            "cells": json.dumps({
                "uploaded": "PASS",
                "nail_trimmed": "FAIL",
                "hair_groomed": "PASS",
                "clean_shave": "PASS",
                "neat_uf": "PASS",
                "uf_ironed": "PASS",
                "jewellery": "PASS",
                "shoes_type": "FAIL",
                "shoe_polished": "PASS",
            }),
        },
    ]

    synthetic_human = [
        {
            "employee_id": "E001",
            "audit_date": "2026-06-10",
            "cells": {
                "uploaded": "PASS",
                "nail_trimmed": "PASS",
                "hair_groomed": "PASS",
                "clean_shave": "PASS",
                "neat_uf": "PASS",
                "uf_ironed": "PASS",
                "jewellery": "PASS",
                "shoes_type": "PASS",
                "shoe_polished": "PASS",
            },
        },
        {
            "employee_id": "E002",
            "audit_date": "2026-06-10",
            "cells": {
                "uploaded": "PASS",
                "nail_trimmed": "PASS",  # human: PASS, netra: FAIL → mismatch
                "hair_groomed": "PASS",
                "clean_shave": "PASS",
                "neat_uf": "PASS",
                "uf_ironed": "PASS",
                "jewellery": "PASS",
                "shoes_type": "FAIL",
                "shoe_polished": "PASS",
            },
        },
    ]

    sc = score_run(synthetic_netra, synthetic_human)

    # Verify the math: 2 submissions × 9 cells = 18 comparisons
    # E001: all 9 match
    # E002: 8 match (nail_trimmed mismatch), 1 already a match on shoes
    # Total: 17 matches out of 18 = 94.4%
    expected_overall = 17.0 / 18.0 * 100.0

    print(sc.render_console())
    print()
    print(f"Expected overall: {expected_overall:.1f}%")
    print(f"Actual overall:   {sc.overall_agreement_pct:.1f}%")

    assert (
        abs(sc.overall_agreement_pct - expected_overall) < 0.5
    ), f"Math check failed: {sc.overall_agreement_pct} vs {expected_overall}"
    assert (
        sc.n_joined == 2
    ), f"n_joined should be 2, got {sc.n_joined}"
    assert (
        sc.total_comparisons == 18
    ), f"total_comparisons should be 18, got {sc.total_comparisons}"

    print("✓ All assertions passed")
