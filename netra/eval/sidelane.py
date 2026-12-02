"""Daily sidelane — every Netra-flagged submission → human-approval Excel.

Safety mechanism (not the eval): Netra NEVER auto-penalizes. After each daily
scan, any submission where Netra found >=1 grooming violation (any cell FAIL) is
sidelined into an Excel sheet — date, FieldSpecialist name + id, the failed cells, and
links to the two grooming photos — so a human auditor reviews and APPROVES before
the penalty becomes real (write-back). One row per flagged FieldSpecialist per day.

Runs daily alongside the scan (systemd timer). Idempotent: re-running for a date
regenerates the same sheet.

    .venv/bin/python -m netra.sidelane --date 2026-06-23 [--out approvals_2026-06-23.xlsx]

Exit 0 always (a clean day with no flags writes an empty-but-valid sheet).
"""
from __future__ import annotations

import argparse
import json
import sys

from netra.config import CONFIG, CELL_LABELS, VISION_CELLS
from netra.database import connect
# reuse the hardened XLSX primitives (formula-injection defuse + safe links)
from netra.eval.eval_report import _defuse


# Cells a human can act on as a grooming penalty (uploaded is attendance-derived).
_PENALTY_CELLS = list(VISION_CELLS)


def _cell_label(key: str) -> str:
    return CELL_LABELS.get(key, key) if isinstance(CELL_LABELS, dict) else key


def flagged_rows(db_path: str, date: str) -> list[dict]:
    """Submissions for `date` where Netra marked >=1 cell FAIL → approval rows."""
    rows = []
    with connect(db_path) as conn:
        recs = conn.execute(
            "SELECT employee_id, name, hub, city, cells_json, reasons_json, "
            "full_body_url, nails_url, overall_status "
            "FROM compliance_results WHERE submission_date=?",
            (date,),
        ).fetchall() if _has_url_cols(conn) else conn.execute(
            "SELECT employee_id, name, hub, city, cells_json, reasons_json, overall_status "
            "FROM compliance_results WHERE submission_date=?",
            (date,),
        ).fetchall()
    for r in recs:
        cells = json.loads(r["cells_json"]) if r["cells_json"] else {}
        failed = [c for c in _PENALTY_CELLS if cells.get(c) == "FAIL"]
        if not failed:
            continue
        reasons = json.loads(r["reasons_json"]) if r["reasons_json"] else {}
        rows.append({
            "date": date,
            "employee_id": r["employee_id"],
            "name": r["name"],
            "hub": r["hub"],
            "city": r["city"],
            "failed_cells": failed,
            "penalties": ", ".join(_cell_label(c) for c in failed),
            "reasons": "; ".join(f"{_cell_label(c)}: {reasons.get(c,'')}" for c in failed),
            "full_url": (r["full_body_url"] if "full_body_url" in r.keys() else "") or "",
            "nails_url": (r["nails_url"] if "nails_url" in r.keys() else "") or "",
        })
    return rows


def _has_url_cols(conn) -> bool:
    cols = {c[1] for c in conn.execute("PRAGMA table_info(compliance_results)").fetchall()}
    return "full_body_url" in cols and "nails_url" in cols


def day_summary(db_path: str, date: str) -> dict:
    """Audit coverage for the day: total scored, per-city counts, status + flag
    breakdown. Answers 'how many audits done + how many FieldSpecialist per city'."""
    with connect(db_path) as conn:
        recs = conn.execute(
            "SELECT city, overall_status FROM compliance_results WHERE submission_date=?",
            (date,),
        ).fetchall()
    from collections import Counter
    per_city = Counter()
    per_status = Counter()
    per_city_flagged = Counter()  # cities with >=1 FAIL
    for r in recs:
        city = r["city"] or "—"
        per_city[city] += 1
        per_status[r["overall_status"]] += 1
    # flagged-per-city needs the cell data
    with connect(db_path) as conn:
        frecs = conn.execute(
            "SELECT city, cells_json FROM compliance_results WHERE submission_date=?",
            (date,),
        ).fetchall()
    for r in frecs:
        cells = json.loads(r["cells_json"]) if r["cells_json"] else {}
        if any(cells.get(c) == "FAIL" for c in _PENALTY_CELLS):
            per_city_flagged[r["city"] or "—"] += 1
    return {
        "date": date,
        "total_audited": len(recs),
        "per_city": dict(per_city),
        "per_city_flagged": dict(per_city_flagged),
        "by_status": dict(per_status),
    }


def write_approval_xlsx(rows: list[dict], date: str, path: str, summary: dict | None = None) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    wb = Workbook()

    # ---- Summary sheet first (total audits + per-city coverage) ----
    if summary is not None:
        sm = wb.active
        sm.title = "Summary"
        hf = PatternFill("solid", fgColor="1F2937"); hfont = Font(color="FFFFFF", bold=True)
        sm.append([f"Netra Grooming Audit — {date}"])
        sm["A1"].font = Font(bold=True, size=14)
        sm.append([])
        sm.append(["Total FieldSpecialist audited", summary["total_audited"]])
        sm.append(["Flagged (≥1 violation, sidelined for approval)", len(rows)])
        sm.append([])
        sm.append(["By status:"])
        for st, n in sorted(summary["by_status"].items()):
            sm.append(["  " + st, n])
        sm.append([])
        hdr = ["City", "Audited", "Flagged"]
        sm.append(hdr)
        hr = sm.max_row
        for i in range(1, len(hdr) + 1):
            c = sm.cell(row=hr, column=i); c.fill = hf; c.font = hfont
        for city in sorted(summary["per_city"]):
            sm.append([city, summary["per_city"][city], summary["per_city_flagged"].get(city, 0)])
        sm.column_dimensions["A"].width = 44
        sm.column_dimensions["B"].width = 12
        sm.column_dimensions["C"].width = 12
        ws = wb.create_sheet(f"Approvals {date}")
    else:
        ws = wb.active
        ws.title = f"Approvals {date}"
    hdr_fill = PatternFill("solid", fgColor="1F2937")
    hdr_font = Font(color="FFFFFF", bold=True)
    link_font = Font(color="2563EB", underline="single")

    cols = ["Date", "specialist Name", "Emp ID", "Hub", "City",
            "Netra-flagged penalties", "Why (Netra reason)",
            "Full-body photo", "Nails photo", "Approve? (Y/N)", "Auditor remarks"]
    ws.append(cols)
    for i in range(1, len(cols) + 1):
        c = ws.cell(row=1, column=i)
        c.fill = hdr_fill; c.font = hdr_font
        c.alignment = Alignment(horizontal="center", wrap_text=True)

    def _link(u):
        s = str(u or "")
        return s if (s.startswith("https://") or s.startswith("http://")) else None

    for row in rows:
        ws.append([
            _defuse(row["date"]), _defuse(row["name"]), _defuse(row["employee_id"]),
            _defuse(row["hub"]), _defuse(row["city"]),
            _defuse(row["penalties"]), _defuse(row["reasons"]),
            "Full photo", "Nails photo", "", "",
        ])
        rn = ws.max_row
        fl = _link(row["full_url"])
        if fl:
            fc = ws.cell(row=rn, column=8); fc.hyperlink = fl; fc.font = link_font
        nl = _link(row["nails_url"])
        if nl:
            nc = ws.cell(row=rn, column=9); nc.hyperlink = nl; nc.font = link_font

    widths = [12, 22, 10, 14, 10, 26, 34, 14, 14, 14, 26]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    if not rows:  # clean day — still a valid sheet, says so
        ws.append(["—", "No FieldSpecialist flagged by Netra for this date.", "", "", "", "", "", "", "", "", ""])

    wb.save(path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Daily Netra-flagged → human-approval Excel")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--out", default=None, help="output xlsx path")
    args = ap.parse_args()
    out = args.out or f"approvals_{args.date}.xlsx"

    rows = flagged_rows(CONFIG.database_path, args.date)
    summary = day_summary(CONFIG.database_path, args.date)
    write_approval_xlsx(rows, args.date, out, summary=summary)
    print(f"sidelane {args.date}: {summary['total_audited']} audited "
          f"({summary['per_city']}), {len(rows)} flagged → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
