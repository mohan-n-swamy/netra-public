"""Render the batch-eval report → XLSX (audit-controller review) + HTML (summary).

XLSX: one row per (FieldSpecialist, date), with each cell's human verdict / Netra verdict
/ match, a mismatch summary column, and clickable links to the actual grooming
photos — so an audit controller eyeballs every disagreement and confirms whether
Netra or the human was right. Mismatches are highlighted.

HTML: the launch-style summary — headline number, per-cell agreement bars,
false-positive/negative counts, per-day table.

    .venv/bin/python -m netra.eval_report eval-report.json --xlsx eval.xlsx --html eval.html
"""
from __future__ import annotations

import argparse
import html
import json
import sys
from urllib.parse import quote


def _esc(v) -> str:
    """HTML-escape any value before interpolating into the report (XSS guard).
    The report includes human-entered penalty remarks → never trust them raw."""
    return html.escape(str(v), quote=True)


def _esc_url(u) -> str:
    """Allow only http(s) URLs in href; escape. Blocks javascript:/data: XSS."""
    s = str(u or "")
    if not (s.startswith("https://") or s.startswith("http://")):
        return "#"
    return html.escape(quote(s, safe=":/?&=%#@."), quote=True)

_CELLS = ["nail_trimmed", "hair_groomed", "clean_shave", "neat_uf",
          "uf_ironed", "jewellery", "shoes_type"]
_CELL_LABEL = {"nail_trimmed": "Nails", "hair_groomed": "Hair", "clean_shave": "Shave",
               "neat_uf": "Uniform", "uf_ironed": "Ironed", "jewellery": "Jewellery",
               "shoes_type": "Shoes"}


def _defuse(v):
    """Neutralize CSV/Excel formula injection: a cell starting with = + - @ (or
    a tab/CR variant) is treated as a formula by Excel. Prefix with ' so the
    human-entered penalty remark renders as text, never executes."""
    s = "" if v is None else str(v)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def write_xlsx(report: dict, path: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Audit Review"

    hdr_fill = PatternFill("solid", fgColor="1F2937")
    hdr_font = Font(color="FFFFFF", bold=True)
    mismatch_fill = PatternFill("solid", fgColor="FECACA")   # red-ish
    match_fill = PatternFill("solid", fgColor="DCFCE7")      # green-ish
    link_font = Font(color="2563EB", underline="single")

    # header
    cols = ["Date", "Emp ID", "Set"]
    for c in _CELLS:
        cols += [f"{_CELL_LABEL[c]} (Human)", f"{_CELL_LABEL[c]} (Netra)", "✓/✗"]
    cols += ["Mismatches", "Human penalties (raw)", "Full-body photo", "Nails photo", "Controller confirms?"]
    ws.append(cols)
    for i, _ in enumerate(cols, 1):
        cell = ws.cell(row=1, column=i)
        cell.fill = hdr_fill; cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    for row in report["metrics"]["detail"]:
        r = [_defuse(row["date"]), _defuse(row["emp_id"]), "PENALTY" if row["has_penalty"] else "control"]
        cellmap = row["cells"]
        for c in _CELLS:
            hv, nv, match = cellmap.get(c, ("—", "—", "n/a"))
            r += [_defuse(hv), _defuse(nv), match]
        r += [_defuse("; ".join(row["mismatches"]) or "—"),
              _defuse("; ".join(row["human_raw"]) or "—"),
              "Full photo", "Nails photo", ""]
        ws.append(r)
        rownum = ws.max_row
        # color the ✓/✗ cells + photo links
        col = 4
        for c in _CELLS:
            hv, nv, match = cellmap.get(c, ("—", "—", "n/a"))
            mc = ws.cell(row=rownum, column=col + 2)
            if match == "✗": mc.fill = mismatch_fill
            elif match == "✓": mc.fill = match_fill
            col += 3
        # photo hyperlinks — only set for genuine http(s) media URLs (an Excel
        # hyperlink to a file:// / unc path would be a click-to-run risk).
        def _safe_link(u):
            s = str(u or "")
            return s if (s.startswith("https://") or s.startswith("http://")) else None
        full_col = len(cols) - 2
        nails_col = len(cols) - 1
        fl = _safe_link(row["full_url"])
        if fl:
            fc = ws.cell(row=rownum, column=full_col)
            fc.hyperlink = fl; fc.font = link_font
        nl = _safe_link(row["nails_url"])
        if nl:
            nc = ws.cell(row=rownum, column=nails_col)
            nc.hyperlink = nl; nc.font = link_font

    # widths
    for i in range(1, len(cols) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 14
    ws.freeze_panes = "D2"

    # summary sheet
    ws2 = wb.create_sheet("Summary")
    m = report["metrics"]
    ws2.append(["Metric", "Value"])
    ws2.append(["Overall agreement %", m["overall_agreement_pct"]])
    ws2.append(["Goal", "98%"])
    ws2.append(["Total cell comparisons", m["total_comparisons"]])
    ws2.append(["Penalty rows", m["rows_penalty"]])
    ws2.append(["Control rows", m["rows_control"]])
    ws2.append(["False positives (Netra FAIL, human PASS)", m["false_positives"]])
    ws2.append(["False negatives (Netra PASS, human FAIL)", m["false_negatives"]])
    ws2.append([])
    ws2.append(["Cell", "Agreement %", "TP", "TN", "FP", "FN", "N"])
    for c in _CELLS:
        pc = m["per_cell"].get(c)
        if pc:
            ws2.append([_CELL_LABEL[c], pc["agreement"], pc["tp"], pc["tn"], pc["fp"], pc["fn"], pc["n"]])
    for col in ("A", "B"):
        ws2.column_dimensions[col].width = 42 if col == "A" else 14

    wb.save(path)


def write_html(report: dict, path: str) -> None:
    m = report["metrics"]
    dates = report["dates"]
    met = m["overall_agreement_pct"] >= 98.0 and len(dates) >= 3
    badge = ("#16A37B", "GATE MET") if met else ("#D97706", f"{round(98.0 - m['overall_agreement_pct'],1)}pp to goal")

    def bar(pct):
        color = "#16A37B" if pct >= 98 else ("#D97706" if pct >= 90 else "#DC2626")
        return (f'<div style="background:#E5E7EB;border-radius:4px;height:18px;width:160px;display:inline-block;vertical-align:middle">'
                f'<div style="background:{color};width:{pct}%;height:18px;border-radius:4px"></div></div> {pct}%')

    cell_rows = ""
    for c in _CELLS:
        pc = m["per_cell"].get(c)
        if pc:
            cell_rows += f"<tr><td>{_esc(_CELL_LABEL[c])}</td><td>{bar(pc['agreement'])}</td><td>{_esc(pc['fp'])}</td><td>{_esc(pc['fn'])}</td><td>{_esc(pc['n'])}</td></tr>"

    mismatch_rows = ""
    for row in m["detail"]:
        if row["mismatches"]:
            mismatch_rows += (f"<tr><td>{_esc(row['date'])}</td><td>{_esc(row['emp_id'])}</td>"
                              f"<td>{'PENALTY' if row['has_penalty'] else 'control'}</td>"
                              f"<td>{_esc('; '.join(row['mismatches']))}</td>"
                              f"<td><a href='{_esc_url(row['full_url'])}'>full</a> · <a href='{_esc_url(row['nails_url'])}'>nails</a></td></tr>")

    html = f"""<!doctype html><html><head><meta charset="utf-8">
<title>Netra Accuracy Eval — {dates[0]} to {dates[-1]}</title>
<style>
body{{font-family:Montserrat,system-ui,sans-serif;color:#1F2937;max-width:960px;margin:32px auto;padding:0 20px}}
h1{{font-size:22px}} h2{{font-size:16px;margin-top:28px;border-bottom:2px solid #F7941D;padding-bottom:4px}}
.headline{{font-size:40px;font-weight:700}} .badge{{padding:4px 12px;border-radius:14px;color:#fff;font-size:13px;font-weight:600}}
table{{border-collapse:collapse;width:100%;font-size:13px;margin-top:8px}} th,td{{border:1px solid #E5E7EB;padding:6px 10px;text-align:left}}
th{{background:#1F2937;color:#fff}} .kpi{{display:inline-block;margin-right:28px}} .kpi b{{display:block;font-size:24px}}
.muted{{color:#6B7280;font-size:13px}}
</style></head><body>
<h1>Netra Grooming Audit — Accuracy vs Human <span class="badge" style="background:{badge[0]}">{badge[1]}</span></h1>
<p class="muted">{dates[0]} → {dates[-1]} ({len(dates)} days) · home cohort · ground truth = scheduler grooming penalties</p>
<div class="headline" style="color:{badge[0]}">{m['overall_agreement_pct']}%</div>
<p class="muted">overall agreement · goal 98%</p>
<div style="margin:16px 0">
<span class="kpi"><b>{m['rows_penalty']}</b>penalty rows</span>
<span class="kpi"><b>{m['rows_control']}</b>control rows</span>
<span class="kpi"><b>{m['total_comparisons']}</b>cell comparisons</span>
<span class="kpi"><b>{m['false_positives']}</b>false positives</span>
<span class="kpi"><b>{m['false_negatives']}</b>false negatives</span>
</div>
<h2>Per-cell agreement</h2>
<table><tr><th>Cell</th><th>Agreement</th><th>False Pos</th><th>False Neg</th><th>N</th></tr>{cell_rows}</table>
<h2>Disagreements — for audit-controller review ({sum(1 for r in m['detail'] if r['mismatches'])} rows)</h2>
<p class="muted">Each row is a Netra↔human disagreement. Open the photos and confirm who's right. Full per-row sheet in the XLSX.</p>
<table><tr><th>Date</th><th>Emp ID</th><th>Set</th><th>Disagreement</th><th>Photos</th></tr>{mismatch_rows or '<tr><td colspan=5>No disagreements.</td></tr>'}</table>
<p class="muted" style="margin-top:24px">False positive = Netra flagged a violation the human didn't (over-strict). False negative = Netra missed a violation the human caught (lenient). The control set (no-penalty FieldSpecialist) is what surfaces false positives.</p>
</body></html>"""
    with open(path, "w") as f:
        f.write(html)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("report_json")
    ap.add_argument("--xlsx", default="eval.xlsx")
    ap.add_argument("--html", default="eval.html")
    args = ap.parse_args()
    report = json.load(open(args.report_json))
    write_xlsx(report, args.xlsx)
    write_html(report, args.html)
    print(f"wrote {args.xlsx} + {args.html}")


if __name__ == "__main__":
    sys.exit(main())
