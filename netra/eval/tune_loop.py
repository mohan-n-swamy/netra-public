"""Autonomous prompt-tuning loop — iterate rubric until Netra meets 98% agreement.

Splits a labelled backtest set into TRAIN (70%) and HELDOUT (30%) deterministically
(by employee_id hash), then iterates:

1. Score TRAIN with a scoring function (real VisionChecker or injected fake)
2. Compare vs human ground-truth, compute agreement
3. If train_agreement >= target AND heldout_agreement >= target → STOP (success)
4. Else: identify worst-diverging cells, gather misclassified examples, revise rubric
5. Re-import rubric, repeat (max 5 iterations)

The loop orchestrates; scoring is injected so tests can pass a deterministic fake.

Rubric revisions are appended to `rubric_tuning.txt` (not inserted into source).
The rubric.py module is updated to auto-append tuning.txt if it exists at import time.

Core orchestration output:
  - tune_runs/iter_N.json with {train_agreement, heldout_agreement, timestamp, ...}
  - Final report on heldout set (never train) to avoid overfitting
"""
from __future__ import annotations

import hashlib
import importlib
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from netra.config import ALL_CELLS
from netra.eval.scorecard import score_run, Scorecard


# --------------------------------------------------------------------------- #
# Deterministic train/heldout split
# --------------------------------------------------------------------------- #
def _split_deterministic(
    submissions: list[dict], train_ratio: float = 0.70
) -> tuple[list[dict], list[dict]]:
    """Deterministic train/heldout split by hash of employee_id.

    Args:
        submissions: list of dicts with 'employee_id', 'submission_date'
        train_ratio: fraction for training set (default 0.70)

    Returns:
        (train_set, heldout_set)
    """
    train, heldout = [], []
    for sub in submissions:
        emp_id = sub.get("employee_id", "")
        # Hash to 0.0-1.0
        h = int(hashlib.md5(emp_id.encode()).hexdigest(), 16)
        is_train = (h % 1000) / 1000.0 < train_ratio
        if is_train:
            train.append(sub)
        else:
            heldout.append(sub)
    return train, heldout


# --------------------------------------------------------------------------- #
# Tuning loop orchestrator
# --------------------------------------------------------------------------- #
@dataclass
class TuneResult:
    """Final result of a tuning iteration."""
    iteration: int
    train_agreement: float
    heldout_agreement: float
    timestamp: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    worst_cells: list[tuple[str, float, list[tuple[str, str, int]]]] = field(
        default_factory=list
    )
    remark: str = ""


def iterate(
    train_set: list[dict],
    heldout_set: list[dict],
    human_scores: list[dict],
    score_fn: Optional[Callable[[dict, list[dict]], dict]] = None,
    target: float = 0.98,
    max_iters: int = 5,
    output_dir: str = "tune_runs",
) -> TuneResult:
    """Run the autonomous tuning loop.

    Args:
        train_set: list of training submissions (with cells + images)
        heldout_set: list of heldout submissions (for final validation only)
        human_scores: list of human ground-truth scores (for both sets)
        score_fn: callable(submission, human_scores) -> netra_cells dict.
                 If None, uses real VisionChecker (requires images + OpenAI key).
                 For testing, pass a deterministic fake.
        target: agreement threshold (default 0.98 = 98%)
        max_iters: maximum iterations before stopping (default 5)
        output_dir: directory to write tune_runs/iter_N.json

    Returns:
        TuneResult with final metrics and worst cells.

    Raises:
        ValueError: if train_set or heldout_set is empty.
    """
    if not train_set or not heldout_set:
        raise ValueError("Both train_set and heldout_set must be non-empty")

    Path(output_dir).mkdir(parents=True, exist_ok=True)

    # Default score function: real VisionChecker (requires images + OpenAI).
    # Re-resolve the class via the module at CALL time so that after a mid-loop
    # importlib.reload(netra.vision_checker) we build the checker with the NEW
    # (tuned) prefix — a closure-bound `from ... import VisionChecker` would
    # keep the stale class and the tuning would never take effect (codex bug).
    if score_fn is None:
        import netra.vision_checker as _vc

        def score_fn(sub: dict, _human_scores: list[dict]) -> dict:
            checker = _vc.VisionChecker()
            result = checker.score(sub["full_body_file_id"], sub["nails_file_id"])
            return result.cells

    final_result: Optional[TuneResult] = None
    rubric_fingerprint_history: list[str] = []

    for iteration in range(max_iters):
        print(f"\n--- Iteration {iteration + 1} / {max_iters} ---")

        # Score train set
        train_netra_results = []
        for sub in train_set:
            netra_cells = score_fn(sub, human_scores)
            train_netra_results.append({
                "employee_id": sub["employee_id"],
                "submission_date": sub.get("submission_date", sub.get("audit_date", "")),
                "cells": netra_cells,
            })

        # Score heldout set (for validation)
        heldout_netra_results = []
        for sub in heldout_set:
            netra_cells = score_fn(sub, human_scores)
            heldout_netra_results.append({
                "employee_id": sub["employee_id"],
                "submission_date": sub.get("submission_date", sub.get("audit_date", "")),
                "cells": netra_cells,
            })

        # Compare train
        train_sc = score_run(train_netra_results, human_scores)
        train_agreement = train_sc.overall_agreement_pct / 100.0

        # Compare heldout
        heldout_sc = score_run(heldout_netra_results, human_scores)
        heldout_agreement = heldout_sc.overall_agreement_pct / 100.0

        print(f"  Train agreement:   {train_agreement * 100:.1f}%")
        print(f"  Heldout agreement: {heldout_agreement * 100:.1f}%")

        # Check rubric fingerprint (to detect if it changed)
        try:
            from netra.rubric import prefix_fingerprint
            fp = prefix_fingerprint()
            rubric_fingerprint_history.append(fp)
        except Exception:
            pass

        # Write iteration result
        result = TuneResult(
            iteration=iteration + 1,
            train_agreement=train_agreement * 100.0,
            heldout_agreement=heldout_agreement * 100.0,
            worst_cells=train_sc.worst_cells(k=3),
        )
        final_result = result

        iter_file = Path(output_dir) / f"iter_{iteration + 1}.json"
        iter_file.write_text(
            json.dumps({
                "iteration": iteration + 1,
                "train_agreement_pct": train_agreement * 100.0,
                "heldout_agreement_pct": heldout_agreement * 100.0,
                "timestamp": result.timestamp,
                "worst_cells": [
                    {
                        "cell": cell,
                        "agreement_pct": agreement_pct,
                        "confusion_samples": [
                            {"human": h, "netra": n, "count": count}
                            for h, n, count in confusion_samples
                        ],
                    }
                    for cell, agreement_pct, confusion_samples in result.worst_cells
                ],
            }, indent=2),
            encoding="utf-8",
        )

        # Success criteria: both train AND heldout >= target
        if train_agreement >= target and heldout_agreement >= target:
            print(f"\n✓ Target achieved! {heldout_agreement * 100:.1f}% on heldout")
            result.remark = f"✓ Success at iteration {iteration + 1}"
            return result

        # Convergence check: no improvement 2 iters in a row
        if iteration >= 1:
            prev_iter_file = Path(output_dir) / f"iter_{iteration}.json"
            if prev_iter_file.exists():
                prev_iter = json.loads(prev_iter_file.read_text())
                prev_heldout = prev_iter["heldout_agreement_pct"]
                curr_heldout = result.heldout_agreement

                if abs(curr_heldout - prev_heldout) < 1.0:  # <1 pp improvement
                    if iteration >= 2:
                        # Check the one before, too
                        prev_prev_file = Path(output_dir) / f"iter_{iteration - 1}.json"
                        if prev_prev_file.exists():
                            prev_prev_iter = json.loads(prev_prev_file.read_text())
                            prev_prev_heldout = prev_prev_iter["heldout_agreement_pct"]

                            if abs(prev_heldout - prev_prev_heldout) < 1.0:
                                print(
                                    f"\n⚠ Plateau detected (no improvement 2 iters). "
                                    f"Stopping at iteration {iteration + 1}"
                                )
                                result.remark = (
                                    f"Plateau after {iteration + 1} iterations"
                                )
                                return result

        # Revision step: append tuning exemplars to rubric_tuning.txt
        worst = train_sc.worst_cells(k=1)
        if worst:
            worst_cell, worst_agreement, confusion_samples = worst[0]
            print(f"\n  Revising rubric for worst cell: {worst_cell} ({worst_agreement:.1f}%)")

            # Build a revision exemplar from the first mismatch
            if confusion_samples:
                h_verdict, n_verdict, count = confusion_samples[0]
                revision_exemplar = (
                    f"\n- Netra said {n_verdict} but auditor said {h_verdict} "
                    f"on {worst_cell} ({count} case(s)). "
                    f"Clarify the {worst_cell} rule."
                )

                # Shared path: rubric.TUNING_FILE is where rubric.py reads at
                # import — writer and reader can never drift apart.
                from netra.rubric import TUNING_FILE

                tuning_file = TUNING_FILE
                if tuning_file.exists():
                    tuning_file.write_text(
                        tuning_file.read_text(encoding="utf-8") + revision_exemplar,
                        encoding="utf-8",
                    )
                else:
                    tuning_file.write_text(revision_exemplar, encoding="utf-8")

                print(f"  → Appended revision to rubric_tuning.txt")

                # CRITICAL (codex bug): actually reload so the NEXT iteration's
                # scorer uses the new prefix. rubric.py reads rubric_tuning.txt
                # at import; vision_checker captured STATIC_RUBRIC_PREFIX at its
                # import. Reload BOTH, then the score_fn must build a fresh
                # VisionChecker (the default real score_fn does — see below).
                # Without this the loop reports phantom improvement.
                import netra.rubric
                import netra.vision_checker
                importlib.reload(netra.rubric)
                importlib.reload(netra.vision_checker)
                new_fp = netra.rubric.prefix_fingerprint()
                print(f"  Rubric reloaded — new prefix fingerprint {new_fp}")

    # Max iterations reached
    if final_result is None:
        final_result = TuneResult(
            iteration=max_iters,
            train_agreement=0.0,
            heldout_agreement=0.0,
            remark=f"Max iterations ({max_iters}) reached without target",
        )

    print(
        f"\n⚠ Max iterations ({max_iters}) reached. "
        f"Final heldout agreement: {final_result.heldout_agreement:.1f}%"
    )
    return final_result


# --------------------------------------------------------------------------- #
# __main__ — synthetic offline test with injected scorer
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    # Synthetic submissions (no images needed with fake scorer)
    synthetic_submissions = [
        {
            "employee_id": f"E{i:03d}",
            "submission_date": "2026-06-10",
            "full_body_file_id": f"file_{i}_body",
            "nails_file_id": f"file_{i}_nails",
        }
        for i in range(20)
    ]

    # Synthetic human scores
    synthetic_human = [
        {
            "employee_id": f"E{i:03d}",
            "audit_date": "2026-06-10",
            "cells": {
                "uploaded": "PASS" if i % 2 == 0 else "FAIL",
                "nail_trimmed": "PASS" if i % 3 != 0 else "FAIL",
                "hair_groomed": "PASS",
                "clean_shave": "PASS" if i % 4 == 0 else "FAIL",
                "neat_uf": "PASS",
                "uf_ironed": "PASS",
                "jewellery": "PASS",
                "shoes_type": "PASS",
                "shoe_polished": "PASS",
            },
        }
        for i in range(20)
    ]

    # Deterministic fake scorer: returns random agreement that improves each iteration
    iteration_counter = {"count": 0}

    def fake_score_fn(sub: dict, human_scores: list[dict]) -> dict:
        """Return mock cells that improve slightly with each call."""
        emp_id = sub["employee_id"]
        # Find human score for this employee
        human = next(
            (h for h in human_scores if h["employee_id"] == emp_id),
            None,
        )
        if not human:
            # Return FAIL across the board if no human score (shouldn't happen in test)
            return {c: "FAIL" for c in ALL_CELLS}

        # Start with human's answer, add some disagreements that decrease over iterations
        cells = human["cells"].copy()
        iteration = iteration_counter["count"]

        # Introduce disagreements on nail_trimmed and clean_shave that decrease with iteration
        if iteration == 0:
            cells["nail_trimmed"] = "FAIL" if cells["nail_trimmed"] == "PASS" else "PASS"
            cells["clean_shave"] = "FAIL" if cells["clean_shave"] == "PASS" else "PASS"
        elif iteration == 1:
            cells["clean_shave"] = "FAIL" if cells["clean_shave"] == "PASS" else "PASS"

        iteration_counter["count"] += 1
        return cells

    # Split deterministically
    train_set, heldout_set = _split_deterministic(synthetic_submissions, train_ratio=0.70)

    print(f"Train set: {len(train_set)} submissions")
    print(f"Heldout set: {len(heldout_set)} submissions")
    print()

    # Run the loop (offline, no network, no images)
    result = iterate(
        train_set=train_set,
        heldout_set=heldout_set,
        human_scores=synthetic_human,
        score_fn=fake_score_fn,
        target=0.98,
        max_iters=5,
        output_dir="tune_runs",
    )

    print()
    print("=" * 60)
    print(f"Final Result:")
    print(f"  Iteration: {result.iteration}")
    print(f"  Train agreement: {result.train_agreement:.1f}%")
    print(f"  Heldout agreement: {result.heldout_agreement:.1f}%")
    print(f"  Remark: {result.remark}")
    print("=" * 60)

    # Verify tune_runs/ was written
    tune_dir = Path("tune_runs")
    assert tune_dir.exists(), "tune_runs/ directory not created"

    iter_files = list(tune_dir.glob("iter_*.json"))
    assert len(iter_files) > 0, "No iter_N.json files written"
    print(f"✓ Wrote {len(iter_files)} iteration result files")

    # Verify the loop converged or plateau-detected
    assert result.iteration > 0, "Loop did not run"
    assert (
        result.remark and ("Success" in result.remark or "Plateau" in result.remark or "Max" in result.remark)
    ), f"Unexpected remark: {result.remark}"

    print("✓ All assertions passed")
