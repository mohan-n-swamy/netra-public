# Netra front end — calibration, uploads, scores, exceptions

Netra grooming-audit front end. No build step.

## Run it

```bash
python3 server.py        # then open http://127.0.0.1:8790
```

- **Live (Scheduler):** click **Connect Scheduler** at the top right and paste your Scheduler `AUTH_TOKEN`
  (scheduler.ops.example.org → ⌥⌘I → Application → Local storage → `AUTH_TOKEN`). It lasts about a day.
  The server pulls that day's roster and both grooming selfies (Full body + Close-up) for every city, and
  the date box in the header loads another day. The token stays in `secrets/` (git-ignored, chmod 600).
- **Reuse the workbench token:** on the VoC server, run `SCHEDULER_TOKEN_FILE=/opt/voc-ct/scheduler_token.json python3 server.py`.
  The workbench's harvest timer renews that token every 12h, so nobody has to paste one.
- **Demo:** without a token, or when `index.html` is opened as a file, the app runs on `mock.js` placeholder data.
- Reviews, exceptions and settings save in this browser only (live and demo kept apart).

### Where the live data comes from

`server.py` calls the same Scheduler endpoint Netra's scorer uses (`netra/scheduler_client.py`):
`GET /api/v1/task/dashboard/attendance?city_id&start_date&end_date&att_type=1`, for city ids
1 Bengaluru · 2 Gurugram · 3 Noida · 5 Hyderabad · 7 Mumbai · 10 Pune. Photos are fetched through
`/api/img`, which only allows `media.ops.example.org`, refuses redirects, accepts images only and caps size.

What the attendance feed does **not** have, and the defaults used until it is wired:
- **Gender** → "Not set"; every row shows until the auditor picks Male/Female.
- **Category** → At-home. **Shift** → S1 (so the 10:00 cut-off applies to everyone).
- **Netra's own calls** → not linked yet, so live selfies all go to a person and there is no match column.
  Next step: read Netra's results for the day from its database / API and fill `ai` per audit.

## AI audit → calibration

On the Calibration review tab (live mode), the **Netra AI audit** panel:
1. **Save key** — paste the OpenAI API key once (stored in `secrets/openai_key`, chmod 600; or set `OPENAI_API_KEY`).
2. **Run AI audit** — scores every selfie with both photos, in the background, using Netra's own scorer logic
   (`ai_audit.py`): Netra's rubric copied verbatim (`netra_rubric.py`), gpt-4o, temperature 0, strict JSON,
   close-up upscaled 2x, and the 2-pass re-check (a fail is checked again; if the two passes disagree it
   becomes Not clear). Results are cached in `data/ai/<date>.json`, so a selfie is never paid for twice.
   Cost shown before running uses Netra's estimate of $0.02 a call; `NETRA_MAX_CALLS_PER_RUN` caps a run.
3. **Who checks what** — AI fail and AI not clear go to a person, plus a fixed 10% sample of AI passes.
   The auditor marks blind, locks, then sees Netra's call and ✓/✗ per row. The dashboard tracks agreement
   against the 97% gate.

Netra judges 8 things: nails, hair, shave, uniform neat, uniform ironed, jewellery, shoe type, shoe polish
(shoe type + polish → our Shoes row). Pants, bare below elbows and socks are marked
by people only and left out of the agreement figure. Netra's gender guess (≥0.6 confidence) pre-fills gender.

**Rule difference:** Netra's rubric fails any beard (ZERO-TRIM). The ORG rule now allows a trimmed, well-kept
beard, so `ai_audit.RULE_UPDATES` appends that change. The Netra team should make the same change in production.

## Reviewing faster

- Photos stay pinned on the left while the checklist scrolls; click a photo for full size (Esc closes).
- <kbd>P</kbd> / <kbd>F</kbd> / <kbd>N</kbd> mark the highlighted row Pass / Fail / Not clear and move on.
- <kbd>Enter</kbd> locks, <kbd>J</kbd> / <kbd>K</kbd> next / previous selfie. "Mark all" buttons still work.

## Screens

| Tab | What it does |
|---|---|
| **Calibration review** | Daily human queue. It holds every selfie Netra marks **not clear**, every Netra **fail** until the gate is met, and a **10% random sample** of Netra passes. The review is **blind**: the auditor marks each parameter Pass / Fail / Not clear, then locks. After the lock, Netra's call and match/mismatch show per parameter, plus the selfie's result. |
| **Calibration dashboard** | Rolling 14-day Netra-vs-auditor agreement against the **97% gate**, daily trend, weakest parameters, per-auditor productivity and alignment, Netra-vs-auditor matrix, comments/bug log with CSV export. |
| **Upload compliance** | FieldSpecialist on the Scheduler roster who **did not upload** or **uploaded late**, plus 1-of-2-photo cases. Shows a by-city table and an auto-report preview to the City Logistics Head with the Director – Logistics copied. Copy and CSV buttons included. |
| **Grooming scores** | Weekly / monthly score, overall and city-wise. Also shows fails by parameter and **repeat offenders** (2+ failing days a week / 3+ a month), with CSV. |
| **Results** | One row per selfie: **Pass / Fail / Not clear**, or Not uploaded / Uploaded late. Shows the failed or unclear parameters and who decided (auditor, or Netra once the gate is met). CSV download. No penalty amounts — the tool only informs. |
| **Exceptions** | Fields: FieldSpecialist, Emp ID, city, parameter, reason type (religious / ritual / medical / other), start date + duration, approved by. During the dates the parameter shows **Exempt**: it is not marked, and it's left out of scores and calibration. Marking resumes by itself after the end date. |
| **Settings** | Fail-reason dropdowns per parameter, not-clear reasons, shift cut-offs, gate rules and report recipients. All editable, no code change. |

## Requirement → where it is

| Ask | Where |
|---|---|
| Category dropdown: ServiceHub / eClinic / At-home | Filter bar on every tab; `ruleByCategory` in `config.js` for socks/shoes |
| Date filter (default latest), city, shift S1/S2/S3/P1/P2 multi-select + All | Filter bar (TrainingLead pts 6, 7) |
| 2 photos with upload timestamps; reused-photo flag | Review panel photo strip (TrainingLead addendum 1) |
| Lock with only 1 image | "1 of 2 photos received" banner; Not clear + reason locks it (TrainingLead pt 1) |
| Mandatory reason for Not clear, with "Other" free text | Lock blocked until filled (TrainingLead pt 2) |
| Fail-reason multi-select incl. beard/moustache, long hair, bun+hairnet, socks, uniform/stripes | `config.js → parameters[].failReasons` (TrainingLead pt 4 + addendum 2) |
| Comment for bugs, not affecting score | Review panel; log + CSV on dashboard (TrainingLead pt 5) |
| Reviewer productivity | Dashboard → Auditor productivity (TrainingLead addendum 3) |
| All Pass / All Fail / All Not clear | Review panel bulk row; rows still editable (TrainingLead addendum 4) |
| Male vs female parameters | Gender from Scheduler, auditor can correct. Women get no beard row; men get no bun row |
| Beard rule change | Beard allowed if trimmed and well maintained, must look smart. Only "unkempt" fails |
| Daily AI-vs-auditor calibration, aim 97% then drop humans | Blind sample + gate bar + dashboard KPI |
| Inform the result (no penalty amounts) | Pass / Fail / Not clear on lock → Results tab |
| Not uploaded / late report to City Logistics Head + Director Logistics | Upload compliance tab |
| S1 after 10:00 = not uploaded; other shifts before shift start | `config.js → shifts[].deadline` |
| Weekly / monthly score, city-wise, repeat offenders | Grooming scores tab |
| Exceptions with auto-expiry | Exceptions tab; `activeException()` checks dates at audit time |

## How calibration is counted

- Netra's call is compared with the auditor's for each **parameter**. A pair counts only when both said Pass or Fail. Exempt parameters are left out.
- Gate: **≥97% over the last 14 days, with ≥2,000 compared calls**. Until then every Netra fail is checked by a person. After that, Netra's results go out directly, and only not-clear selfies and the 10% sample reach people.
- If one auditor's agreement is far below the others, coach that auditor first. The problem may be the auditor, not Netra.

## Decisions to confirm (defaults used now)

1. **Shift start times** for S2/S3/P1/P2 are placeholders. Take them from Scheduler.
2. **ServiceHub / eClinic socks and shoes rules** use the same text as at-home for now (TrainingLead pt 3 is waiting on Ops). Change the text in `ruleByCategory`.
3. **Grooming score** = selfies on time and passing every parameter ÷ selfies due. Not-clear selfies are left out.

## API contract for the backend

The UI reads the shapes in `mock.js`. Replace `window.NETRA_DATA` with:

- `GET /netra/audits?from&to&city&category&shift` → `[{ id, date, specialistId, shift, city, category, upload:{status:'ok'|'one'|'late'|'none', photos:[{kind, at, url}], reusedFrom}, ai:{<paramId>:{v:'pass'|'fail'|'cant', reason}}, queue:'cant'|'fail'|'sample'|null, review }]`
- `GET /netra/specialist` → `[{ id, empId, name, gender, city, category, shift }]` (roster = active on Scheduler that day)
- `POST /netra/reviews/:auditId` → `{ by, at, verdicts:{<paramId>:{v, reasons[], cantReason, other}}, comment, locked:true }`
- `GET/POST/PATCH /netra/exceptions`
- `GET/PUT /netra/settings` (the `config.js` object)
- No penalty write to Scheduler. The tool only records and shows Pass / Fail / Not clear.
