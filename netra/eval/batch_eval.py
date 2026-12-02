"""Batched 7-day accuracy eval — Netra vs human penalties, minimal cost.

Scores a BALANCED sample (every penalized FieldSpecialist + an equal no-penalty control,
per day) via the OpenAI Batch API (50% off, stacks with the 50%-off prefix cache
≈ 75% off input tokens). The control set is essential: penalty-only would measure
recall but miss FALSE POSITIVES (Netra flagging a violation the human didn't).

One-shot read-only eval — no DB-of-record durability needed, so the batch flow is
simple: select → download → JSONL → submit → poll → parse → compare → report.

    SCHED_TOKEN seeded in the token store + OPENAI_API_KEY set (VPS):
    .venv/bin/python -m netra.batch_eval --city-id 7 \\
        --dates 2026-06-17,2026-06-18,2026-06-19,2026-06-20,2026-06-21,2026-06-22,2026-06-23 \\
        --out eval-report.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time

import requests

from netra.config import CONFIG, VISION_CELLS
from netra.penalty_client import PenaltyClient
from netra.scheduler_client import SchedulerClient
from netra.token_store import TokenStore
from netra.vision_checker import build_batch_request, parse_batch_body
from openai import OpenAI

_COMPARABLE_CELLS = [c for c in VISION_CELLS if c in {
    "nail_trimmed", "hair_groomed", "clean_shave", "neat_uf",
    "uf_ironed", "jewellery", "shoes_type",
}]
_MEDIA_HOST = "media.ops.example.org"
GOAL_PCT = 98.0


def _hdr(token):
    return {"Authorization": f"Bearer {token}",
            "Origin": "https://scheduler.ops.example.org",
            "Referer": "https://scheduler.ops.example.org/"}


def _attendance(token, city_id, date):
    r = requests.get(f"{CONFIG.scheduler_api_base}/api/v1/task/dashboard/attendance",
                     params={"city_id": city_id, "start_date": date, "end_date": date, "att_type": 1},
                     headers=_hdr(token), timeout=30)
    r.raise_for_status()
    return r.json()


def _doc_urls(rec, date):
    """(full_url, nails_url) for the date's shift-attendance docs, or (None,None)."""
    full = nails = None
    for row in rec.get("attendance", []):
        if row.get("calendar_date") != date:
            continue
        for d in row.get("docs") or []:
            t = (d.get("text") or "").lower()
            u = d.get("url")
            if not u:
                continue
            if "full" in t or "grooming" in t:
                full = full or u
            elif "nail" in t or "finger" in t or "face" in t:
                nails = nails or u
    return full, nails


def _download(url, dest, token):
    # Reuse the hardened SchedulerClient.download_doc: host allowlist +
    # allow_redirects=False (no SSRF / token-leak via redirect) + size cap +
    # image content-type check. DRY — do not hand-roll a second downloader.
    return SchedulerClient(token).download_doc(url, dest)


def select_balanced(token, city_id, dates):
    """Per day: every penalized FieldSpecialist (with pics) + an equal no-penalty control.
    Returns list of dicts: {custom_id, sched_id, emp_id, date, full_url, nails_url,
    has_penalty}. custom_id = f'{sched_id}|{date}'."""
    pc = PenaltyClient(token)
    picked = []
    summary = {}
    for date in dates:
        att = _attendance(token, city_id, date)
        # who has docs on this date
        eligible = {}
        for rec in att.values():
            full, nails = _doc_urls(rec, date)
            if full and nails:
                eligible[str(rec["id"])] = (rec, full, nails)
        sched_ids = list(eligible.keys())
        verdicts = pc.verdicts_for_range(sched_ids, date, date)
        penalized = [s for s in sched_ids if (s, date) in verdicts and (verdicts[(s, date)].failed_cells or verdicts[(s, date)].cannot_assess)]
        clean = [s for s in sched_ids if s not in penalized]
        # equal control: first N clean (deterministic; index-based, no RNG)
        n = len(penalized)
        control = clean[:n]
        for s in penalized + control:
            rec, full, nails = eligible[s]
            picked.append({"custom_id": f"{s}|{date}", "sched_id": s,
                           "emp_id": str(rec["emp_id"]), "date": date,
                           "full_url": full, "nails_url": nails,
                           "has_penalty": s in penalized})
        summary[date] = {"penalized": len(penalized), "control": len(control), "eligible": len(eligible)}
    return picked, summary


# OpenAI Batch queue cap is per-org "enqueued tokens" (90k on the base tier).
# Each request ≈ 7.3k input tokens, so ~10 requests ≈ 73k fits under 90k. Chunk
# to that and run sub-batches sequentially (each frees the queue before the next).
_CHUNK = 11  # ~11 × 7.3k ≈ 80k enqueued tokens, safe under the 90k org cap


def _parse_output(client, output_file_id):
    out = {}
    txt = client.files.content(output_file_id).text
    for line in txt.splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        cid = obj.get("custom_id")
        body = obj.get("response", {}).get("body")
        if body is None:
            continue
        content = body["choices"][0]["message"]["content"]
        try:
            out[cid] = parse_batch_body(content)
        except Exception as e:
            print(f"  parse fail {cid}: {e}", file=sys.stderr)
    return out


def run_batch_eval(token, city_id, dates, poll_secs=30, max_wait=86400):
    client = OpenAI(api_key=CONFIG.openai_key())
    picked, sel_summary = select_balanced(token, city_id, dates)
    print(f"selected {len(picked)} submissions: {json.dumps(sel_summary)}", file=sys.stderr)

    workdir = tempfile.mkdtemp(prefix="netra_eval_")
    # download images + build per-request JSONL lines
    lines = []
    meta = {}
    for it in picked:
        sub = os.path.join(workdir, it["custom_id"].replace("|", "_"))
        os.makedirs(sub, exist_ok=True)
        try:
            fp = _download(it["full_url"], os.path.join(sub, "full.jpg"), token)
            npath = _download(it["nails_url"], os.path.join(sub, "nails.jpg"), token)
        except Exception as e:
            print(f"  skip {it['custom_id']} (download): {e}", file=sys.stderr)
            continue
        lines.append(json.dumps(build_batch_request(it["custom_id"], fp, npath)))
        meta[it["custom_id"]] = it

    # chunk to fit the org enqueued-token cap; run sub-batches sequentially
    chunks = [lines[i:i + _CHUNK] for i in range(0, len(lines), _CHUNK)]
    print(f"{len(meta)} requests → {len(chunks)} sub-batches of ≤{_CHUNK}", file=sys.stderr)
    results = {}
    for ci, chunk in enumerate(chunks, 1):
        jpath = os.path.join(workdir, f"chunk_{ci}.jsonl")
        with open(jpath, "w") as f:
            f.write("\n".join(chunk) + "\n")
        up = client.files.create(file=open(jpath, "rb"), purpose="batch")
        batch = client.batches.create(input_file_id=up.id, endpoint="/v1/chat/completions",
                                      completion_window="24h")
        print(f"  sub-batch {ci}/{len(chunks)} {batch.id} submitted", file=sys.stderr)
        waited = 0
        while waited < max_wait:
            b = client.batches.retrieve(batch.id)
            if b.status in ("completed", "failed", "expired", "cancelled"):
                break
            time.sleep(poll_secs)
            waited += poll_secs
        print(f"  sub-batch {ci} status={b.status} "
              f"({getattr(b.request_counts,'completed',0)}/{getattr(b.request_counts,'total',0)})",
              file=sys.stderr)
        if b.status == "completed" and b.output_file_id:
            results.update(_parse_output(client, b.output_file_id))
        elif b.errors:
            print(f"  sub-batch {ci} errors: {b.errors}", file=sys.stderr)
    return meta, results, sel_summary


def score_eval(meta, results, token, city_id, dates):
    """Compare Netra batch results vs human penalties → balanced metrics."""
    pc = PenaltyClient(token)
    # gather human verdicts per (sched_id, date)
    human = {}
    for date in dates:
        att = _attendance(token, city_id, date)
        ids = [str(v["id"]) for v in att.values()]
        human.update(pc.verdicts_for_range(ids, date, date))

    # confusion per cell, split by penalty vs control
    from collections import defaultdict
    cm = defaultdict(lambda: {"tp": 0, "tn": 0, "fp": 0, "fn": 0})  # per cell
    agree = total = 0
    rows_pen = rows_ctrl = 0
    detail = []  # per (specialist,date) row for the audit-controller XLSX
    for cid, vr in results.items():
        it = meta.get(cid)
        if not it:
            continue
        sid, date = it["sched_id"], it["date"]
        hv = human.get((sid, date))
        if hv and hv.cannot_assess:
            continue
        human_fails = hv.failed_cells if hv else set()
        row = {"sched_id": sid, "emp_id": it["emp_id"], "date": date,
               "has_penalty": it["has_penalty"],
               "full_url": it["full_url"], "nails_url": it["nails_url"],
               "human_fails": sorted(human_fails),
               "human_raw": hv.raw_types if hv else [],
               "cells": {}, "mismatches": []}
        if it["has_penalty"]:
            rows_pen += 1
        else:
            rows_ctrl += 1
        for cell in _COMPARABLE_CELLS:
            nv = vr.cells.get(cell)
            if nv in (None, "CANNOT_ASSESS"):
                row["cells"][cell] = (("FAIL" if cell in human_fails else "PASS"), nv or "—", "n/a")
                continue
            human_fail = cell in human_fails
            netra_fail = (nv == "FAIL")
            human_v = "FAIL" if human_fail else "PASS"
            match = "✓" if netra_fail == human_fail else "✗"
            row["cells"][cell] = (human_v, nv, match)
            if netra_fail != human_fail:
                kind = "FALSE_POS(Netra FAIL, human PASS)" if netra_fail else "FALSE_NEG(Netra PASS, human FAIL)"
                row["mismatches"].append(f"{cell}: {kind}")
            total += 1
            if netra_fail == human_fail:
                agree += 1
            c = cm[cell]
            if human_fail and netra_fail: c["tp"] += 1
            elif (not human_fail) and (not netra_fail): c["tn"] += 1
            elif (not human_fail) and netra_fail: c["fp"] += 1
            else: c["fn"] += 1
        detail.append(row)
    overall = round(100.0 * agree / total, 2) if total else 0.0
    per_cell = {}
    for cell, c in cm.items():
        n = c["tp"] + c["tn"] + c["fp"] + c["fn"]
        per_cell[cell] = {**c, "n": n, "agreement": round(100.0*(c["tp"]+c["tn"])/n,1) if n else None}
    return {
        "overall_agreement_pct": overall, "total_comparisons": total,
        "rows_penalty": rows_pen, "rows_control": rows_ctrl,
        "per_cell": per_cell,
        "false_positives": sum(c["fp"] for c in cm.values()),
        "false_negatives": sum(c["fn"] for c in cm.values()),
        "detail": detail,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", required=True)
    ap.add_argument("--city-id", type=int, default=7)
    ap.add_argument("--out", default="eval-report.json")
    args = ap.parse_args()
    dates = [d.strip() for d in args.dates.split(",") if d.strip()]
    token = TokenStore(CONFIG.scheduler_token_path).get_token()

    meta, results, sel = run_batch_eval(token, args.city_id, dates)
    metrics = score_eval(meta, results, token, args.city_id, dates)
    report = {"dates": dates, "selection": sel, "scored": len(results), "metrics": metrics}
    with open(args.out, "w") as f:
        json.dump(report, f, indent=2)
    print(json.dumps(metrics, indent=2))
    met = metrics["overall_agreement_pct"] >= GOAL_PCT and len(dates) >= 3
    print(f"\n{len(dates)}-day BALANCED eval: {metrics['overall_agreement_pct']}% "
          f"({metrics['rows_penalty']} penalty + {metrics['rows_control']} control rows) "
          f"· FP={metrics['false_positives']} FN={metrics['false_negatives']} "
          f"· goal {GOAL_PCT}% · {'GATE MET' if met else 'GATE NOT MET'}")
    return 0 if met else 2


if __name__ == "__main__":
    sys.exit(main())
