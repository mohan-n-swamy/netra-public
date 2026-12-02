# For Operations Admin — give Netra read access to the grooming photos (10 min, one-time)

**What & why:** The grooming-audit system ("Netra") needs to read the photos people upload through the Daily Grooming Audit Form. Those photos live in *your* Google Drive and aren't shared yet. This script grants the audit account **view-only** access — once for all existing photos, and automatically for every new submission. It never changes, moves, or deletes anything.

**Who must do this:** You (staff1@ops.example.org) — because you own the form and its photos.

---

## Step 1 — Open Apps Script on the Form

1. Go to **https://script.google.com** (signed in as staff1@ops.example.org).
2. Click **+ New project** (top left).
3. You'll see a code editor with an empty `function myFunction() {}`. Select all that text and delete it.

> (Alternatively, open the Form → ⋮ menu → **Script editor** — that binds the script to the form, which the auto-share trigger prefers. Either works for Step 4's backfill; the trigger in Step 6 needs the form-bound version OR a form ID — see Step 6.)

## Step 2 — Paste the script

1. Open the file **`share_uploads_with_sa.gs`** (same folder as this guide) and copy ALL of it.
2. Paste it into the Apps Script editor, replacing everything.
3. Press **Ctrl/Cmd + S** to save. Name the project `Netra Photo Sharing`.

## Step 3 — Confirm the folder list is complete

In the pasted code, find `RESPONSE_FOLDER_IDS`. It already lists the BLR "Full Grooming Image" and "Finger and Nails" response folders. **If you run more grooming forms** (e.g. a separate NCR form), add their `(File responses)` folder IDs to that list:

- In Drive, search `(File responses)` → open each grooming form's response folder → the ID is the long string in the URL after `/folders/`.
- Add each as a new line inside the `[ ... ]`, in quotes, comma-separated.

## Step 4 — Run the one-time backfill (shares ALL existing photos)

1. In the Apps Script toolbar, in the function dropdown (says `backfillShareAll` or pick it), select **`backfillShareAll`**.
2. Click **▶ Run**.
3. **First run only:** Google asks for permission → **Review permissions** → choose your account → **Advanced** → **Go to Netra Photo Sharing (unsafe)** → **Allow**. (This is normal for your own script; it only asks for Drive access.)
4. Wait. For a large backlog this can take a few minutes. When done, click **Execution log** (bottom) — you'll see something like `backfill done — shared=1234 already=0 failed=0`.

✅ After this, all existing grooming photos are readable by the audit account.

## Step 5 — Tell Mohan it's done

Reply "backfill done" — Netra will immediately run the accuracy backtest against the human scores.

## Step 6 — (Recommended) Auto-share every FUTURE upload

So you never have to re-run the backfill:

1. **This step needs the script bound to the form.** If you created a standalone project in Step 1, instead open the **Form → ⋮ → Script editor**, paste the script there too (Steps 2–3), and save.
   - *Or:* in the code, change `FormApp.getActiveForm()` (inside `installOnSubmitTrigger`) to `FormApp.openById('YOUR_FORM_ID')` — the form ID is in the form's edit URL after `/d/`.
2. Select **`installOnSubmitTrigger`** in the function dropdown → **▶ Run** → Allow if prompted.
3. Log shows `on-submit trigger installed`.

✅ Now every new submission's photo is auto-shared with the audit account. Set-and-forget.

---

## Safety notes (so you can run it with confidence)

- **View-only.** The script calls `addViewer` — read access. It cannot edit, move, rename, delete, or take ownership.
- **Only the audit account.** It shares with exactly one address: `service-reader@example-project.iam.gserviceaccount.com`. Nothing is made public.
- **Idempotent.** Re-running skips files already shared — safe to run again any time.
- **Reversible.** To undo: in Drive, remove that account from a file's sharing (or run a one-line `removeViewer` script — ask Mohan).

## If something errors

- *"You do not have permission"* on a file → that file is owned by someone else (a respondent's own copy, not your form-response copy). The form-response folder copies (owned by you) are the ones Netra reads — those will share fine.
- *Authorization screen looks scary* ("unsafe") → expected for a script you wrote yourself; it only requests Drive access. Allow.
- Anything else → copy the **Execution log** text and send it to Mohan.
