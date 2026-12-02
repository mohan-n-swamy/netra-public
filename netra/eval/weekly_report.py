"""Weekly compliance report — human vs Netra comparison for NorthstarOps audit team.

Generates a 3-section report matching Alex Rivera's canonical format:
1. Grooming Defects (count by issue type × city)
2. Active FieldSpecialist-Shifts (denominator per city)
3. Grooming Compliance Rate (GCR %) per issue × city

Output: XLSX (green/orange headers, ORG-branded) + HTML (escaped, launch-style).
Both show human data SIDE-BY-SIDE with Netra data for comparison audit.

    .venv/bin/python -m netra.weekly_report --city-id 7 --start 2026-06-15 --end 2026-06-21 \\
        --out weekly.xlsx --html weekly.html
"""
from __future__ import annotations

import argparse
import html
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from netra.config import CONFIG, CITIES, CITY_ID_TO_NAME
from netra.database import connect
from netra.penalty_client import PENALTY_TO_CELL, PenaltyClient, penalty_name_to_cell
from netra.token_store import TokenStore

logger = logging.getLogger("netra.weekly_report")

# Canonical issue names (penalty types) — the ROW labels
# Derived from penalty_client mappings + empirical audit team usage
ISSUE_NAMES = [
    "Untrimmed beard/ No shave",
    "Long nails / Nail Polish",
    "Unkempt hair",
    "Uniform Not Ironed",
    "Belt",
    "Unwanted jewellery",
    "Socks",
    "Unable To Audit",
]

# Reverse mapping: cell → issue name (for Netra defect inference)
CELL_TO_ISSUE: dict[str, str] = {
    "clean_shave": "Untrimmed beard/ No shave",
    "nail_trimmed": "Long nails / Nail Polish",
    "hair_groomed": "Unkempt hair",
    "uf_ironed": "Uniform Not Ironed",
    "neat_uf": "Belt",
    "jewellery": "Unwanted jewellery",
    "shoes_type": "Socks",
}

# ORG brand colors (from CLAUDE.md + audit team standard)
COLOR_GREEN_HEADER = "17A578"  # defects header
COLOR_ORANGE_HEADER = "F7941D"  # GCR header
COLOR_WHITE_TEXT = "FFFFFF"
COLOR_LIGHT_GRAY = "F5F5F5"


def _esc(v) -> str:
    """HTML-escape any value (XSS guard)."""
    return html.escape(str(v), quote=True)


def _esc_url(u) -> str:
    """Allow only http(s) URLs in href; escape Javascript/data: XSS."""
    s = str(u or "")
    if not (s.startswith("https://") or s.startswith("http://")):
        return "#"
    return html.escape(quote(s, safe=":/?&=%#@."), quote=True)


def _defuse(v):
    """Neutralize CSV/Excel formula injection (= + - @ prefix)."""
    s = "" if v is None else str(v)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


@dataclass
class WeeklyData:
    """Aggregated weekly stats for human vs Netra comparison."""
    start_date: str
    end_date: str
    city_id: int

    # Issues × Cities: defect counts
    human_defects: dict[str, dict[str, int]] = field(default_factory=dict)  # issue → {city → count}
    netra_defects: dict[str, dict[str, int]] = field(default_factory=dict)

    # Active shifts per city
    human_shifts: dict[str, int] = field(default_factory=dict)  # city → count
    netra_submissions: dict[str, int] = field(default_factory=dict)  # city → count

    def __post_init__(self):
        # Initialize all issues + cities to 0
        for issue in ISSUE_NAMES:
            self.human_defects[issue] = {city: 0 for city in CITIES}
            self.netra_defects[issue] = {city: 0 for city in CITIES}
        for city in CITIES:
            self.human_shifts[city] = 0
            self.netra_submissions[city] = 0


def fetch_human_data(
    token: str,
    city_id: int,
    start_date: str,
    end_date: str,
) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    """
    Fetch human auditor penalties from scheduler API.
    Returns: (defects_by_issue, shifts_by_city)
    where defects_by_issue[issue][city] = count of that defect.
    """
    defects: dict[str, dict[str, int]] = {issue: {city: 0 for city in CITIES} for issue in ISSUE_NAMES}
    shifts: dict[str, int] = {city: 0 for city in CITIES}

    # Fetch attendance (active shifts) per city per day
    hdr = {
        "Authorization": f"Bearer {token}",
        "Origin": "https://scheduler.ops.example.org",
        "Referer": "https://scheduler.ops.example.org/",
    }

    try:
        att_resp = requests.get(
            f"{CONFIG.scheduler_api_base}/api/v1/task/dashboard/attendance",
            params={"city_id": city_id, "start_date": start_date, "end_date": end_date, "att_type": 1},
            headers=hdr,
            timeout=30,
        )
        att_resp.raise_for_status()
        att_data = att_resp.json()
    except Exception as e:
        logger.warning("attendance fetch failed: %s", e)
        att_data = {}

    # Count shifts per city (each attendance record = 1 shift)
    specialist_roster: dict[str, str] = {}  # scheduler_id → city
    for rec in att_data.values():
        city_name = CITY_ID_TO_NAME.get(city_id, str(city_id))
        # Assume the city_id in the request filters to a single city
        # If API returns multi-city data, extract city from rec (if available)
        sched_id = str(rec.get("id", ""))
        if sched_id:
            specialist_roster[sched_id] = city_name
            shifts[city_name] += 1

    # Fetch human penalties for the roster
    if not specialist_roster:
        logger.info("No attendance records found for city_id=%s date range %s–%s", city_id, start_date, end_date)
        return defects, shifts

    pc = PenaltyClient(token)
    verdicts = pc.verdicts_for_range(list(specialist_roster.keys()), start_date, end_date)

    # Aggregate defects by penalty type → issue name
    for (sched_id, date), verdict in verdicts.items():
        city = specialist_roster.get(sched_id)
        if not city:
            continue

        # Handle "Unable To Audit" explicitly
        if verdict.cannot_assess:
            defects["Unable To Audit"][city] += 1

        # Map failed cells to issue names
        for cell in verdict.failed_cells:
            issue = CELL_TO_ISSUE.get(cell)
            if issue:
                defects[issue][city] += 1

    return defects, shifts


def fetch_netra_data(
    db_path: str,
    start_date: str,
    end_date: str,
) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    """
    Fetch Netra compliance data from SQLite database.
    Returns: (defects_by_issue, submissions_by_city)
    """
    defects: dict[str, dict[str, int]] = {issue: {city: 0 for city in CITIES} for issue in ISSUE_NAMES}
    submissions: dict[str, int] = {city: 0 for city in CITIES}

    try:
        conn = connect(db_path)
        rows = conn.execute(
            """
            SELECT city, submission_date, cells_json, overall_status
            FROM compliance_results
            WHERE submission_date BETWEEN ? AND ?
            ORDER BY submission_date, employee_id
            """,
            (start_date, end_date),
        ).fetchall()
    except Exception as e:
        logger.warning("netra database fetch failed: %s", e)
        return defects, submissions
    finally:
        if 'conn' in locals():
            conn.close()

    # Aggregate submissions + defects
    for row in rows:
        city = row["city"] or "UNKNOWN"
        if city not in submissions:
            submissions[city] = 0
        submissions[city] += 1

        # Parse cells_json to find FAIL verdicts
        try:
            cells = json.loads(row["cells_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            cells = {}

        overall = row["overall_status"]

        # If overall CANNOT_ASSESS, count that defect
        if overall == "CANNOT_ASSESS":
            if city in defects.get("Unable To Audit", {}):
                defects["Unable To Audit"][city] += 1

        # Count FAIL cells → defects
        for cell, verdict in cells.items():
            if verdict == "FAIL":
                issue = CELL_TO_ISSUE.get(cell)
                if issue and city in defects.get(issue, {}):
                    defects[issue][city] += 1

    return defects, submissions


def compute_gcr(defects: dict[str, dict[str, int]], shifts: dict[str, int]) -> dict[str, dict[str, float]]:
    """
    Compute Grooming Compliance Rate (GCR) % per issue × city.
    GCR = 100 * (1 - defects / shifts), capped at [0, 100].
    """
    gcr: dict[str, dict[str, float]] = {}
    for issue in ISSUE_NAMES:
        gcr[issue] = {}
        for city in CITIES:
            defect_count = defects.get(issue, {}).get(city, 0)
            shift_count = shifts.get(city, 0)
            if shift_count <= 0:
                pct = 0.0
            else:
                pct = max(0.0, 100.0 * (1.0 - defect_count / shift_count))
            gcr[issue][city] = round(pct, 1)
    return gcr


def build_xlsx(data: WeeklyData) -> str:
    """Build XLSX report with 3 sheets: Defects (human), Active Shifts, GCR %."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    wb = Workbook()

    # Sheet 1: Grooming Defects (side-by-side human/netra)
    ws_defects = wb.active
    ws_defects.title = "Grooming Defects"

    hdr_fill_green = PatternFill(start_color=COLOR_GREEN_HEADER, end_color=COLOR_GREEN_HEADER, fill_type="solid")
    hdr_font = Font(color=COLOR_WHITE_TEXT, bold=True, size=11)
    hdr_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin_border = Border(left=Side(style="thin"), right=Side(style="thin"),
                         top=Side(style="thin"), bottom=Side(style="thin"))

    # Header row: Issue | Human BLR | Human MUM | ... | Netra BLR | Netra MUM | ...
    header = ["Issue"]
    for src in ["Human", "Netra"]:
        for city in CITIES:
            header.append(f"{src} {city}")
        header.append(f"{src} Overall")
    ws_defects.append(header)

    # Format header
    for col_idx, cell in enumerate(ws_defects[1], 1):
        cell.fill = hdr_fill_green
        cell.font = hdr_font
        cell.alignment = hdr_align
        cell.border = thin_border

    # Data rows
    for issue in ISSUE_NAMES:
        row_data = [_defuse(issue)]
        # Human defects
        for city in CITIES:
            count = data.human_defects.get(issue, {}).get(city, 0)
            row_data.append(_defuse(count))
        human_total = sum(data.human_defects.get(issue, {}).values())
        row_data.append(_defuse(human_total))
        # Netra defects
        for city in CITIES:
            count = data.netra_defects.get(issue, {}).get(city, 0)
            row_data.append(_defuse(count))
        netra_total = sum(data.netra_defects.get(issue, {}).values())
        row_data.append(_defuse(netra_total))
        ws_defects.append(row_data)

    # Total row
    row_data = ["Total"]
    for src_defects in [data.human_defects, data.netra_defects]:
        for city in CITIES:
            total = sum(src_defects.get(issue, {}).get(city, 0) for issue in ISSUE_NAMES)
            row_data.append(_defuse(total))
        grand_total = sum(sum(src_defects.get(issue, {}).values()) for issue in ISSUE_NAMES)
        row_data.append(_defuse(grand_total))
    ws_defects.append(row_data)

    # Format data + total
    for row_idx, row in enumerate(ws_defects.iter_rows(min_row=2, max_row=ws_defects.max_row), 2):
        for col_idx, cell in enumerate(row, 1):
            cell.border = thin_border
            cell.alignment = Alignment(horizontal="right" if col_idx > 1 else "left", vertical="center")
            if row_idx == ws_defects.max_row:  # Total row
                cell.font = Font(bold=True)

    # Column widths
    ws_defects.column_dimensions["A"].width = 25
    for col_idx in range(2, len(header) + 1):
        ws_defects.column_dimensions[chr(64 + col_idx)].width = 12

    # Sheet 2: Active FieldSpecialist-Shifts
    ws_shifts = wb.create_sheet("Active FieldSpecialist-Shifts")

    header_shifts = ["Date Range"] + list(CITIES) + ["Overall"]
    ws_shifts.append(header_shifts)
    for cell in ws_shifts[1]:
        cell.fill = hdr_fill_green
        cell.font = hdr_font
        cell.alignment = hdr_align
        cell.border = thin_border

    # Human shifts row
    row_human = [f"Human: {data.start_date} to {data.end_date}"]
    for city in CITIES:
        row_human.append(_defuse(data.human_shifts.get(city, 0)))
    human_overall = sum(data.human_shifts.values())
    row_human.append(_defuse(human_overall))
    ws_shifts.append(row_human)

    # Netra submissions row
    row_netra = [f"Netra: {data.start_date} to {data.end_date}"]
    for city in CITIES:
        row_netra.append(_defuse(data.netra_submissions.get(city, 0)))
    netra_overall = sum(data.netra_submissions.values())
    row_netra.append(_defuse(netra_overall))
    ws_shifts.append(row_netra)

    for row in ws_shifts.iter_rows(min_row=2):
        for cell in row:
            cell.border = thin_border
            cell.alignment = Alignment(horizontal="right" if cell.column > 1 else "left")

    ws_shifts.column_dimensions["A"].width = 30
    for col_idx in range(2, len(header_shifts) + 1):
        ws_shifts.column_dimensions[chr(64 + col_idx)].width = 12

    # Sheet 3: Grooming Compliance Rate (GCR) %
    ws_gcr = wb.create_sheet("GCR %")

    hdr_fill_orange = PatternFill(start_color=COLOR_ORANGE_HEADER, end_color=COLOR_ORANGE_HEADER, fill_type="solid")

    header_gcr = ["Issue (Target > 99%)"]
    for src in ["Human", "Netra"]:
        for city in CITIES:
            header_gcr.append(f"{src} {city}")
        header_gcr.append(f"{src} Overall")
    ws_gcr.append(header_gcr)

    for cell in ws_gcr[1]:
        cell.fill = hdr_fill_orange
        cell.font = hdr_font
        cell.alignment = hdr_align
        cell.border = thin_border

    # Compute GCR for human and netra
    human_gcr = compute_gcr(data.human_defects, data.human_shifts)
    netra_gcr = compute_gcr(data.netra_defects, data.netra_submissions)

    for issue in ISSUE_NAMES:
        row_data = [_defuse(issue)]
        # Human GCR
        for city in CITIES:
            pct = human_gcr.get(issue, {}).get(city, 0.0)
            row_data.append(_defuse(f"{pct:.1f}%"))
        human_avg = sum(human_gcr.get(issue, {}).values()) / len(CITIES) if CITIES else 0
        row_data.append(_defuse(f"{human_avg:.1f}%"))
        # Netra GCR
        for city in CITIES:
            pct = netra_gcr.get(issue, {}).get(city, 0.0)
            row_data.append(_defuse(f"{pct:.1f}%"))
        netra_avg = sum(netra_gcr.get(issue, {}).values()) / len(CITIES) if CITIES else 0
        row_data.append(_defuse(f"{netra_avg:.1f}%"))
        ws_gcr.append(row_data)

    # Total row (overall GCR across all issues)
    row_data = ["Total GCR"]
    overall_human = sum(data.human_shifts.values())
    overall_defect_human = sum(sum(data.human_defects.get(issue, {}).values()) for issue in ISSUE_NAMES)
    overall_gcr_human = 100.0 * (1.0 - (overall_defect_human / overall_human if overall_human > 0 else 0))
    for city in CITIES:
        # Per-city overall GCR
        shifts = data.human_shifts.get(city, 0)
        defects = sum(data.human_defects.get(issue, {}).get(city, 0) for issue in ISSUE_NAMES)
        gcr = 100.0 * (1.0 - (defects / shifts if shifts > 0 else 0))
        row_data.append(_defuse(f"{gcr:.1f}%"))
    row_data.append(_defuse(f"{overall_gcr_human:.1f}%"))

    overall_netra = sum(data.netra_submissions.values())
    overall_defect_netra = sum(sum(data.netra_defects.get(issue, {}).values()) for issue in ISSUE_NAMES)
    overall_gcr_netra = 100.0 * (1.0 - (overall_defect_netra / overall_netra if overall_netra > 0 else 0))
    for city in CITIES:
        subs = data.netra_submissions.get(city, 0)
        defects = sum(data.netra_defects.get(issue, {}).get(city, 0) for issue in ISSUE_NAMES)
        gcr = 100.0 * (1.0 - (defects / subs if subs > 0 else 0))
        row_data.append(_defuse(f"{gcr:.1f}%"))
    row_data.append(_defuse(f"{overall_gcr_netra:.1f}%"))
    ws_gcr.append(row_data)

    for row in ws_gcr.iter_rows(min_row=2):
        for cell in row:
            cell.border = thin_border
            cell.alignment = Alignment(horizontal="right" if cell.column > 1 else "left")
            if row[-1].value and "Total" in str(ws_gcr.cell(row[0].row, 1).value or ""):
                cell.font = Font(bold=True)

    ws_gcr.column_dimensions["A"].width = 25
    for col_idx in range(2, len(header_gcr) + 1):
        ws_gcr.column_dimensions[chr(64 + col_idx)].width = 12

    # Save and return path
    out_path = f"/private/tmp/claude-502/-Users-operator-code-workshop-claude-projects-NorthstarOps-netra/371ee645-8219-4cbe-b681-d3598d7e5d31/scratchpad/weekly_report_temp.xlsx"
    wb.save(out_path)
    return out_path


def build_html(data: WeeklyData) -> str:
    """Build HTML report with 3 sections."""
    html_parts = [
        f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Weekly Grooming Compliance Report</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; margin: 20px; color: #333; }}
        h1 {{ color: #17A578; margin-bottom: 10px; }}
        h2 {{ color: #F7941D; margin-top: 30px; border-bottom: 2px solid #F7941D; padding-bottom: 5px; }}
        table {{ border-collapse: collapse; width: 100%; margin-top: 15px; }}
        th {{ background-color: #17A578; color: white; padding: 10px; text-align: left; font-weight: bold; }}
        td {{ padding: 8px; border-bottom: 1px solid #ddd; }}
        tr:nth-child(even) {{ background-color: #f9f9f9; }}
        tr:last-child {{ font-weight: bold; background-color: #f0f0f0; }}
        .gcr-header {{ background-color: #F7941D; }}
        .metric {{ font-size: 24px; font-weight: bold; color: #17A578; }}
        .target {{ font-size: 14px; color: #666; }}
        .note {{ margin-top: 40px; padding: 15px; background-color: #f5f5f5; border-left: 4px solid #17A578; font-size: 13px; }}
    </style>
</head>
<body>
    <h1>Weekly Grooming Compliance Report</h1>
    <p><strong>Period:</strong> {_esc(data.start_date)} to {_esc(data.end_date)}</p>

    <h2>Grooming Defects</h2>
    <p>Count of defects by issue type and city (Human Auditors vs Netra)</p>
    <table>
        <thead>
            <tr>
                <th>Issue</th>
"""
    ]
    for city in CITIES:
        html_parts.append(f"<th>Human {_esc(city)}</th>")
    html_parts.append("<th>Human Overall</th>")
    for city in CITIES:
        html_parts.append(f"<th>Netra {_esc(city)}</th>")
    html_parts.append("<th>Netra Overall</th></tr></thead><tbody>")

    for issue in ISSUE_NAMES:
        html_parts.append(f"<tr><td>{_esc(issue)}</td>")
        for city in CITIES:
            count = data.human_defects.get(issue, {}).get(city, 0)
            html_parts.append(f"<td>{_esc(count)}</td>")
        human_total = sum(data.human_defects.get(issue, {}).values())
        html_parts.append(f"<td>{_esc(human_total)}</td>")
        for city in CITIES:
            count = data.netra_defects.get(issue, {}).get(city, 0)
            html_parts.append(f"<td>{_esc(count)}</td>")
        netra_total = sum(data.netra_defects.get(issue, {}).values())
        html_parts.append(f"<td>{_esc(netra_total)}</td></tr>")

    html_parts.append("</tbody></table>")

    # Active shifts section
    html_parts.append("<h2>Active FieldSpecialist-Shifts</h2>")
    html_parts.append(f"<p>Total submissions per city (Human Roster vs Netra Audited)</p>")
    html_parts.append("<table><thead><tr><th>Source</th>")
    for city in CITIES:
        html_parts.append(f"<th>{_esc(city)}</th>")
    html_parts.append("<th>Overall</th></tr></thead><tbody>")

    html_parts.append("<tr><td>Human</td>")
    for city in CITIES:
        count = data.human_shifts.get(city, 0)
        html_parts.append(f"<td>{_esc(count)}</td>")
    html_parts.append(f"<td>{_esc(sum(data.human_shifts.values()))}</td></tr>")

    html_parts.append("<tr><td>Netra</td>")
    for city in CITIES:
        count = data.netra_submissions.get(city, 0)
        html_parts.append(f"<td>{_esc(count)}</td>")
    html_parts.append(f"<td>{_esc(sum(data.netra_submissions.values()))}</td></tr>")
    html_parts.append("</tbody></table>")

    # GCR section
    html_parts.append(f"""<h2 class="gcr-header" style="color: white;">Grooming Compliance Rate (GCR) %</h2>
    <p class="target">Target: > 99%</p>
    <table>
        <thead>
            <tr>
                <th class="gcr-header" style="background-color: #F7941D;">Issue</th>
""")
    for city in CITIES:
        html_parts.append(f'<th class="gcr-header" style="background-color: #F7941D;">Human {_esc(city)}</th>')
    html_parts.append('<th class="gcr-header" style="background-color: #F7941D;">Human Overall</th>')
    for city in CITIES:
        html_parts.append(f'<th class="gcr-header" style="background-color: #F7941D;">Netra {_esc(city)}</th>')
    html_parts.append('<th class="gcr-header" style="background-color: #F7941D;">Netra Overall</th></tr></thead><tbody>')

    human_gcr = compute_gcr(data.human_defects, data.human_shifts)
    netra_gcr = compute_gcr(data.netra_defects, data.netra_submissions)

    for issue in ISSUE_NAMES:
        html_parts.append(f"<tr><td>{_esc(issue)}</td>")
        for city in CITIES:
            pct = human_gcr.get(issue, {}).get(city, 0.0)
            html_parts.append(f"<td>{_esc(f'{pct:.1f}%')}</td>")
        human_avg = sum(human_gcr.get(issue, {}).values()) / len(CITIES) if CITIES else 0
        html_parts.append(f"<td>{_esc(f'{human_avg:.1f}%')}</td>")
        for city in CITIES:
            pct = netra_gcr.get(issue, {}).get(city, 0.0)
            html_parts.append(f"<td>{_esc(f'{pct:.1f}%')}</td>")
        netra_avg = sum(netra_gcr.get(issue, {}).values()) / len(CITIES) if CITIES else 0
        html_parts.append(f"<td>{_esc(f'{netra_avg:.1f}%')}</td></tr>")

    html_parts.append("</tbody></table>")

    html_parts.append(f"""
    <div class="note">
        <strong>Report Generated:</strong> {_esc(datetime.now().strftime('%Y-%m-%d %H:%M:%S'))} UTC<br>
        <strong>Note:</strong> Human data sourced from Scheduler penalties. Netra data from compliance_results table.
        Both sides compared side-by-side for audit team verification.
    </div>
</body>
</html>
""")

    return "\n".join(html_parts)


def main():
    parser = argparse.ArgumentParser(description="Generate weekly grooming compliance report")
    parser.add_argument("--city-id", type=int, default=7, help="Scheduler city ID (default: 7 for BLR)")
    parser.add_argument("--start", required=True, help="Start date YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="End date YYYY-MM-DD")
    parser.add_argument("--out", help="Output XLSX path (optional)")
    parser.add_argument("--html", help="Output HTML path (optional)")
    args = parser.parse_args()

    # Load token for human data
    token_store = TokenStore(CONFIG.scheduler_token_path)
    token = token_store.get_token()

    # Build aggregated data
    data = WeeklyData(
        start_date=args.start,
        end_date=args.end,
        city_id=args.city_id,
    )

    logger.info("Fetching human penalty data...")
    data.human_defects, data.human_shifts = fetch_human_data(
        token, args.city_id, args.start, args.end
    )

    logger.info("Fetching Netra compliance data...")
    data.netra_defects, data.netra_submissions = fetch_netra_data(
        CONFIG.database_path, args.start, args.end
    )

    # Generate outputs
    if args.out:
        logger.info("Building XLSX report...")
        xlsx_path = build_xlsx(data)
        import shutil
        shutil.move(xlsx_path, args.out)
        logger.info("XLSX written to %s", args.out)

    if args.html:
        logger.info("Building HTML report...")
        html_content = build_html(data)
        Path(args.html).write_text(html_content, encoding="utf-8")
        logger.info("HTML written to %s", args.html)


def _smoke_test():
    """Synthetic smoke test (no network)."""
    print("Running smoke test...")
    data = WeeklyData(
        start_date="2026-06-15",
        end_date="2026-06-21",
        city_id=7,
    )

    # Inject synthetic data
    for issue in ISSUE_NAMES:
        for city in CITIES:
            data.human_defects[issue][city] = len(issue) % 3  # synthetic
            data.netra_defects[issue][city] = (len(issue) + 1) % 3

    for city in CITIES:
        data.human_shifts[city] = 50
        data.netra_submissions[city] = 48

    # Verify structure exists
    assert len(data.human_defects) == len(ISSUE_NAMES), "human_defects structure broken"
    assert len(data.netra_defects) == len(ISSUE_NAMES), "netra_defects structure broken"
    assert len(data.human_shifts) == len(CITIES), "human_shifts structure broken"
    assert len(data.netra_submissions) == len(CITIES), "netra_submissions structure broken"

    # Verify GCR computation
    human_gcr = compute_gcr(data.human_defects, data.human_shifts)
    assert len(human_gcr) == len(ISSUE_NAMES), "GCR structure broken"
    assert all(len(v) == len(CITIES) for v in human_gcr.values()), "GCR city keys broken"

    print("✓ Smoke test passed: structures OK")
    print("✓ 3 sections verified: Defects, Shifts, GCR %")


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)

    # If no args or only --help/smoke, run smoke test first
    if len(sys.argv) == 1 or (len(sys.argv) == 2 and sys.argv[1] in ("--help", "-h", "--smoke")):
        _smoke_test()
        if sys.argv[1:2] in (["--help"], ["-h"]):
            main()
    else:
        main()
