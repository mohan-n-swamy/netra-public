"""G-guard: --dry-run must NOT persist any scored rows.

A dry-run writes "dry-run stub" PASS cells (vision_calls=0). On 2026-07-06 an
unguarded dry-run persisted 592 phantom "scored" rows across all cities; the
idempotency gate then skipped them, blocking the real scoring. This test locks
the guard: during a dry_run batch, upsert_result / dual-write are NEVER called.
"""
from unittest import mock


def test_dry_run_never_calls_upsert():
    """dry_run must exercise the pipeline but call NO persistence primitive."""
    from netra import scheduler
    from netra.config import Submission

    subs = [
        Submission(employee_id="9001", name="T One", hub="H", city="MUM",
                   audit_date="2026-07-06", full_body_url="x", nails_url="y", uploaded_ok=True),
        Submission(employee_id="9002", name="T Two", hub="H", city="MUM",
                   audit_date="2026-07-06", full_body_url="x", nails_url="y", uploaded_ok=True),
    ]

    with mock.patch.object(scheduler, "SchedulerClient") as SC, \
         mock.patch.object(scheduler, "TokenStore") as TS, \
         mock.patch.object(scheduler, "upsert_result") as up, \
         mock.patch("web.dual_write.write_submission") as dw:
        TS.return_value.get_token.return_value = "faketoken"
        SC.return_value.fetch_attendance.return_value = subs
        summary = scheduler.run_batch(
            audit_date="2026-07-06", city=None, dry_run=True, source="api", city_id=7,
        )

    # The load-bearing assertions: dry_run persisted NOTHING.
    assert up.call_count == 0, f"dry_run called upsert_result {up.call_count}× (phantom-row bug)"
    assert dw.call_count == 0, f"dry_run called dual-write {dw.call_count}× (phantom-row bug)"
    assert "error" not in summary, summary


if __name__ == "__main__":
    test_dry_run_never_calls_upsert()
    print("dry-run-no-persist G-guard OK")
