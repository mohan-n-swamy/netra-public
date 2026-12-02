"""GPT-4o Vision scorer — cache-optimised, JSON-strict, retry-safe, 2-pass.

Call shape (the bit that makes caching work):
    messages = [
        {"role": "system",  "content": STATIC_RUBRIC_PREFIX},   # cached prefix
        {"role": "user",    "content": [ {image A}, {image B},   # dynamic suffix
                                          {tiny per-call instruction} ]},
    ]
The system message is byte-identical across all calls; OpenAI caches it and bills
the cached portion at 50%. No per-employee data is ever placed before the images.

2-pass verify: a clean (all-PASS, confident) result is committed after pass 1.
Any FAIL — or any reason flagged low-confidence — triggers ONE focused re-check of
just the contested cells. If the two passes disagree, the cell is downgraded to
CANNOT_ASSESS and the submission routed to the review queue (handled by caller).

COST DECISIONS (llm-cost-hygiene matrix, walked 2026-06-17 — OpenAI GPT-4o):
  1. Prefix cache: OpenAI auto-caches the static system prefix (>=1024 tok exact
     match, 50% off). No explicit cache_control param (that's Anthropic). We keep
     STATIC_RUBRIC_PREFIX byte-identical + images last. ENGAGED.
  2. Batch API: the twice-daily run is UNATTENDED — nobody waits. The cheap path
     is the OpenAI Batch API (extra 50% off, 24h SLA). `build_batch_request()`
     below emits one JSONL line per submission for that path; the scheduler
     submits the batch and polls. This synchronous VisionChecker is the
     FALLBACK / single-photo / E2E-test path only. (# DESCRIPTIVE: reasons are
     prose, one call per image — correct, not batchable into one prompt.)
  3. Closed-set output: verdicts are a 3-value enum -> json_schema with strict
     enums (RESPONSE_SCHEMA) instead of free json_object -> fewer parse failures,
     fewer wasted retries.
  4. Thinking: N/A for GPT-4o. temperature=0 for determinism + stable cache.
  5. Tier: GPT-4o locked by user; >98% needs the strong vision model. Revisit
     down-tiering per-cell only if the backtest proves headroom.
"""
from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openai import OpenAI
from openai import APIError, APITimeoutError, RateLimitError

from netra.config import CONFIG, VISION_CELLS
from netra.rubric import STATIC_RUBRIC_PREFIX, prefix_fingerprint

_VALID = {"PASS", "FAIL", "CANNOT_ASSESS"}
_MAX_RETRIES = 3
_BACKOFF_BASE = 2.0  # seconds: 2, 4, 8


def _cell_prop() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["PASS", "FAIL", "CANNOT_ASSESS"]},
            "reason": {"type": "string"},
        },
        "required": ["verdict", "reason"],
        "additionalProperties": False,
    }


# Closed-set output -> strict json_schema with enums (cost-hygiene matrix #3).
# Constrains verdicts to the 3 valid values at decode time -> fewer parse retries.
RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "grooming_audit",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "gender": {"type": "string", "enum": ["male", "female", "unknown"]},
                "gender_confidence": {"type": "number"},
                **{c: _cell_prop() for c in VISION_CELLS},
                "remark": {"type": "string"},
            },
            "required": ["gender", "gender_confidence", *VISION_CELLS, "remark"],
            "additionalProperties": False,
        },
    },
}

# Built once. Asserts the prefix never drifts within a process.
_PREFIX_FP = prefix_fingerprint()


@dataclass
class VisionResult:
    gender: str = "unknown"
    gender_confidence: float = 0.0
    cells: dict[str, str] = field(default_factory=dict)      # cell -> verdict
    reasons: dict[str, str] = field(default_factory=dict)
    remark: str = ""
    vision_calls: int = 0
    cached_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    pass2_disagreements: list[str] = field(default_factory=list)

    @property
    def has_fail(self) -> bool:
        return any(v == "FAIL" for v in self.cells.values())

    @property
    def has_cannot_assess(self) -> bool:
        return any(v == "CANNOT_ASSESS" for v in self.cells.values())


class VisionChecker:
    def __init__(self, client: OpenAI | None = None, breaker: "SpendBreaker | None" = None) -> None:
        self._client = client or OpenAI(api_key=CONFIG.openai_key())
        self._model = CONFIG.openai_model
        # Hard guard: the cached prefix must be the one we fingerprinted.
        assert prefix_fingerprint() == _PREFIX_FP, "rubric prefix drifted at runtime"
        # Daily spend circuit breaker — every paid call reserves budget first.
        # Injected for tests; otherwise built from config (no-op if no cap set).
        if breaker is not None:
            self._breaker = breaker
        else:
            from netra.spend_quota import SpendBreaker, init_budget_table
            init_budget_table(CONFIG.database_path)
            self._breaker = SpendBreaker(
                db_path=CONFIG.database_path,
                limit_calls=CONFIG.daily_vision_call_cap,
                limit_usd=CONFIG.daily_vision_spend_cap_usd,
                default_call_cost=CONFIG.vision_call_cost_estimate_usd,
            )

    # ----------------------------------------------------------------- #
    # public
    # ----------------------------------------------------------------- #
    def score(
        self,
        full_body_path: str | Path,
        nails_path: str | Path,
        *,
        low_conf_threshold: float = 0.6,
    ) -> VisionResult:
        """Score one submission. Conditional 2nd pass on FAIL / low-confidence.

        Raises OverBudget (from the spend breaker) if the daily cap is exhausted;
        the caller routes the submission to the review queue. The breaker
        reserves budget BEFORE each paid call and refunds it if the call throws.
        """
        from netra.spend_quota import OverBudget  # noqa: F401  (re-exported for callers)

        result = self._reserved_pass(full_body_path, nails_path)

        contested = self._contested_cells(result, low_conf_threshold)
        if not contested:
            return result  # clean + confident -> 1 call only (cost win)

        verify = self._reserved_pass(
            full_body_path, nails_path, focus_cells=contested
        )
        result.vision_calls += verify.vision_calls
        result.cached_tokens += verify.cached_tokens
        result.prompt_tokens += verify.prompt_tokens
        result.completion_tokens += verify.completion_tokens

        # Reconcile contested cells: agree -> keep; disagree -> CANNOT_ASSESS.
        for cell in contested:
            v1, v2 = result.cells.get(cell), verify.cells.get(cell)
            if v2 is None:
                continue
            if v1 == v2:
                result.reasons[cell] = verify.reasons.get(cell, result.reasons.get(cell, ""))
            else:
                result.cells[cell] = "CANNOT_ASSESS"
                result.reasons[cell] = f"pass-disagreement ({v1} vs {v2})"
                result.pass2_disagreements.append(cell)
        result.remark = self._build_remark(result)
        return result

    # ----------------------------------------------------------------- #
    # internals
    # ----------------------------------------------------------------- #
    def _one_pass(
        self,
        full_body_path: str | Path,
        nails_path: str | Path,
        focus_cells: list[str] | None = None,
    ) -> VisionResult:
        messages = self._build_messages(full_body_path, nails_path, focus_cells)
        raw, usage = self._call_with_retry(messages)
        return self._parse(raw, usage)

    def _reserved_pass(
        self,
        full_body_path: str | Path,
        nails_path: str | Path,
        focus_cells: list[str] | None = None,
    ) -> VisionResult:
        """One paid pass, gated by the daily spend breaker.

        Reserve budget BEFORE the call (raises OverBudget if capped). If the
        paid call itself throws, refund the reservation — the money wasn't spent,
        so the budget shouldn't be debited. This keeps worst-case overshoot at
        the design's 1-call bound even across retries/failures.
        """
        breaker = getattr(self, "_breaker", None)
        if breaker is None:
            # No breaker wired (e.g. a test fake that bypasses __init__) → no gate.
            return self._one_pass(full_body_path, nails_path, focus_cells)
        breaker.reserve()
        try:
            return self._one_pass(full_body_path, nails_path, focus_cells)
        except Exception:
            breaker.refund()
            raise

    def _build_messages(
        self,
        full_body_path: str | Path,
        nails_path: str | Path,
        focus_cells: list[str] | None,
    ) -> list[dict[str, Any]]:
        # Dynamic per-call instruction. Kept SHORT and placed AFTER the images so
        # it never pollutes the cached prefix. Pass-2 narrows the ask.
        if focus_cells:
            tail = (
                "Re-examine ONLY these attributes and confirm or correct your "
                f"earlier judgement: {', '.join(focus_cells)}. Return the full "
                "JSON object with all eight attributes; for non-listed ones you "
                "may repeat your earlier verdict."
            )
        else:
            tail = "Score all eight attributes for this submission. Return the JSON object."

        return [
            {"role": "system", "content": STATIC_RUBRIC_PREFIX},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "FULL-BODY photo:"},
                    {"type": "image_url", "image_url": {"url": _data_url(full_body_path), "detail": "high"}},
                    {"type": "text", "text": "HANDS/NAILS close-up photo:"},
                    {"type": "image_url", "image_url": {"url": _data_url(nails_path, upscale=2.0), "detail": "high"}},
                    {"type": "text", "text": tail},
                ],
            },
        ]

    def _call_with_retry(self, messages: list[dict[str, Any]]) -> tuple[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(_MAX_RETRIES):
            try:
                resp = self._client.chat.completions.create(
                    model=self._model,
                    messages=messages,
                    temperature=0,                       # determinism = stable cache + repeatable audit
                    response_format=RESPONSE_SCHEMA,      # strict enums (cost-hygiene #3)
                    max_tokens=900,
                )
                return resp.choices[0].message.content or "", resp.usage
            except (RateLimitError, APITimeoutError, APIError) as exc:
                last_exc = exc
                if attempt < _MAX_RETRIES - 1:
                    time.sleep(_BACKOFF_BASE ** (attempt + 1))
        raise RuntimeError(f"OpenAI vision call failed after {_MAX_RETRIES} attempts: {last_exc}")

    @staticmethod
    def _parse(raw: str, usage: Any) -> VisionResult:
        res = VisionResult(vision_calls=1)
        if usage is not None:
            res.prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
            res.completion_tokens = getattr(usage, "completion_tokens", 0) or 0
            details = getattr(usage, "prompt_tokens_details", None)
            res.cached_tokens = getattr(details, "cached_tokens", 0) or 0 if details else 0

        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            # Graceful: unparseable -> all cells CANNOT_ASSESS, route to review.
            res.cells = {c: "CANNOT_ASSESS" for c in VISION_CELLS}
            res.reasons = {c: "model returned unparseable JSON" for c in VISION_CELLS}
            res.remark = "vision JSON parse failure"
            return res

        res.gender = str(data.get("gender", "unknown")).lower()
        try:
            res.gender_confidence = float(data.get("gender_confidence", 0.0))
        except (TypeError, ValueError):
            res.gender_confidence = 0.0

        for cell in VISION_CELLS:
            entry = data.get(cell, {})
            verdict = str(entry.get("verdict", "CANNOT_ASSESS")).upper() if isinstance(entry, dict) else "CANNOT_ASSESS"
            if verdict not in _VALID:
                verdict = "CANNOT_ASSESS"
            res.cells[cell] = verdict
            # coerce to str — model may emit null/number for reason (codex bug)
            raw_reason = entry.get("reason") if isinstance(entry, dict) else None
            res.reasons[cell] = str(raw_reason or "")[:120]

        res.remark = str(data.get("remark", "")) or VisionChecker._build_remark(res)
        return res

    @staticmethod
    def _contested_cells(result: VisionResult, low_conf: float) -> list[str]:
        contested = [c for c, v in result.cells.items() if v == "FAIL"]
        # gender ambiguity makes the gender-branched cells low-confidence
        if result.gender_confidence < low_conf or result.gender == "unknown":
            for c in ("hair_groomed", "clean_shave"):
                if c not in contested and result.cells.get(c) != "CANNOT_ASSESS":
                    contested.append(c)
        return contested

    @staticmethod
    def _build_remark(result: VisionResult) -> str:
        bits = [
            result.reasons.get(c, c)
            for c, v in result.cells.items()
            if v in ("FAIL", "CANNOT_ASSESS") and result.reasons.get(c)
        ]
        return "; ".join(bits)


def build_batch_request(
    custom_id: str,
    full_body_path: str | Path,
    nails_path: str | Path,
    model: str | None = None,
) -> dict[str, Any]:
    """One line of an OpenAI Batch API JSONL file (cost-hygiene matrix #2).

    The scheduler writes these to a .jsonl, uploads it, creates a batch, polls,
    then feeds each response body through `VisionChecker._parse`. Same prefix +
    schema as the sync path, so caching + enum constraints still apply, plus the
    extra 50% Batch discount. `custom_id` = f"{employee_id}|{date}|p1".
    """
    msgs = [
        {"role": "system", "content": STATIC_RUBRIC_PREFIX},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "FULL-BODY photo:"},
                {"type": "image_url", "image_url": {"url": _data_url(full_body_path), "detail": "high"}},
                {"type": "text", "text": "HANDS/NAILS close-up photo:"},
                {"type": "image_url", "image_url": {"url": _data_url(nails_path, upscale=2.0), "detail": "high"}},
                {"type": "text", "text": "Score all eight attributes for this submission. Return the JSON object."},
            ],
        },
    ]
    return {
        "custom_id": custom_id,
        "method": "POST",
        "url": "/v1/chat/completions",
        "body": {
            "model": model or CONFIG.openai_model,
            "messages": msgs,
            "temperature": 0,
            "response_format": RESPONSE_SCHEMA,
            "max_tokens": 900,
        },
    }


def parse_batch_body(raw_json: str, usage: Any = None) -> VisionResult:
    """Parse a Batch API response body (reuses the sync parser, now static)."""
    return VisionChecker._parse(raw_json, usage)


def _data_url(path: str | Path, upscale: float = 1.0) -> str:
    """Base64 data URL for an image. upscale>1 enlarges (LANCZOS) BEFORE sending —
    used on the face/nails close-up so faint stubble + nail edges fill more pixels
    inside detail:high's tiling. Verified: 2x upscale fixed 7/12 beard-misses vs
    2/12 with the prompt change alone (2026-06-24). Full-body stays 1.0."""
    p = Path(path)
    if upscale and upscale != 1.0:
        from PIL import Image
        import io
        im = Image.open(p)
        im = im.resize((int(im.width * upscale), int(im.height * upscale)), Image.LANCZOS)
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=95)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    ext = p.suffix.lower().lstrip(".") or "jpeg"
    mime = "jpeg" if ext in ("jpg", "jpeg") else ext
    return f"data:image/{mime};base64,{b64}"
