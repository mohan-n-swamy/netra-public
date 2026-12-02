"""Daily LLM-spend circuit breaker — atomic reserve-then-spend on SQLite.

THE GUARANTEE: paid GPT-4o Vision calls stop at a configured per-IST-day cap.
Even if the trigger token leaks, a cron crash-loops, or someone fat-fingers a
10,000-submission backfill — spend halts at the cap, automatically, no human in
the loop. This is a mechanism (it physically refuses the call), not a hope.

Design (adversarially hardened, 2026-06-24 — see docs/spend-breaker-spec.md):
  - One daily_budget row per IST calendar day. remaining_calls / remaining_usd
    are decremented BEFORE each paid call (reserve-then-spend).
  - The reserve critical section runs under `BEGIN IMMEDIATE` → an exclusive
    write lock serializes the 8 ThreadPool workers, so each reads the counter
    AFTER all prior reservations commit. No snapshot-isolation lost-update race.
  - Worst-case overshoot is bounded to ONE call: a reservation that commits then
    crashes before the call is the only leak, and reserve_refund() returns it.
  - Survives restart: the counter is in SQLite (WAL), not memory. A crash-loop
    cannot reset it to zero.
  - Day boundary: today's IST date string is the PK; a new day auto-initializes
    a fresh row. No cron needed.
  - Fail-CLOSED: any breaker error → OverBudget-equivalent (stop spending). The
    caller routes the submission to the review queue, never silently skips.

Cap is configured by env (config.py): DAILY_VISION_CALL_CAP and/or
DAILY_VISION_SPEND_CAP_USD. Both unset → breaker is a no-op (unbounded; the
explicit opt-out for dev/backtest).
"""
from __future__ import annotations

import logging
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("netra.spend_quota")

# India Standard Time — the business + the systemd timer run IST, so the daily
# window is an IST calendar day.
_IST = timezone(timedelta(hours=5, minutes=30))


class OverBudget(Exception):
    """The daily cap is exhausted — this call must not be made."""


def today_ist() -> str:
    """Today's date in IST as YYYY-MM-DD (the daily_budget primary key)."""
    return datetime.now(_IST).strftime("%Y-%m-%d")


SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_budget (
    date              TEXT PRIMARY KEY,          -- YYYY-MM-DD IST
    limit_calls       INTEGER,                   -- NULL = no call cap
    limit_usd         REAL,                      -- NULL = no $ cap
    remaining_calls   INTEGER NOT NULL DEFAULT 0,
    remaining_usd     REAL    NOT NULL DEFAULT 0.0,
    capped_at         TEXT,                      -- ISO ts when first exhausted
    reset_at          TEXT NOT NULL,
    updated_at        TEXT DEFAULT (datetime('now'))
);
"""


def init_budget_table(db_path: str) -> None:
    """Create the daily_budget table if absent. Idempotent."""
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


@dataclass
class SpendBreaker:
    """Per-batch spend gate. One instance shared by the VisionChecker.

    Thread-safe: each call opens its OWN sqlite connection (connections are not
    threadsafe) and serializes the reserve via BEGIN IMMEDIATE.
    """

    db_path: str
    limit_calls: int | None
    limit_usd: float | None
    default_call_cost: float = 0.02

    @property
    def enabled(self) -> bool:
        return self.limit_calls is not None or self.limit_usd is not None

    # -- reserve ------------------------------------------------------------ #
    def reserve(self, *, cost_usd: float | None = None) -> str:
        """Reserve one call's budget BEFORE making it. Raises OverBudget if the
        cap is (or would be) exhausted, or on ANY breaker error (fail-closed).
        Return the reserved IST day so settlement cannot cross to another row.
        """
        if not self.enabled:
            return today_ist()  # explicit opt-out — unbounded; no row is written

        cost = self.default_call_cost if cost_usd is None else cost_usd
        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=30)
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("BEGIN IMMEDIATE")  # exclusive write lock — serializes threads
            day = today_ist()
            row = conn.execute(
                "SELECT remaining_calls, remaining_usd, capped_at "
                "FROM daily_budget WHERE date=?",
                (day,),
            ).fetchone()

            if row is None:
                # First call of the IST day → initialize a fresh budget row.
                conn.execute(
                    "INSERT INTO daily_budget "
                    "(date, limit_calls, limit_usd, remaining_calls, remaining_usd, reset_at) "
                    "VALUES (?,?,?,?,?,datetime('now'))",
                    (day, self.limit_calls, self.limit_usd,
                     self.limit_calls if self.limit_calls is not None else 0,
                     self.limit_usd if self.limit_usd is not None else 0.0),
                )
                rem_calls = self.limit_calls if self.limit_calls is not None else 0
                rem_usd = self.limit_usd if self.limit_usd is not None else 0.0
                capped_at = None
            else:
                rem_calls, rem_usd, capped_at = row

            if capped_at is not None:
                conn.execute("ROLLBACK")
                raise OverBudget(f"daily cap exhausted (capped at {capped_at} IST)")

            new_calls = rem_calls - 1 if self.limit_calls is not None else rem_calls
            new_usd = rem_usd - cost if self.limit_usd is not None else rem_usd

            if (self.limit_calls is not None and new_calls < 0) or (
                self.limit_usd is not None and new_usd < 0.0
            ):
                # This call would breach the cap — mark capped, refuse.
                conn.execute(
                    "UPDATE daily_budget SET capped_at=datetime('now'), updated_at=datetime('now') "
                    "WHERE date=?",
                    (day,),
                )
                conn.commit()
                raise OverBudget(
                    f"daily cap reached: {rem_calls} calls / ${rem_usd:.2f} left, "
                    f"call costs 1 / ${cost:.3f}"
                )

            # Reserve: commit the decrement BEFORE the call returns to the caller.
            conn.execute(
                "UPDATE daily_budget SET remaining_calls=?, remaining_usd=?, "
                "updated_at=datetime('now') WHERE date=?",
                (new_calls, new_usd, day),
            )
            conn.commit()
            return day
        except OverBudget:
            raise
        except Exception as e:
            # Fail-CLOSED: a breaker that can't read its state must STOP spending.
            if conn is not None:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            logger.error("spend breaker error (fail-closed → refusing call): %s", e)
            raise OverBudget(f"breaker error (fail-closed): {e}") from e
        finally:
            if conn is not None:
                conn.close()

    # -- refund ------------------------------------------------------------- #
    def settle(self, *, reserved_cost_usd: float, actual_cost_usd: float,
               day: str | None = None) -> None:
        """Adjust a paid reservation to known usage without returning its call slot.

        Unknown usage must keep its reservation. Pass the reservation's IST day
        when a request crosses midnight. Settlement failure stops further calls.
        """
        if not all(math.isfinite(v) and v >= 0 for v in (reserved_cost_usd, actual_cost_usd)):
            raise ValueError("Settlement costs must be finite and nonnegative")
        if not self.enabled or self.limit_usd is None:
            return
        reservation_day = day or today_ist()
        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=30)
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT remaining_usd FROM daily_budget WHERE date=?",
                               (reservation_day,)).fetchone()
            if row is None:
                raise OverBudget("No reservation day to settle")
            remaining = row[0] + reserved_cost_usd - actual_cost_usd
            conn.execute("UPDATE daily_budget SET remaining_usd=?, "
                         "capped_at=CASE WHEN ? < 0 THEN datetime('now') ELSE capped_at END, "
                         "updated_at=datetime('now') WHERE date=?",
                         (remaining, remaining, reservation_day))
            conn.commit()
        except Exception as exc:
            if conn is not None:
                conn.rollback()
            raise OverBudget("Budget settlement failed; stop further calls") from exc
        finally:
            if conn is not None:
                conn.close()

    def refund(self, *, cost_usd: float | None = None) -> None:
        """Return a reservation when the paid call did NOT happen (exception
        before/at the API call). Best-effort; never raises into the caller —
        an un-refunded reservation only makes the cap slightly stricter, which
        is the safe direction."""
        if not self.enabled:
            return
        cost = self.default_call_cost if cost_usd is None else cost_usd
        day = today_ist()
        conn = sqlite3.connect(self.db_path, timeout=30)
        try:
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT remaining_calls, remaining_usd FROM daily_budget WHERE date=?",
                (day,),
            ).fetchone()
            if row is not None:
                rem_calls, rem_usd = row
                conn.execute(
                    "UPDATE daily_budget SET "
                    "remaining_calls = remaining_calls + ?, "
                    "remaining_usd = remaining_usd + ?, "
                    # a refund means we're below the cap again → clear capped flag
                    "capped_at = NULL, updated_at=datetime('now') WHERE date=?",
                    (1 if self.limit_calls is not None else 0,
                     cost if self.limit_usd is not None else 0.0, day),
                )
            conn.commit()
        except Exception as e:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            logger.warning("spend breaker refund failed (non-fatal): %s", e)
        finally:
            conn.close()

    # -- status ------------------------------------------------------------- #
    def status(self) -> dict:
        """Non-raising snapshot for the dashboard."""
        day = today_ist()
        try:
            conn = sqlite3.connect(self.db_path, timeout=30)
            try:
                row = conn.execute(
                    "SELECT limit_calls, limit_usd, remaining_calls, remaining_usd, capped_at "
                    "FROM daily_budget WHERE date=?",
                    (day,),
                ).fetchone()
            finally:
                conn.close()
        except Exception as e:
            return {"date": day, "enabled": self.enabled, "error": str(e)}
        if row is None:
            return {
                "date": day, "enabled": self.enabled, "initialized": False,
                "limit_calls": self.limit_calls, "limit_usd": self.limit_usd,
            }
        lc, lu, rc, ru, capped = row
        return {
            "date": day, "enabled": self.enabled, "initialized": True,
            "limit_calls": lc, "limit_usd": lu,
            "remaining_calls": rc, "remaining_usd": round(ru, 4),
            "capped": capped is not None, "capped_at": capped,
        }


if __name__ == "__main__":  # runnable check — reserve/refund/cap/restart
    import tempfile

    d = tempfile.mkdtemp()
    db = f"{d}/q.db"
    init_budget_table(db)

    # no-cap = no-op
    nb = SpendBreaker(db, limit_calls=None, limit_usd=None)
    nb.reserve()  # must not raise
    assert not nb.enabled

    # 3-call cap: 3 reserves OK, 4th refused
    b = SpendBreaker(db, limit_calls=3, limit_usd=None)
    for _ in range(3):
        b.reserve()
    try:
        b.reserve()
        raise SystemExit("FAIL: 4th call not capped")
    except OverBudget:
        pass
    assert b.status()["capped"], "FAIL: not marked capped"

    # restart-safety: new instance, same db → still capped (counter persisted)
    b2 = SpendBreaker(db, limit_calls=3, limit_usd=None)
    try:
        b2.reserve()
        raise SystemExit("FAIL: cap reset after 'restart'")
    except OverBudget:
        pass

    # refund returns a slot + clears cap
    b2.refund()
    b2.reserve()  # must succeed now
    print("OK spend_quota: noop · cap-at-3 · restart-persists · refund-restores all pass")
