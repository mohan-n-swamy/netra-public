"""Batch orchestrator for Netra: the main pipeline wiring.

Reads submissions from the source sheet, derives uploaded verdict, downloads images,
runs self-audit + vision scoring in parallel, writes results to the database.

Callable API:
  run_batch(audit_date: str|None=None, city: str|None=None, dry_run: bool=False) -> dict

CLI:
  python -m netra.scheduler --date YYYY-MM-DD --city BLR --dry-run
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path
from typing import Any

from netra.config import CONFIG, UPLOADED_CELL, VISION_CELLS
from netra.database import (
    Result,
    add_to_review,
    connect,
    init_db,
    scored_employee_ids,
    session,
    upsert_result,
    upsert_hashes,
)
from netra.image_ops import preflight
from netra.scheduler_client import SchedulerClient
from netra.self_audit import audit as self_audit
from netra.spend_quota import OverBudget
from netra.token_store import TokenExpired, TokenStore
from netra.vision_checker import VisionChecker

logger = logging.getLogger("netra.scheduler")


def _read_img_bytes(path: str | None) -> bytes | None:
    """Read a /tmp photo's bytes for the PG dual-write, or None if absent/unreadable.
    Called in the worker thread before finally-cleanup deletes the file."""
    try:
        if path and os.path.exists(path):
            with open(path, "rb") as fh:
                return fh.read()
    except OSError:
        pass
    return None


def _safe_sub_tmp(employee_id: str, audit_date: str) -> str:
    """Build the per-submission temp dir from sheet-derived fields, safely.

    employee_id and audit_date come from an external Google Sheet — untrusted.
    Sanitize both to an allowlist before interpolating into a filesystem path,
    then confine the result under CONFIG.tmp_dir. A crafted value like
    "../../etc" would otherwise let makedirs/rmdir escape the temp root.
    """
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(employee_id))[:64] or "unknown"
    safe_date = re.sub(r"[^A-Za-z0-9_-]", "_", str(audit_date))[:32] or "nodate"
    root = Path(CONFIG.tmp_dir).resolve()
    sub_tmp = (root / f"{safe_id}_{safe_date}").resolve()
    if not sub_tmp.is_relative_to(root):
        raise ValueError(
            f"refusing path outside tmp_dir: {employee_id!r}/{audit_date!r}"
        )
    return str(sub_tmp)


def _empty_summary() -> dict[str, Any]:
    """Zeroed summary dict — error returns spread this so callers see a stable shape."""
    return {
        "processed": 0, "pass": 0, "fail": 0, "cannot_assess": 0,
        "not_submitted": 0, "recycled": 0, "stale": 0,
        "total_vision_calls": 0, "total_cached_tokens": 0, "cost_estimate_usd": 0.0,
    }


def _token_from_store() -> str:
    """Load the live scheduler JWT from the disk token store (raises TokenExpired)."""
    return TokenStore(CONFIG.scheduler_token_path).get_token()


def run_batch(
    audit_date: str | None = None,
    city: str | None = None,
    dry_run: bool = False,
    source: str = "sheet",
    city_id: int | None = None,
    scheduler_token: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Main batch orchestrator.

    Pipeline per submission:
      1. Read submissions (optionally filtered by date + city).
      2. Derive uploaded verdict (cell 1).
      3. Download images via Drive (skip in dry_run).
      4. Self-audit: compute hashes, check recycle/stale.
      5. Preflight: validate image quality.
      6. Vision score: call GPT-4o (skipped in dry_run).
      7. Upsert result + hashes to database.
      8. Route to review queue if needed.
      9. Cleanup temp files.

    Args:
        audit_date: optional YYYY-MM-DD filter (None = all submissions).
        city: optional city filter (BLR | MUM | HYD | NCR).
        dry_run: if True, skip Drive downloads and vision calls; just exercise structure.

    Returns:
        dict with summary keys:
          - processed: count of submissions processed
          - pass: count with overall_status=PASS
          - fail: count with overall_status=FAIL
          - cannot_assess: count with overall_status=CANNOT_ASSESS
          - not_submitted: count with uploaded=FAIL
          - recycled: count with RECYCLED_PHOTO flag
          - stale: count with STALE_PHOTO flag
          - total_vision_calls: sum of vision_calls across results
          - total_cached_tokens: sum of cached_tokens across results
          - cost_estimate_usd: rough estimate (cached at 50% of input cost)
    """
    if source not in ("sheet", "api"):
        return {**_empty_summary(), "error": f"unknown source {source!r} (sheet|api)"}

    # Initialize database
    init_db(CONFIG.database_path)

    # Read submissions (step 1 sequential). Two sources yield the same Submission
    # shape; only the read + the image-resolve seams differ downstream.
    sheets_client = None
    scheduler_client = None
    try:
        if source == "api":
            if city_id is None:
                return {**_empty_summary(), "error": "source=api requires --city-id"}
            if audit_date is None:
                # Unattended (systemd timer) passes no --date: default to TODAY in IST,
                # the audit's own timezone, so the scheduled run self-dates correctly
                # regardless of the host clock's zone.
                from datetime import datetime, timedelta, timezone
                audit_date = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
                logger.info("source=api: no date given, defaulting to today (IST) = %s", audit_date)
            token = scheduler_token or _token_from_store()
            scheduler_client = SchedulerClient(token)
            submissions = scheduler_client.fetch_attendance(city_id=city_id, date=audit_date)
        else:
            from netra.legacy.sheets_client import SheetsClient
            sheets_client = SheetsClient(CONFIG.google_credentials_file)
            submissions = sheets_client.read_submissions(
                CONFIG.source_sheet_id, audit_date=audit_date
            )
    except TokenExpired as e:
        return {**_empty_summary(), "error": f"TOKEN_EXPIRED: {e}"}
    except Exception as e:
        return {**_empty_summary(), "error": f"Failed to read submissions: {e}"}

    # Filter by city if provided (sheet source uses city names; api already
    # scoped by city_id, so its city field is already the mapped name).
    if city:
        submissions = [s for s in submissions if s.city == city]

    # Idempotency: skip submissions already scored to a DEFINITIVE verdict for
    # this date. A re-trigger (leaked token, retried cron, manual re-run) then
    # costs ~$0 instead of re-paying for every vision call. CANNOT_ASSESS rows
    # are NOT skipped — they deferred and should retry. --force re-scores all.
    skipped_already_scored = 0
    if not force and not dry_run:
        per_date_done: dict[str, set[str]] = {}
        with session(CONFIG.database_path) as conn:
            for d in {s.audit_date for s in submissions}:
                per_date_done[d] = scored_employee_ids(conn, d)
        before = len(submissions)
        submissions = [
            s for s in submissions
            if str(s.employee_id) not in per_date_done.get(s.audit_date, set())
        ]
        skipped_already_scored = before - len(submissions)
        if skipped_already_scored:
            logger.info("idempotency: skipped %d already-scored submissions", skipped_already_scored)

    # Step 2: derive uploaded verdict and separate pass from not-submitted
    with session(CONFIG.database_path) as conn:
        not_submitted = []
        to_process = []

        for sub in submissions:
            # Cell-1 source differs by input: sheet derives from row+date+image;
            # API uses the attendance fact (attendance_given && date match).
            if source == "api":
                uploaded_verdict = "PASS" if sub.uploaded_ok else "FAIL"
            else:
                uploaded_verdict = sheets_client.derive_uploaded(sub, audit_date=sub.audit_date)
            if uploaded_verdict == "FAIL":
                # Create a minimal Result for not_submitted
                result = Result(
                    employee_id=sub.employee_id,
                    submission_date=sub.audit_date,
                    name=sub.name,
                    hub=sub.hub,
                    city=sub.city,
                    cells={UPLOADED_CELL: "FAIL"},
                )
                if not dry_run:  # dry_run must not persist (phantom-row guard, 2026-07-06)
                    upsert_result(conn, result)
                not_submitted.append(sub)
            else:
                to_process.append(sub)

    # Step 3-9: parallel processing per submission
    # Drive is the sheet-source image fetcher only; the API source carries signed
    # image URLs and needs no Google creds. Build the client only when actually used,
    # so an api-only deploy doesn't require the service-account file.
    drive_client = None
    if not dry_run and source == "sheet":
        from netra.legacy.drive_client import DriveClient
        drive_client = DriveClient(CONFIG.google_credentials_file)
    vision_checker = VisionChecker() if not dry_run else None

    # Folder-route index: resolve photos by (name, date) from the response
    # folders, because the sheet's open?id= links point at respondent-owned
    # originals the SA can't read. The folders ARE reachable. Built once/batch.
    folder_index = None
    if not dry_run and source == "sheet":
        try:
            from netra.legacy.folder_source import FolderSource
            folder_index = FolderSource(CONFIG.google_credentials_file).build_index()
            logger.info("folder index: %d full / %d nails", len(folder_index.full), len(folder_index.nails))
        except Exception as e:
            logger.warning("folder index unavailable, falling back to sheet links: %s", e)

    summary = {
        "processed": 0,
        "pass": 0,
        "fail": 0,
        "cannot_assess": 0,
        "not_submitted": len(not_submitted),
        "skipped_already_scored": skipped_already_scored,
        "recycled": 0,
        "stale": 0,
        "total_vision_calls": 0,
        "total_cached_tokens": 0,
    }

    def process_submission(sub):
        """Process one submission: download, audit, score, upsert. Return result + metadata.

        ONE sqlite session spans the whole submission so every add_to_review on
        the error paths writes to a live connection (codex bug: conn was closed
        after the self-audit block). Each thread opens its own session — sqlite
        connections aren't shared across threads.
        """
        downloaded_paths = []
        # Per-submission temp subdir so two submissions sharing a Drive file id
        # don't collide on {file_id}.jpg or have cleanup delete a file in use.
        sub_tmp = _safe_sub_tmp(sub.employee_id, sub.audit_date)
        try:
            full_path = None
            nails_path = None
            if not dry_run and source == "api":
                os.makedirs(sub_tmp, exist_ok=True)
                # API source: photos are signed media URLs on the submission.
                # download_doc enforces the host allowlist (SSRF guard).
                if sub.full_body_url:
                    full_path = scheduler_client.download_doc(
                        sub.full_body_url, os.path.join(sub_tmp, "full.jpg")
                    )
                    downloaded_paths.append(full_path)
                if sub.nails_url:
                    nails_path = scheduler_client.download_doc(
                        sub.nails_url, os.path.join(sub_tmp, "nails.jpg")
                    )
                    downloaded_paths.append(nails_path)
            elif not dry_run:
                os.makedirs(sub_tmp, exist_ok=True)
                # Resolve photos via the folder route (name+date) — the reliable
                # path. The sheet's open?id= links point at respondent-owned
                # originals the SA can't read, so a folder MISS means the image is
                # genuinely unreachable: do NOT fall back to the dead sheet link
                # (that just 404s). Use the sheet id only when there's no folder
                # index at all (e.g. a future fully-shared setup).
                if folder_index is not None:
                    full_id, nails_id = (None, None)
                    if sub.name and sub.audit_date:
                        full_id, nails_id = folder_index.resolve(sub.name, sub.audit_date)
                else:
                    full_id, nails_id = sub.full_body_file_id, sub.nails_file_id
                if full_id:
                    full_path = drive_client.download_image(full_id, dest_dir=sub_tmp)
                    downloaded_paths.append(full_path)
                if nails_id:
                    nails_path = drive_client.download_image(nails_id, dest_dir=sub_tmp)
                    downloaded_paths.append(nails_path)

            result = Result(
                employee_id=sub.employee_id,
                submission_date=sub.audit_date,
                name=sub.name,
                hub=sub.hub,
                city=sub.city,
                cells={UPLOADED_CELL: "PASS"},  # cell-1 already derived PASS upstream
            )

            unreachable = (not dry_run) and not full_path and not nails_path

            # IMPORTANT (concurrency): NEVER hold a SQLite connection across the vision
            # API call. The scorer runs CONFIG.max_concurrent threads; SQLite writers
            # serialize, so a connection held open through a multi-second GPT-4o call
            # blocks every other thread until busy_timeout blows → "database is locked"
            # and the batch scores nothing (observed 2026-06-29). So: each DB touch opens
            # its OWN short session; the vision call sits BETWEEN sessions, connection-free.
            # `review_events` accumulates (event, detail) tuples to flush in one session
            # after scoring, instead of writing mid-flight while a lock matters.
            review_events: list[tuple[str, str]] = []

            # ── Pre-vision DB work (self-audit hash history + hash upsert) ──────────
            with session(CONFIG.database_path) as conn:
                if unreachable:
                    for cell in VISION_CELLS:
                        result.cells[cell] = "CANNOT_ASSESS"
                        result.reasons[cell] = "photo not reachable in response folders"
                    result.flags.append("IMAGE_UNREACHABLE")
                    review_events.append(("IMAGE_UNREACHABLE", "no folder match for name+date"))

                # Step 4: Self-audit — real images only (skip stubs in dry_run).
                if full_path and nails_path:
                    audit_flags, full_hash, nails_hash = self_audit(
                        conn, sub.employee_id, sub.audit_date, full_path, nails_path
                    )
                    result.flags.extend(audit_flags)
                    upsert_hashes(conn, sub.employee_id, sub.audit_date, full_hash, nails_hash)

            # Step 5: Preflight checks (pure CPU — no DB, no lock).
            vision_cells_to_score = set(VISION_CELLS)
            if full_path:
                preflight_full = preflight(full_path)
                if not preflight_full["ok"]:
                    for cell in ("hair_groomed", "clean_shave", "neat_uf", "uf_ironed", "jewellery"):
                        result.cells[cell] = "CANNOT_ASSESS"
                        result.reasons[cell] = preflight_full["reason"]
                        vision_cells_to_score.discard(cell)
                    review_events.append(("PREFLIGHT_FAIL_FULL", preflight_full["reason"]))
            if nails_path:
                preflight_nails = preflight(nails_path)
                if not preflight_nails["ok"]:
                    result.cells["nail_trimmed"] = "CANNOT_ASSESS"
                    result.reasons["nail_trimmed"] = preflight_nails["reason"]
                    vision_cells_to_score.discard("nail_trimmed")
                    review_events.append(("PREFLIGHT_FAIL_NAILS", preflight_nails["reason"]))

            # Step 6: Vision scoring — NO DB CONNECTION HELD during this network call.
            over_budget = False
            if vision_cells_to_score and not dry_run and full_path and nails_path:
                try:
                    vision_result = vision_checker.score(full_path, nails_path)
                except OverBudget as e:
                    # Daily spend cap hit. Defer (not FAIL — it wasn't assessed). The batch
                    # keeps draining (each subsequent score() also raises instantly).
                    logger.warning("Over daily budget for %s: %s", sub.employee_id, e)
                    for cell in vision_cells_to_score:
                        result.cells[cell] = "CANNOT_ASSESS"
                        result.reasons[cell] = "deferred: daily vision budget reached"
                    result.flags.append("OVER_DAILY_BUDGET")
                    review_events.append(
                        ("OVER_DAILY_BUDGET", "daily vision spend cap reached; deferred"))
                    over_budget = True
                else:
                    try:
                        for cell in VISION_CELLS:
                            if cell in vision_cells_to_score:
                                result.cells[cell] = vision_result.cells.get(cell, "CANNOT_ASSESS")
                                result.reasons[cell] = vision_result.reasons.get(cell, "")
                        result.gender = vision_result.gender
                        result.gender_conf = vision_result.gender_confidence
                        result.remark = vision_result.remark
                        result.vision_calls = vision_result.vision_calls
                        result.cached_tokens = vision_result.cached_tokens
                        result.prompt_tokens = vision_result.prompt_tokens
                        result.completion_tokens = vision_result.completion_tokens
                        if vision_result.pass2_disagreements:
                            result.flags.extend(
                                f"PASS2_DISAGREE_{c}" for c in vision_result.pass2_disagreements
                            )
                            review_events.append((
                                "VISION_PASS2_DISAGREEMENT",
                                f"cells: {', '.join(vision_result.pass2_disagreements)}"))
                    except Exception as e:
                        logger.error("Vision call failed for %s: %s", sub.employee_id, e)
                        for cell in vision_cells_to_score:
                            result.cells[cell] = "CANNOT_ASSESS"
                            result.reasons[cell] = "vision call failed"
                        review_events.append(("VISION_CALL_ERROR", type(e).__name__))
            elif dry_run and vision_cells_to_score:
                for cell in vision_cells_to_score:
                    result.cells[cell] = "PASS"
                    result.reasons[cell] = "dry-run stub"

            # ── Post-vision DB work: flush all review events (+ over-budget result) in
            #    ONE short session. The flags-route event is added here too.
            if result.flags:
                review_events.append(("AUTO_FLAGGED", ", ".join(result.flags)))
            if review_events or over_budget:
                with session(CONFIG.database_path) as conn:
                    if over_budget:
                        upsert_result(conn, result)
                    for event, detail in review_events:
                        add_to_review(conn, sub.employee_id, sub.audit_date, event, detail)
            # Read the photo bytes NOW (in the worker, before the finally-cleanup deletes
            # the /tmp jpgs) so the main-thread PG dual-write can cache them for the review app.
            result.full_bytes = _read_img_bytes(full_path)
            result.nails_bytes = _read_img_bytes(nails_path)
            return result

        except Exception as e:
            logger.error("Processing error for %s: %s", sub.employee_id, e)
            result = Result(
                employee_id=sub.employee_id,
                submission_date=sub.audit_date,
                name=sub.name,
                hub=sub.hub,
                city=sub.city,
                cells={cell: "CANNOT_ASSESS" for cell in ([UPLOADED_CELL] + list(VISION_CELLS))},
                remark="processing error",
            )
            with session(CONFIG.database_path) as conn:
                add_to_review(
                    conn, sub.employee_id, sub.audit_date, "PROCESSING_ERROR", type(e).__name__
                )
            return result
        finally:
            # Step 9: cleanup — delete temp files AND the per-submission subdir
            if drive_client:
                drive_client.cleanup(downloaded_paths)
            try:
                if os.path.isdir(sub_tmp) and not os.listdir(sub_tmp):
                    os.rmdir(sub_tmp)
            except OSError:
                pass

    # Parallel execution
    results = []
    with ThreadPoolExecutor(max_workers=CONFIG.max_concurrent) as executor:
        futures = {executor.submit(process_submission, sub): sub for sub in to_process}

        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            # The source Submission for this result — carries the scheduler's own
            # FieldSpecialist id, which the penalty write-back addresses a person by and
            # which ComplianceResult does not hold.
            src_sub = futures[future]

            # PERSISTENCE — skipped entirely in dry_run. dry_run exercises the full pipeline
            # structure + reports availability counts, but its cells are "dry-run stub" PASS
            # placeholders (vision_calls=0); persisting them writes phantom "scored" rows the
            # idempotency gate then skips, blocking real scoring. (Guarded 2026-07-06 after a
            # dry-run corrupted a day's data across all cities.)
            if not dry_run:
                # Step 7: Upsert result (main thread, own session)
                with session(CONFIG.database_path) as conn:
                    upsert_result(conn, result)

                # Step 7b: dual-write to the review webapp's Postgres (fail-soft no-op unless
                # NETRA_DUAL_WRITE=1 + DSN). One canonical hook — every scored result lands here
                # exactly once. The photo bytes were read in the worker (result.full_bytes /
                # nails_bytes) while the /tmp jpgs still existed — source signed URLs expire ~24h,
                # so eager-caching is the only way the review app can show photos days later.
                try:
                    from web.dual_write import write_submission
                    from netra.cost import exact_usd
                    write_submission(
                        emp_id=result.employee_id, sub_date=result.submission_date,
                        name=result.name, hub=result.hub, city=result.city, gender=result.gender,
                        source=source, overall_status=result.overall_status,
                        percentage=result.percentage, cells=result.cells, reasons=result.reasons,
                        vision_calls=result.vision_calls, cached_tokens=result.cached_tokens,
                        prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
                        # exact GPT-4o cost from this submission's real token usage (was 0.0 —
                        # the bug that made the dashboard read ₹0 despite real spend).
                        cost_usd=exact_usd(result.prompt_tokens, result.completion_tokens,
                                           result.cached_tokens),
                        full_bytes=result.full_bytes, nails_bytes=result.nails_bytes,
                        scheduler_specialist_id=getattr(src_sub, "scheduler_specialist_id", None),
                    )
                except Exception:  # never let dual-write break the batch
                    pass

            # Update summary
            summary["processed"] += 1
            overall = result.overall_status
            if overall == "PASS":
                summary["pass"] += 1
            elif overall == "FAIL":
                summary["fail"] += 1
            elif overall == "CANNOT_ASSESS":
                summary["cannot_assess"] += 1

            summary["total_vision_calls"] += result.vision_calls
            summary["total_cached_tokens"] += result.cached_tokens

            if "RECYCLED_PHOTO" in result.flags:
                summary["recycled"] += 1
            if "STALE_PHOTO" in result.flags:
                summary["stale"] += 1

    # Estimate cost (OpenAI GPT-4o pricing as of 2026-06-17)
    # Cached tokens: $0.015 / 1K at 50% discount = $0.0075 / 1K
    # Rough estimate: cached tokens are ~80% of total input
    estimated_total_input_tokens = summary["total_cached_tokens"] / 0.8 if summary["total_cached_tokens"] > 0 else 0
    cost_estimate = (estimated_total_input_tokens * 0.015 * 0.5) / 1000
    summary["cost_estimate_usd"] = round(cost_estimate, 4)

    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Netra batch audit orchestrator")
    parser.add_argument("--date", type=str, default=None, help="Filter by audit date (YYYY-MM-DD)")
    parser.add_argument("--city", type=str, default=None, help="Filter by city (BLR|MUM|HYD|NCR)")
    parser.add_argument("--dry-run", action="store_true", help="Skip Drive + Vision calls")
    parser.add_argument("--source", choices=("sheet", "api"), default="sheet",
                        help="Input source: sheet (Google Form) or api (scheduler attendance)")
    parser.add_argument("--city-id", type=int, default=None,
                        help="Scheduler numeric city_id (required for --source api, e.g. 1=BLR)")
    parser.add_argument("--all-cities", action="store_true",
                        help="api source: loop every configured city_id (CONFIG.ALL_CITY_IDS)")
    parser.add_argument("--force", action="store_true",
                        help="Re-score even submissions already scored (skip idempotency)")

    args = parser.parse_args()

    if args.all_cities:
        # Loop every known scheduler city_id. Each city is an independent batch; one
        # city's failure (e.g. no submissions) must not abort the rest. Aggregate.
        from netra.config import ALL_CITY_IDS, CITY_ID_TO_NAME
        agg: dict = {"per_city": {}, "processed": 0, "pass": 0, "fail": 0,
                     "cannot_assess": 0, "total_vision_calls": 0, "cost_estimate_usd": 0.0}
        had_error = False
        for cid in ALL_CITY_IDS:
            name = CITY_ID_TO_NAME.get(cid, str(cid))
            s = run_batch(audit_date=args.date, city=None, dry_run=args.dry_run,
                          source="api", city_id=cid, force=args.force)
            agg["per_city"][name] = s
            if "error" in s:
                had_error = True
                continue
            for k in ("processed", "pass", "fail", "cannot_assess", "total_vision_calls"):
                agg[k] += s.get(k, 0)
            agg["cost_estimate_usd"] += s.get("cost_estimate_usd", 0.0)
        print(json.dumps(agg, indent=2))
        sys.exit(1 if had_error else 0)

    summary = run_batch(
        audit_date=args.date, city=args.city, dry_run=args.dry_run,
        source=args.source, city_id=args.city_id, force=args.force,
    )

    print(json.dumps(summary, indent=2))
    sys.exit(0 if "error" not in summary else 1)
