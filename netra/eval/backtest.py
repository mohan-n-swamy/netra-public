"""Accuracy backtest harness — the >98% proof.

Joins past submissions (with their two images) to the human auditor's 9-cell
score by (employee_id, audit_date), re-scores with Netra, and reports per-cell +
overall agreement via scorecard.py. Feeds tune_loop.

REQUIRES the service account to resolve the sheet's per-submission image links
(see ops/share_uploads_with_sa.gs — ops.dispatch shares uploads with the SA).
Until then `--probe` reports how many rows are joinable + downloadable so you
know the backtest's reachable size before spending on vision calls.

Cost-gated: never scores the full corpus. `--sample N` (default 60) takes a
stratified-by-city sample; prints an estimated cost before scoring.
"""
from __future__ import annotations

import argparse
import os
import random
import sys

from netra.config import CONFIG, VISION_CELLS
from netra.legacy.drive_client import DriveClient
from netra.eval.scorecard import score_run
from netra.legacy.sheets_client import SheetsClient
from netra.vision_checker import VisionChecker

# ~$0.005/image at high detail, 2 images, ~1.3 calls avg (some 2-pass).
_EST_USD_PER_ROW = 0.013


def _real_human_rows(human: list[dict]) -> list[dict]:
    """Filter the human-score read to rows with a genuine >=8-cell score.

    read_human_scores also returns submission-tab noise (empty cells / blank
    city). A real audited row has most of the 9 cells filled.
    """
    return [h for h in human if len(h.get("cells", {})) >= 8 and h.get("employee_id")]


def probe() -> None:
    sc = SheetsClient(CONFIG.google_credentials_file)
    subs = sc.read_submissions(CONFIG.source_sheet_id)
    human = _real_human_rows(sc.read_human_scores(CONFIG.source_sheet_id))
    sub_key = {(s.employee_id, s.audit_date): s for s in subs if s.full_body_file_id and s.nails_file_id}
    joinable = [h for h in human if (h["employee_id"], h["audit_date"]) in sub_key]
    print(f"submissions w/ both images : {len(sub_key)}")
    print(f"real human-scored rows     : {len(human)}")
    print(f"joinable (score + 2 images): {len(joinable)}")

    # Probe downloadability on a few joinable rows (the SA-sharing gate).
    dc = DriveClient(CONFIG.google_credentials_file)
    ok = 0
    for h in joinable[:5]:
        s = sub_key[(h["employee_id"], h["audit_date"])]
        try:
            p = dc.download_image(s.full_body_file_id, dest_dir=CONFIG.tmp_dir)
            ok += 1
            dc.cleanup([p])
        except Exception:
            pass
    print(f"downloadable (of 5 probed) : {ok}/5  "
          + ("— images resolvable, backtest ready" if ok else
             "— SA cannot resolve sheet image links yet (run ops/share_uploads_with_sa.gs)"))


def run(sample: int, seed: int) -> int:
    sc = SheetsClient(CONFIG.google_credentials_file)
    subs = sc.read_submissions(CONFIG.source_sheet_id)
    human = _real_human_rows(sc.read_human_scores(CONFIG.source_sheet_id))
    sub_key = {(s.employee_id, s.audit_date): s for s in subs if s.full_body_file_id and s.nails_file_id}
    joinable = [h for h in human if (h["employee_id"], h["audit_date"]) in sub_key]
    if not joinable:
        print("No joinable rows. Run ops/share_uploads_with_sa.gs first.", file=sys.stderr)
        return 1

    # stratify by city, deterministic
    rng = random.Random(seed)
    by_city: dict[str, list] = {}
    for h in joinable:
        by_city.setdefault(h.get("city", "?"), []).append(h)
    picked: list[dict] = []
    per = max(1, sample // max(1, len(by_city)))
    for city, rows in by_city.items():
        rng.shuffle(rows)
        picked.extend(rows[:per])
    picked = picked[:sample]

    print(f"[COST: {len(picked)} rows × ~${_EST_USD_PER_ROW} = ~${len(picked) * _EST_USD_PER_ROW:.2f}]")
    dc = DriveClient(CONFIG.google_credentials_file)
    chk = VisionChecker()
    os.makedirs(CONFIG.tmp_dir, exist_ok=True)

    netra_results: list[dict] = []
    total_calls = total_cached = 0
    for h in picked:
        s = sub_key[(h["employee_id"], h["audit_date"])]
        try:
            fp = dc.download_image(s.full_body_file_id, dest_dir=CONFIG.tmp_dir)
            npath = dc.download_image(s.nails_file_id, dest_dir=CONFIG.tmp_dir)
            r = chk.score(fp, npath)
            cells = {"uploaded": "PASS", **{c: r.cells.get(c, "CANNOT_ASSESS") for c in VISION_CELLS}}
            netra_results.append({
                "employee_id": h["employee_id"], "audit_date": h["audit_date"], "cells": cells,
            })
            total_calls += r.vision_calls
            total_cached += r.cached_tokens
            dc.cleanup([fp, npath])
        except Exception as e:
            print(f"  skip {h['employee_id']}/{h['audit_date']}: {type(e).__name__}", file=sys.stderr)

    sc_card = score_run(netra_results, picked)
    print(sc_card.render_console())
    print(f"\nvision_calls={total_calls}  cached_tokens={total_cached}  rows_scored={len(netra_results)}")
    return 0


def run_days_api(dates: list[str], city_id: int, no_run: bool) -> int:
    """The >=98%-over-3-days gate on the API source.

    For each day: run the audit on source=api (unless --no-run), then compare the
    DB results to the human auditor's ground truth (source-sheet scores via
    scorecard) and print agreement + coverage. Never asserts — MEASURES + prints
    a per-day + aggregate verdict; a human decides if the gate is met.
    """
    from netra.eval.scorecard import from_db_and_sheet

    GOAL, MIN_COV = 98.0, 95.0
    token = os.environ.get("SCHED_TOKEN")

    if not no_run:
        try:
            CONFIG.openai_key()
        except Exception:
            print("No OpenAI key — run on the VPS, or --no-run to measure existing DB results.",
                  file=sys.stderr)
            return 1
        from netra.scheduler import run_batch
        for d in dates:
            summary = run_batch(audit_date=d, source="api", city_id=city_id,
                                scheduler_token=token, dry_run=False)
            if summary.get("error"):
                print(f"[{d}] run error: {summary['error']}", file=sys.stderr)
                return 1
            print(f"[{d}] processed={summary['processed']} pass={summary['pass']} "
                  f"fail={summary['fail']} cannot_assess={summary['cannot_assess']} "
                  f"skipped={summary.get('skipped_already_scored', 0)} "
                  f"calls={summary['total_vision_calls']}")
        print("-" * 60)

    agreements, coverages, mets = [], [], []
    for d in dates:
        try:
            sc = from_db_and_sheet(d, CONFIG.database_path, CONFIG.source_sheet_id)
        except Exception as e:
            print(f"[{d}] measure failed: {e}", file=sys.stderr)
            mets.append(False)
            continue
        met = sc.overall_agreement_pct >= GOAL and sc.coverage_pct >= MIN_COV
        agreements.append(sc.overall_agreement_pct)
        coverages.append(sc.coverage_pct)
        mets.append(met)
        print(f"[{d}] {sc.headline}")

    print("=" * 60)
    if not agreements:
        print("no days measured")
        return 2
    avg_a = sum(agreements) / len(agreements)
    all_met = len(mets) == len(dates) and all(mets)
    if len(dates) < 3:
        print(f"WARNING: {len(dates)} day(s) — gate is defined over >=3 days.")
    print(f"{len(dates)}-day backtest: avg agreement {avg_a:.1f}% · goal {GOAL}% every day · "
          f"{'GATE MET' if all_met else 'GATE NOT MET'}")
    print("  " + ", ".join(f"{d}={'✓' if m else '✗'}" for d, m in zip(dates, mets)))
    return 0 if all_met else 2


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true", help="report joinable/downloadable counts, no scoring")
    ap.add_argument("--sample", type=int, default=60)
    ap.add_argument("--seed", type=int, default=42)
    # API-source per-day gate (the >=98%-over-3-days proof)
    ap.add_argument("--dates", help="comma-separated YYYY-MM-DD — run the per-day API-source gate")
    ap.add_argument("--city-id", type=int, default=7, help="scheduler city_id (default 7=BLR)")
    ap.add_argument("--no-run", action="store_true", help="with --dates: skip scoring, only measure DB vs human")
    args = ap.parse_args()
    if args.dates:
        days = [d.strip() for d in args.dates.split(",") if d.strip()]
        sys.exit(run_days_api(days, args.city_id, args.no_run))
    elif args.probe:
        probe()
    else:
        sys.exit(run(args.sample, args.seed))
