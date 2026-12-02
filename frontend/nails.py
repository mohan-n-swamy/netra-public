"""Nails-only check (ORG nails v1, 23 Nov 2026), used instead of the nail questions in the main rubric.

Why: on locked reviews 9-22 Nov, GPT-4o's "nails long" was right 17 of 393 times and "nails dirty" 7 of 274.
The nails are a few pixels in a 1080x2200 photo that OpenAI shrinks to ~768 px wide, so a bright tip reads as
a long free edge and a shadow as dirt; and the nail questions are 4 of 23 asked at once.

What it does, per selfie:
  1. Find the hands (one small, low-detail call): boxes as fractions of the photo.
  2. Crop the hands, pad them, and enlarge so the nails are big in the image.
  3. Ask only the nail questions, twice: once on the crop and once on its mirror image. A check FAILs only
     when both looks say so; both clean is PASS; anything else is CANNOT_ASSESS (a person looks).
No hands found: CANNOT_ASSESS for every question (a person looks), never a guess from the whole photo.

26 Nov (QualityLead): nail dirt is judged only at the fingertip (under and at the free edge), never the
sides of the nail; and the finger-ring question is asked here too, on the same enlarged crop, because the whole
photo let skin creases and shadows read as a ring. If no hands are found, the ring answer is left out, so the
main rubric's ring answer stands.

Stored in the AI record as models["nails-1"], so routing, the review screen and calibration read it like any
other model. It is OFF until a super admin switches it on in AI rules (ai_audit._model_on).
"""
from __future__ import annotations

import io
from decimal import Decimal

import appearance

VERSION = "nails-1"
CHECKS = ("nail_long", "nail_dirty", "nail_polish", "nail_henna", "jw_ring")
CROP_LONG_SIDE = 1024
PAD = 0.12

LOCATE_INSTRUCTIONS = (
    "Find every hand in this photo whose fingernails can be seen. Return one box per hand as fractions of the "
    "image width and height (0 to 1): x0, y0 (top-left) and x1, y1 (bottom-right). Include all fingertips in the "
    "box. If no fingernails can be seen, return an empty list.")
_LOCATE_SCHEMA = {"type": "json_schema", "json_schema": {"name": "hands", "strict": True, "schema": {
    "type": "object", "additionalProperties": False, "required": ["hands"],
    "properties": {"hands": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["x0", "y0", "x1", "y1"],
        "properties": {k: {"type": "number"} for k in ("x0", "y0", "x1", "y1")}}}}}}}

INSTRUCTIONS = (
    "ORG NAILS CHECK (NorthstarOps grooming SOP). This is an enlarged crop of an employee's hands. Answer each "
    "question from visible evidence only. PRESENT means the defect is clearly and unmistakably visible. ABSENT "
    "means the nails are visible enough to rule it out. CANNOT_ASSESS means the nails are hidden, blurred, too "
    "small or the evidence is ambiguous. When in doubt, choose CANNOT_ASSESS, never PRESENT.\n"
    "nail_long: does a fingernail clearly extend past the tip of its finger? Look for a white free edge that "
    "sticks out beyond the fleshy fingertip. Nails trimmed level with the fingertip, or a thin white edge that does "
    "not pass the fingertip, are ABSENT. A bright spot, light reflection or shine on the nail is NOT a free edge.\n"
    "nail_dirty: look ONLY at the tip of each fingernail: the free edge and the space just under it, at the end "
    "of the finger. Is there clear dark dirt or debris there? Ignore the sides of the nail, the cuticle and the "
    "skin folds around the nail: dark lines there are normal skin and shadow, NOT dirt. A thin shadow line under "
    "the nail edge, the natural pink or brown nail bed, skin creases and image noise are NOT dirt.\n"
    "nail_polish: is coloured or glossy nail polish clearly painted on a fingernail? Natural nail colour, pale "
    "nail beds and shine are NOT polish.\n"
    "nail_henna: are henna (mehendi) stains or designs clearly visible on the fingers, fingertips or nails? "
    "Natural skin tone and shadows are NOT henna.\n"
    "jw_ring: is a finger ring clearly worn? A ring is a separate band (metal, stone, plastic or thread) that "
    "goes round the finger, sits raised on the skin and has its own edges and colour or shine. Knuckle creases, "
    "skin wrinkles and folds, shadows between or across fingers, tan lines, veins and light reflections are NOT "
    "a ring. Answer PRESENT only when the band itself is clearly visible; when unsure, CANNOT_ASSESS.")
_SCHEMA = {"type": "json_schema", "json_schema": {"name": "check_nails", "strict": True, "schema": {
    "type": "object", "additionalProperties": False, "required": list(CHECKS),
    "properties": {n: {"type": "string", "enum": ["ABSENT", "PRESENT", "CANNOT_ASSESS"]} for n in CHECKS}}}}


def _ask(system: str, image: bytes, schema: dict, max_tokens: int) -> tuple[dict | None, Decimal, str | None, bool]:
    """One Sol call (Bedrock) with a strict JSON answer. Returns (answer, cost, error, called)."""
    return appearance.ask_bedrock(system, [image], schema["json_schema"]["schema"], max_tokens)


def _jpeg(img) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _open(data: bytes):
    from PIL import Image, ImageOps
    return ImageOps.exif_transpose(Image.open(io.BytesIO(data)))


def crop_hands(photo: bytes, boxes: list[dict]) -> tuple[bytes, bytes] | None:
    """(crop, mirrored crop) around all hands, padded and enlarged; None if the boxes are unusable."""
    from PIL import Image, ImageOps
    img = _open(photo)
    w, h = img.size
    ok = [b for b in boxes if all(isinstance(b.get(k), (int, float)) for k in ("x0", "y0", "x1", "y1"))
          and 0 <= b["x0"] < b["x1"] <= 1 and 0 <= b["y0"] < b["y1"] <= 1]
    if not ok:
        return None
    x0, y0 = min(b["x0"] for b in ok), min(b["y0"] for b in ok)
    x1, y1 = max(b["x1"] for b in ok), max(b["y1"] for b in ok)
    px, py = (x1 - x0) * PAD, (y1 - y0) * PAD
    box = (max(0, int((x0 - px) * w)), max(0, int((y0 - py) * h)), min(w, int((x1 + px) * w)), min(h, int((y1 + py) * h)))
    if box[2] - box[0] < 16 or box[3] - box[1] < 16:
        return None
    crop = img.crop(box)
    scale = CROP_LONG_SIDE / max(crop.size)
    crop = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))), Image.LANCZOS)
    return _jpeg(crop), _jpeg(ImageOps.mirror(crop))


def combine(a: dict | None, b: dict | None) -> dict:
    """Two looks -> one answer per check: FAIL only if both say PRESENT; PASS only if both say ABSENT."""
    out = {}
    for n in CHECKS:
        va, vb = (a or {}).get(n), (b or {}).get(n)
        v = "FAIL" if va == vb == "PRESENT" else "PASS" if va == vb == "ABSENT" else "CANNOT_ASSESS"
        out[n] = {"raw_verdict": v, "verdict": v, "confidence": None, "review_only": False, "looks": [va, vb]}
    return out


def score(close: bytes | None, full: bytes | None) -> dict:
    """The nails record for one selfie (stored as models["nails-1"])."""
    rec = {"version": VERSION, "api_called": False, "status": "ok", "error": None, "crop": None,
           "answers": combine(None, None), "cost_usd": "0"}
    cost = Decimal(0)
    for photo, which in ((close, "close"), (full, "full")):
        if not photo:
            continue
        try:
            small = _open(photo)
            small.thumbnail((768, 768))
            found, c, err, called = _ask(LOCATE_INSTRUCTIONS, _jpeg(small), _LOCATE_SCHEMA, 400)
        except Exception:
            found, c, err, called = None, Decimal(0), "PHOTO_UNREADABLE", False
        cost += c
        rec["api_called"] = rec["api_called"] or called
        if err:
            rec["error"] = err
            continue
        crops = crop_hands(photo, (found or {}).get("hands") or [])
        if not crops:
            continue
        rec["crop"] = which
        a, ca, ea, _ = _ask(INSTRUCTIONS, crops[0], _SCHEMA, 300)
        b, cb, eb, _ = _ask(INSTRUCTIONS, crops[1], _SCHEMA, 300)
        cost += ca + cb
        rec["api_called"] = True
        rec["error"] = ea or eb
        rec["answers"] = combine(a, b)
        break
    if rec["crop"] is None:
        rec["answers"].pop("jw_ring")  # no hands seen: the main rubric's ring answer stands
    if rec["error"] and rec["crop"] is None:
        rec["status"] = "error"
    rec["cost_usd"] = format(cost, "f")
    return rec
