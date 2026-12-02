"""Build the Human-vs-Netra-vs-Adjudicator XLSX from a batch-eval report.

ONE row per (FieldSpecialist, date, cell) = the unit the adjudicator marks. The
adjudicator fills a TRUTH column (dropdown PASS/FAIL/CANNOT_ASSESS) for every
cell; a live Results sheet then computes BOTH:
  - Netra accuracy  vs adjudicated truth
  - Human accuracy  vs adjudicated truth   (so we can say if the human was off)

Why per-cell-all-cells (not just disagreements): gives an absolute confusion
matrix vs true labels, not merely disputed-call accuracy. 1484 marks for the
7-day set — so the sheet pre-fills TRUTH where Human==Netra (the adjudicator
confirms or overrides) and red-flags disagreements so the eye targets them.

    .venv/bin/python -m netra.adjudication_sheet eval-report.json --out adjudicate.xlsx

GOTCHA: photo URLs are SIGNED media tokens that expire (~24h). The adjudicator
must open the sheet while they're live, or links 404. The generator stamps the
build time so staleness is visible.
"""
from __future__ import annotations

import argparse
import json
import sys

_CELLS = ["nail_trimmed", "hair_groomed", "clean_shave", "neat_uf",
          "uf_ironed", "jewellery", "shoes_type"]
_CELL_LABEL = {"nail_trimmed": "Nails", "hair_groomed": "Hair", "clean_shave": "Shave",
               "neat_uf": "Uniform", "uf_ironed": "Ironed", "jewellery": "Jewellery",
               "shoes_type": "Shoes"}
# which image the adjudicator should open for each cell (full-body vs close-up)
_CELL_IMG = {"nail_trimmed": "nails", "clean_shave": "face", "hair_groomed": "full",
             "neat_uf": "full", "uf_ironed": "full", "jewellery": "full",
             "shoes_type": "full"}


def _defuse(v):
    """Neutralize Excel formula injection on human-entered/text values."""
    s = "" if v is None else str(v)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _safe_link(u):
    s = str(u or "")
    return s if (s.startswith("https://") or s.startswith("http://")) else None


def _download_photos(report: dict, img_dir: str) -> dict:
    """Download each (emp,date)'s full + nails photo ONCE into img_dir; return
    {(emp,date,'full'|'nails'): relative-path}. Reuses the hardened downloader
    (host allowlist, no-redirect, size cap). Idempotent: skips files present."""
    import os
    from netra.eval.batch_eval import _download
    from netra.config import CONFIG
    from netra.token_store import TokenStore  # paste-and-persist JWT store

    os.makedirs(img_dir, exist_ok=True)
    token = TokenStore(CONFIG.scheduler_token_path).get_token()  # raises TokenExpired if stale
    rel = {}
    seen = set()
    for row in report["metrics"]["detail"]:
        emp, date = row["emp_id"], row["date"]
        for kind in ("full", "nails"):
            url = _safe_link(row.get(f"{kind}_url"))
            if not url:
                continue
            fname = f"{kind}_{emp}_{date}.jpg"
            dest = os.path.join(img_dir, fname)
            key = (emp, date, kind)
            if key in seen:
                continue
            seen.add(key)
            if not os.path.exists(dest):
                try:
                    _download(url, dest, token)
                except Exception as e:  # leave a gap rather than abort the whole sheet
                    print(f"  photo download failed {fname}: {e}")
                    continue
            rel[key] = f"{os.path.basename(img_dir)}/{fname}"
    return rel


def build(report: dict, path: str, built_at: str, photo_rel: dict | None = None) -> dict:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = "Adjudicate"

    hdr_fill = PatternFill("solid", fgColor="1F2937")
    hdr_font = Font(color="FFFFFF", bold=True)
    disagree_fill = PatternFill("solid", fgColor="FECACA")   # red — needs a real decision
    agree_fill = PatternFill("solid", fgColor="DCFCE7")      # green — pre-filled, confirm/override
    prefill_fill = PatternFill("solid", fgColor="FEF9C3")    # yellow — TRUTH pre-filled
    link_font = Font(color="2563EB", underline="single")

    cols = ["Date", "Emp ID", "Set", "Cell", "Human", "Netra", "Agree?",
            "TRUTH (mark here)", "Photo to open", "Open photo", "Human penalties (raw)"]
    ws.append(cols)
    for i, _ in enumerate(cols, 1):
        c = ws.cell(row=1, column=i)
        c.fill = hdr_fill; c.font = hdr_font
        c.alignment = Alignment(horizontal="center", wrap_text=True)

    TRUTH_COL = 8  # 1-based col index of "TRUTH (mark here)"
    dv = DataValidation(type="list", formula1='"PASS,FAIL,CANNOT_ASSESS"', allow_blank=True)
    dv.error = "Pick PASS, FAIL, or CANNOT_ASSESS"
    dv.prompt = "Open the photo, decide the TRUE verdict for this cell."
    ws.add_data_validation(dv)

    n_rows = 0
    n_disagree = 0
    first_data_row = 2
    for row in report["metrics"]["detail"]:
        cellmap = row["cells"]
        emp, date = row["emp_id"], row["date"]
        full = _safe_link(row.get("full_url"))
        nails = _safe_link(row.get("nails_url"))
        for c in _CELLS:
            hv, nv, match = cellmap.get(c, ("—", "—", "n/a"))
            img_kind = _CELL_IMG[c]
            kind_key = "nails" if img_kind in ("nails", "face") else "full"
            # relative local path (durable, no token expiry) if photos downloaded;
            # else the signed URL (expires — adjudicate while live).
            if photo_rel is not None:
                img_url = photo_rel.get((emp, date, kind_key))
            else:
                img_url = nails if kind_key == "nails" else full
            agree = (hv == nv)
            r = [_defuse(row["date"]), _defuse(row["emp_id"]),
                 "PENALTY" if row.get("has_penalty") else "control",
                 _CELL_LABEL[c], _defuse(hv), _defuse(nv),
                 "✓" if agree else "✗",
                 hv if agree else "",                # pre-fill TRUTH only when both agree
                 ("nails/face close-up" if img_kind in ("nails", "face") else "full-body"),
                 "open", _defuse("; ".join(row.get("human_raw") or []) or "—")]
            ws.append(r)
            rn = ws.max_row
            n_rows += 1
            # color the Agree? cell + TRUTH cell
            agree_cell = ws.cell(row=rn, column=7)
            truth_cell = ws.cell(row=rn, column=TRUTH_COL)
            dv.add(truth_cell)
            if agree:
                agree_cell.fill = agree_fill
                truth_cell.fill = prefill_fill   # pre-filled, adjudicator confirms/overrides
            else:
                agree_cell.fill = disagree_fill
                truth_cell.fill = disagree_fill  # blank + red — must decide
                n_disagree += 1
            # photo hyperlink
            if img_url:
                pc = ws.cell(row=rn, column=10)
                pc.hyperlink = img_url; pc.font = link_font
    last_data_row = ws.max_row

    widths = [11, 9, 9, 11, 9, 9, 8, 17, 18, 10, 26]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    # ---- Results sheet: live formulas over the TRUTH column ---- #
    ws2 = wb.create_sheet("Results")
    HUMAN, NETRA, TRUTH, CELL = "E", "F", "H", "D"
    rng = f"{first_data_row}:{last_data_row}"

    def countifs(*pairs):
        parts = []
        for col, crit in pairs:
            parts.append(f"Adjudicate!${col}${first_data_row}:${col}${last_data_row}")
            parts.append(f'"{crit}"' if not crit.startswith("Adjudicate") else crit)
        return "COUNTIFS(" + ",".join(parts) + ")"

    ws2["A1"] = "Netra vs Adjudicated Truth"; ws2["A1"].font = Font(bold=True, size=14)
    ws2["A2"] = "(only rows where TRUTH is filled count)"; ws2["A2"].font = Font(italic=True, color="6B7280")

    # marked = TRUTH non-blank
    marked = f'COUNTIF(Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row},"?*")'
    # Netra correct = Netra == TRUTH (per-row compare via SUMPRODUCT)
    sp_netra = (f'SUMPRODUCT((Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row}<>"")*'
                f'(Adjudicate!${NETRA}${first_data_row}:${NETRA}${last_data_row}='
                f'Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row}))')
    sp_human = (f'SUMPRODUCT((Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row}<>"")*'
                f'(Adjudicate!${HUMAN}${first_data_row}:${HUMAN}${last_data_row}='
                f'Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row}))')

    ws2["A4"] = "Cells adjudicated (TRUTH filled)"; ws2["B4"] = f"={marked}"
    ws2["A5"] = "Netra correct (Netra == truth)"; ws2["B5"] = f"={sp_netra}"
    ws2["A6"] = "Human correct (Human == truth)"; ws2["B6"] = f"={sp_human}"
    ws2["A7"] = "Netra accuracy %"; ws2["B7"] = f'=IF(B4=0,"—",ROUND(100*B5/B4,1))'
    ws2["A8"] = "Human accuracy %"; ws2["B8"] = f'=IF(B4=0,"—",ROUND(100*B6/B4,1))'
    ws2["A9"] = "Netra − Human (pp)"; ws2["B9"] = f'=IF(B4=0,"—",ROUND(100*(B5-B6)/B4,1))'
    for rrow in (4, 5, 6, 7, 8, 9):
        ws2[f"A{rrow}"].font = Font(bold=(rrow >= 7))

    # per-cell breakdown
    ws2["A11"] = "Per-cell (vs adjudicated truth)"; ws2["A11"].font = Font(bold=True, size=12)
    ws2.append([])  # row 12 spacer handled below
    hdr = ["Cell", "Adjudicated", "Netra correct", "Human correct", "Netra %", "Human %"]
    ws2["A13"] = hdr[0];
    for j, h in enumerate(hdr):
        cc = ws2.cell(row=13, column=1 + j); cc.value = h; cc.font = Font(bold=True)
    row_i = 14
    for c in _CELLS:
        lbl = _CELL_LABEL[c]
        # marked for this cell
        m_cell = (f'SUMPRODUCT((Adjudicate!${CELL}${first_data_row}:${CELL}${last_data_row}="{lbl}")*'
                  f'(Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row}<>""))')
        n_cell = (f'SUMPRODUCT((Adjudicate!${CELL}${first_data_row}:${CELL}${last_data_row}="{lbl}")*'
                  f'(Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row}<>"")*'
                  f'(Adjudicate!${NETRA}${first_data_row}:${NETRA}${last_data_row}='
                  f'Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row}))')
        h_cell = (f'SUMPRODUCT((Adjudicate!${CELL}${first_data_row}:${CELL}${last_data_row}="{lbl}")*'
                  f'(Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row}<>"")*'
                  f'(Adjudicate!${HUMAN}${first_data_row}:${HUMAN}${last_data_row}='
                  f'Adjudicate!${TRUTH}${first_data_row}:${TRUTH}${last_data_row}))')
        ws2.cell(row=row_i, column=1, value=lbl)
        ws2.cell(row=row_i, column=2, value=f"={m_cell}")
        ws2.cell(row=row_i, column=3, value=f"={n_cell}")
        ws2.cell(row=row_i, column=4, value=f"={h_cell}")
        ws2.cell(row=row_i, column=5, value=f'=IF(B{row_i}=0,"—",ROUND(100*C{row_i}/B{row_i},1))')
        ws2.cell(row=row_i, column=6, value=f'=IF(B{row_i}=0,"—",ROUND(100*D{row_i}/B{row_i},1))')
        row_i += 1
    for col, w in zip("ABCDEF", (16, 12, 14, 14, 10, 10)):
        ws2.column_dimensions[col].width = w

    # ---- Instructions sheet ---- #
    ws3 = wb.create_sheet("README", 0)
    lines = [
        ("How to adjudicate", True),
        (f"Built: {built_at}  ·  photo links are SIGNED tokens that EXPIRE (~24h) — mark while live.", False),
        ("", False),
        ("1. Go to the 'Adjudicate' tab. One row = one grooming cell for one FieldSpecialist on one day.", False),
        ("2. Click 'open' to view the photo for that cell (Nails/Face close-up or Full-body, see column I).", False),
        ("3. In 'TRUTH (mark here)' pick the TRUE verdict: PASS / FAIL / CANNOT_ASSESS.", False),
        ("   • GREEN rows: Human and Netra agreed — TRUTH is pre-filled. Confirm, or override if both were wrong.", False),
        ("   • RED rows: they DISAGREED — blank — you must decide.", False),
        ("4. The 'Results' tab updates live: Netra accuracy AND Human accuracy vs YOUR truth.", False),
        ("   This is how we measure whether NETRA or the HUMAN was off.", False),
        ("", False),
        ("Cells = the 7 vision-scored attributes. 'Uploaded' (cell-1) is sheet-derived, not adjudicated here.", False),
    ]
    for i, (txt, bold) in enumerate(lines, 1):
        cc = ws3.cell(row=i, column=1, value=txt)
        if bold:
            cc.font = Font(bold=True, size=14)
    ws3.column_dimensions["A"].width = 110

    wb.save(path)
    return {"rows": n_rows, "disagreements": n_disagree,
            "prefilled_agreements": n_rows - n_disagree}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("report_json")
    ap.add_argument("--out", default="adjudicate.xlsx")
    ap.add_argument("--built-at", default="(unknown build time)")
    ap.add_argument("--photo-dir", default=None,
                    help="download photos here + use durable relative links "
                         "(no token expiry). Ship the folder alongside the xlsx.")
    args = ap.parse_args()
    report = json.load(open(args.report_json))
    photo_rel = None
    if args.photo_dir:
        photo_rel = _download_photos(report, args.photo_dir)
        print(f"downloaded {len(photo_rel)} photos into {args.photo_dir}/")
    stats = build(report, args.out, args.built_at, photo_rel=photo_rel)
    print(f"wrote {args.out} — {stats['rows']} cell-rows "
          f"({stats['disagreements']} disagreements to decide, "
          f"{stats['prefilled_agreements']} pre-filled agreements to confirm)")


if __name__ == "__main__":
    sys.exit(main())
