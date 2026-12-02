"""Legacy calibration only; versioned appearance accuracy lives in audit_reporting.

Reads the day's legacy reviewed cells +
sampler buckets from Postgres, computes the metrics (web.sampling.daily_calibration),
and upserts one netra.daily_calibration row. Run at day close (systemd timer on VPS):
  NETRA_DATABASE_URL=... python -m web.calibrate [YYYY-MM-DD]
"""
from __future__ import annotations

import sys

from web.sampling import daily_calibration
from web.audit_review import BLIND_REVIEW


def run(cal_date: str | None = None) -> dict:
    from web.db import conn, fetchone
    with conn() as c:
        if cal_date is None:
            cal_date = c.execute("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date AS d").fetchone()["d"]
        # per-cell rows reviewed on this assigned_date: bucket + netra + reviewer + (human if historical)
        rows = c.execute(
            """SELECT ri.bucket, rvc.cell,
                      cr.verdict      AS netra,
                      rvc.verdict     AS reviewer,
                      hs.verdict      AS human
               FROM netra.review_item ri
               JOIN netra.review r        ON r.review_item_id = ri.id
               JOIN netra.review_cell rvc ON rvc.review_id = r.id
               JOIN netra.submission s    ON s.id = ri.submission_id
               LEFT JOIN netra.cell_result cr ON cr.submission_id = s.id AND cr.cell = rvc.cell
               LEFT JOIN netra.human_score hs ON hs.emp_id = s.emp_id AND hs.sub_date = s.sub_date AND hs.cell = rvc.cell
               WHERE ri.assigned_date = %s AND ri.status = 'reviewed' AND r.review_mode = %s
                 AND r.rubric_version IS NULL""",
            (cal_date, BLIND_REVIEW)).fetchall()
        reviewed = [{"bucket": r["bucket"], "cell": r["cell"], "netra": r["netra"],
                     "reviewer": r["reviewer"], "human": r["human"]} for r in rows]
        vol = (fetchone("SELECT count(*) AS n FROM netra.submission WHERE sub_date=%s", (cal_date,)) or {"n": 0})["n"]
        cost = (fetchone("SELECT coalesce(sum(cost_usd),0) AS c FROM netra.submission WHERE sub_date=%s", (cal_date,)) or {"c": 0})["c"]
        m = daily_calibration(reviewed)
        cost_usd = float(cost)
        c.execute(
            """INSERT INTO netra.daily_calibration
               (cal_date, volume, sidelane_count, reviewed_count, agreement_pct,
                sidelane_agreement, false_negative_pct, drift_pct, cost_usd, cost_inr)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (cal_date) DO UPDATE SET
                 volume=EXCLUDED.volume, sidelane_count=EXCLUDED.sidelane_count,
                 reviewed_count=EXCLUDED.reviewed_count, agreement_pct=EXCLUDED.agreement_pct,
                 sidelane_agreement=EXCLUDED.sidelane_agreement,
                 false_negative_pct=EXCLUDED.false_negative_pct, drift_pct=EXCLUDED.drift_pct,
                 cost_usd=EXCLUDED.cost_usd, cost_inr=EXCLUDED.cost_inr, computed_at=now()""",
            (cal_date, vol, m["sidelane_count"], m["reviewed_count"], m["agreement_pct"],
             m["sidelane_agreement"], m["false_negative_pct"], m["drift_pct"], cost_usd, cost_usd * 100))
    return {"cal_date": str(cal_date), "volume": vol, **m, "cost_inr": cost_usd * 100}


if __name__ == "__main__":
    print(run(sys.argv[1] if len(sys.argv) > 1 else None))
