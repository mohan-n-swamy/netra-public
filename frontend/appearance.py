"""One shared appearance rubric, two independent model assessments; never penalties.

Auth: OpenAI models use OPENAI_API_KEY; Bedrock models use the pod's IAM role
(IRSA) through the default AWS credential chain. Caller owns deduplication and
spend reservation. All 23 checks share one original-image request; no retries
or image enlargement.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path


_REGISTRY = json.loads(Path(__file__).with_name("appearance_questions.json.example").read_text())
RUBRIC_VERSION = _REGISTRY["rubric_version"]
QUESTIONS = _REGISTRY["questions"]
FIXED_MESSAGES = _REGISTRY["fixed_messages"]
REVIEW_ONLY_CODES = frozenset(_REGISTRY["review_only_codes"])
INSTRUCTIONS = "\n\n".join(_REGISTRY["instructions"])
_NAMES = tuple(q["name"] for q in QUESTIONS)
_VERDICTS = {"ABSENT": "PASS", "PRESENT": "FAIL", "CANNOT_ASSESS": "CANNOT_ASSESS"}

# Paired audit = one model from each slot. Newest model first; older names stay
# valid so stored history keeps its own label.
SOL_MODEL = "gpt-6.1-sol"
DECISIONS_MODEL = "gpt-6-luna"
SLOT_MODELS = {"chat": (SOL_MODEL, "gpt-4o"), "decisions": (DECISIONS_MODEL,)}
PAIR = (SLOT_MODELS["chat"][0], SLOT_MODELS["decisions"][0])
MODEL_LABELS = {SOL_MODEL: "GPT-6.1 Sol", "gpt-4o": "GPT-4o", DECISIONS_MODEL: "Decisions"}

# Bedrock model -> modelId. Production points this at the app=netra application
# inference profile ARN so AWS billing attributes the spend to Netra.
BEDROCK_MODELS = {SOL_MODEL: os.getenv("NETRA_BEDROCK_SOL_MODEL_ID") or "global.openai.gpt-6.1-sol"}
BEDROCK_REGION = os.getenv("NETRA_BEDROCK_REGION") or os.getenv("AWS_REGION") or "ap-south-1"
# USD per 1M tokens (input, cache read, cache write, output), Bedrock global, 2026-11-25.
# Feeds the per-audit cost shown in reports only; budgets and alerts are AWS Budgets.
_BEDROCK_PRICES = {SOL_MODEL: (Decimal("2.00"), Decimal("0.10"), Decimal("2.50"), Decimal("10.00"))}
_MODELS = {"gpt-4o", DECISIONS_MODEL, *BEDROCK_MODELS}
# Provisional review threshold, not a calibrated probability of correctness.
CONFIDENCE_THRESHOLD = 0.90
_QUOTA_REASONS = {
    "credit_balance_exhausted": "OPENAI_CREDIT_BALANCE_EXHAUSTED",
    "organization_spend_limit_exceeded": "OPENAI_ORGANIZATION_SPEND_LIMIT_EXCEEDED",
    "project_spend_limit_exceeded": "OPENAI_PROJECT_SPEND_LIMIT_EXCEEDED",
    "organization_usage_limit_exceeded": "OPENAI_ORGANIZATION_USAGE_LIMIT_EXCEEDED",
}
# AccessDenied is what the AWS Budgets deny action produces at the monthly cap.
_BEDROCK_LIMITS = {
    "ThrottlingException": "BEDROCK_THROTTLED",
    "ServiceQuotaExceededException": "BEDROCK_QUOTA_EXCEEDED",
    "AccessDeniedException": "BEDROCK_ACCESS_DENIED",
    "ServiceUnavailableException": "BEDROCK_UNAVAILABLE",
    "ModelNotReadyException": "BEDROCK_UNAVAILABLE",
}
PROVIDER_LIMIT_ERRORS = frozenset({"OPENAI_HTTP_429", "OPENAI_INSUFFICIENT_QUOTA", *_QUOTA_REASONS.values(),
                                   *_BEDROCK_LIMITS.values()})


def slot_of(model: str) -> str | None:
    return next((slot for slot, names in SLOT_MODELS.items() if model in names), None)


def slot_model(present, slot: str) -> str | None:
    """The newest model of a slot among the given model names."""
    return next((name for name in SLOT_MODELS[slot] if name in present), None)


def needs_openai_key(model: str) -> bool:
    return model not in BEDROCK_MODELS


def request_fingerprint(full_bytes: bytes | None, nails_bytes: bytes | None) -> str:
    """Model-independent evidence identity; preserve image roles and missing slots."""
    material = {
        "rubric_version": RUBRIC_VERSION, "instructions": INSTRUCTIONS,
        "questions": QUESTIONS,
        "images": [hashlib.sha256(data).hexdigest() if data else None
                   for data in (full_bytes, nails_bytes)],
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


def _image_format(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    raise ValueError("UNSUPPORTED_IMAGE")


def _image_url(data: bytes) -> str:
    return f"data:image/{_image_format(data)};base64,{base64.b64encode(data).decode('ascii')}"


def _request(full: bytes | None, nails: bytes | None, model: str) -> tuple[str, dict]:
    photos = []
    for label, data in (("FULL-BODY PHOTO", full), ("HANDS/FACE PHOTO (may not show the face)", nails)):
        photos.append({"type": "input_text", "text": label + (":" if data else ": MISSING. Assess only regions visible in the available photo.")})
        if data:
            photos.append({"type": "input_image", "image_url": _image_url(data), "detail": "high"})
    if model == "gpt-6-luna":
        return "decisions", {
            "model": model,
            "input": [{"role": "user", "content": [{"type": "input_text", "text": INSTRUCTIONS}] + photos}],
            "questions": QUESTIONS,
        }
    content = [({"type": "text", "text": p["text"]} if p["type"] == "input_text" else
                {"type": "image_url", "image_url": {"url": p["image_url"], "detail": "high"}}) for p in photos]
    schema = {
        "type": "object", "additionalProperties": False,
        "properties": {name: {"type": "string", "enum": list(_VERDICTS)} for name in _NAMES},
        "required": list(_NAMES),
    }
    # Static rubric precedes photos for automatic prefix caching. No self-rated confidence.
    return "chat/completions", {
        "model": model, "temperature": 0, "max_tokens": 1400,
        "messages": [
            {"role": "system", "content": INSTRUCTIONS + "\n\n" + json.dumps(QUESTIONS, sort_keys=True)},
            {"role": "user", "content": content},
        ],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "netra_appearance", "strict": True, "schema": schema,
        }},
    }


_TOOL = "netra_appearance"


def _bedrock_request(full: bytes | None, nails: bytes | None, model: str) -> dict:
    content = []
    for label, data in (("FULL-BODY PHOTO", full), ("HANDS/FACE PHOTO (may not show the face)", nails)):
        content.append({"text": label + (":" if data else ": MISSING. Assess only regions visible in the available photo.")})
        if data:
            content.append({"image": {"format": _image_format(data), "source": {"bytes": data}}})
    schema = {
        "type": "object", "additionalProperties": False,
        "properties": {name: {"type": "string", "enum": list(_VERDICTS)} for name in _NAMES},
        "required": list(_NAMES),
    }
    # Same static-first order as chat for prompt caching. These models reject temperature.
    return {
        "modelId": BEDROCK_MODELS[model],
        "system": [{"text": INSTRUCTIONS + "\n\n" + json.dumps(QUESTIONS, sort_keys=True)}],
        "messages": [{"role": "user", "content": content}],
        "toolConfig": {"tools": [{"toolSpec": {"name": _TOOL, "description": "Record exactly one answer per question.",
                                               "inputSchema": {"json": schema}}}],
                       "toolChoice": {"tool": {"name": _TOOL}}},
        "inferenceConfig": {"maxTokens": 1400},
    }


_bedrock_lock = threading.Lock()
_bedrock_client = None


def _bedrock():
    global _bedrock_client
    with _bedrock_lock:
        if _bedrock_client is None:
            import boto3
            from botocore.config import Config
            _bedrock_client = boto3.client("bedrock-runtime", region_name=BEDROCK_REGION, config=Config(
                connect_timeout=10, read_timeout=90, retries={"max_attempts": 1, "mode": "standard"}))
        return _bedrock_client


def ask_bedrock(system: str, parts: list, schema: dict, max_tokens: int,
                model: str = SOL_MODEL) -> tuple[dict | None, Decimal, str | None, bool]:
    """One forced-JSON Bedrock call; parts are text (str) and photos (bytes).

    Returns (answer, cost_usd, error, reached_bedrock)."""
    try:
        content = [{"text": p} if isinstance(p, str) else
                   {"image": {"format": _image_format(p), "source": {"bytes": p}}} for p in parts]
    except ValueError:
        return None, Decimal(0), "UNSUPPORTED_IMAGE", False
    request = {
        "modelId": BEDROCK_MODELS[model], "system": [{"text": system}],
        "messages": [{"role": "user", "content": content}],
        "toolConfig": {"tools": [{"toolSpec": {"name": "answer", "description": "Record the answer.",
                                               "inputSchema": {"json": schema}}}],
                       "toolChoice": {"tool": {"name": "answer"}}},
        "inferenceConfig": {"maxTokens": max_tokens},
    }
    try:
        body = _bedrock().converse(**request)
    except Exception as exc:
        error, reached = _bedrock_error(exc)
        return None, Decimal(0), error, reached
    cost = Decimal(_bedrock_usage_and_cost(body, model)[1])
    if body.get("stopReason") != "tool_use":
        return None, cost, "INCOMPLETE_RESPONSE", True
    try:
        tools = [b["toolUse"] for b in body["output"]["message"]["content"] if "toolUse" in b]
    except (KeyError, TypeError):
        tools = []
    if len(tools) != 1 or not isinstance(tools[0].get("input"), dict):
        return None, cost, "INVALID_ANSWER", True
    return tools[0]["input"], cost, None, True


def _empty_answer(name: str, error: str | None = None) -> dict:
    return {"raw_verdict": "CANNOT_ASSESS", "verdict": "CANNOT_ASSESS", "confidence": None,
            "review_required": True, "review_only": name in REVIEW_ONLY_CODES, "error": error}


def _probability(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1


def _decisions_answers(response: dict) -> tuple[dict, str | None]:
    answers = {name: _empty_answer(name, "MISSING_ANSWER") for name in _NAMES}
    raw = response.get("answers")
    if not isinstance(raw, list):
        return answers, "INVALID_ANSWERS"
    seen = set()
    for item in raw:
        if not isinstance(item, dict) or item.get("name") not in answers:
            return {name: _empty_answer(name, "UNKNOWN_ANSWER") for name in _NAMES}, "UNKNOWN_ANSWER"
        name = item["name"]
        if name in seen:
            answers[name] = _empty_answer(name, "DUPLICATE_ANSWER")
            continue
        seen.add(name)
        if item.get("type") == "refusal":
            answers[name] = _empty_answer(name, "REFUSAL")
            continue
        choice, confidence = item.get("choice"), item.get("confidence")
        if item.get("type") != "choice" or not isinstance(choice, str) or choice not in _VERDICTS or not _probability(confidence):
            answers[name] = _empty_answer(name, "INVALID_ANSWER")
            continue
        probabilities = item.get("probabilities")
        if probabilities is not None:
            valid = isinstance(probabilities, list) and len(probabilities) == 3
            valid = valid and all(isinstance(p, dict) and isinstance(p.get("value"), str)
                                  and p["value"] in _VERDICTS and _probability(p.get("probability")) for p in probabilities)
            valid = valid and len({p["value"] for p in probabilities}) == 3
            valid = valid and abs(sum(p["probability"] for p in probabilities) - 1) <= 0.02
            if not valid:
                answers[name] = _empty_answer(name, "INVALID_PROBABILITIES")
                continue
        raw_verdict = _VERDICTS[choice]
        verdict = raw_verdict if confidence >= CONFIDENCE_THRESHOLD else "CANNOT_ASSESS"
        answers[name] = {"raw_verdict": raw_verdict, "verdict": verdict, "confidence": confidence,
                         "review_required": raw_verdict != "PASS" or verdict != "PASS",
                         "review_only": name in REVIEW_ONLY_CODES, "error": None}
        if probabilities is not None:
            answers[name]["probabilities"] = probabilities
    return answers, "INVALID_ANSWERS" if any(a["error"] for a in answers.values()) else None


def _chat_answers(response: dict) -> tuple[dict, str | None]:
    answers = {name: _empty_answer(name, "MISSING_ANSWER") for name in _NAMES}
    try:
        choice = response["choices"][0]
        if choice["message"].get("refusal"):
            return {name: _empty_answer(name, "REFUSAL") for name in _NAMES}, "REFUSAL"
        if choice.get("finish_reason") != "stop":
            return answers, "INCOMPLETE_RESPONSE"
        duplicates = set()

        def unique_pairs(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    duplicates.add(key)
                obj[key] = value
            return obj

        raw = json.loads(choice["message"]["content"], object_pairs_hook=unique_pairs)
        return _plain_answers(answers, raw, duplicates)
    except (KeyError, IndexError, TypeError, ValueError):
        return answers, "INVALID_RESPONSE"


def _plain_answers(answers: dict, raw, duplicates=frozenset()) -> tuple[dict, str | None]:
    """ABSENT/PRESENT/CANNOT_ASSESS per question, no confidence (chat and Bedrock models)."""
    if not isinstance(raw, dict) or set(raw) - set(_NAMES):
        return answers, "UNKNOWN_ANSWER"
    for name, value in raw.items():
        if name in duplicates:
            answers[name] = _empty_answer(name, "DUPLICATE_ANSWER")
        elif not isinstance(value, str) or value not in _VERDICTS:
            answers[name] = _empty_answer(name, "INVALID_ANSWER")
        else:
            verdict = _VERDICTS[value]
            answers[name] = {"raw_verdict": verdict, "verdict": verdict, "confidence": None,
                             "review_required": verdict != "PASS", "review_only": name in REVIEW_ONLY_CODES, "error": None}
    return answers, "INVALID_ANSWERS" if any(a["error"] for a in answers.values()) else None


def _bedrock_answers(response: dict) -> tuple[dict, str | None]:
    answers = {name: _empty_answer(name, "MISSING_ANSWER") for name in _NAMES}
    stop = response.get("stopReason")
    if stop in ("content_filtered", "guardrail_intervened"):
        return {name: _empty_answer(name, "REFUSAL") for name in _NAMES}, "REFUSAL"
    if stop != "tool_use":
        return answers, "INCOMPLETE_RESPONSE"
    try:
        tools = [b["toolUse"] for b in response["output"]["message"]["content"] if "toolUse" in b]
    except (KeyError, TypeError):
        return answers, "INVALID_RESPONSE"
    tools = [t for t in tools if isinstance(t, dict) and t.get("name") == _TOOL]
    if len(tools) != 1:
        return answers, "INVALID_RESPONSE"
    return _plain_answers(answers, tools[0].get("input"))


def _bedrock_usage_and_cost(response: dict, model: str) -> tuple[dict, str, bool]:
    raw = response.get("usage")
    raw = raw if isinstance(raw, dict) else {}
    values = [raw.get(k, 0) for k in ("inputTokens", "cacheReadInputTokens", "cacheWriteInputTokens", "outputTokens")]
    known = "inputTokens" in raw and "outputTokens" in raw and all(type(v) is int and v >= 0 for v in values)
    inp, read, write, out = [v if type(v) is int and v >= 0 else 0 for v in values]
    usage = {"input_tokens": inp + read + write, "output_tokens": out, "cached_tokens": read}
    cost = sum(Decimal(n) * p for n, p in zip((inp, read, write, out), _BEDROCK_PRICES[model])) / 1_000_000
    return usage, format(cost, "f"), known


def _bedrock_error(exc: Exception) -> tuple[str, bool]:
    """(allowlisted error code, whether the request reached Bedrock)."""
    code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code")
    if code:
        if code in _BEDROCK_LIMITS:
            return _BEDROCK_LIMITS[code], True
        return ("BEDROCK_VALIDATION" if code == "ValidationException" else "BEDROCK_REQUEST_FAILED"), True
    if type(exc).__name__ in ("NoCredentialsError", "PartialCredentialsError", "CredentialRetrievalError"):
        return "BEDROCK_CREDENTIALS_MISSING", False
    if isinstance(exc, ImportError):
        return "BEDROCK_SDK_MISSING", False
    return "BEDROCK_REQUEST_FAILED", True


def _usage_and_cost(response: dict, model: str) -> tuple[dict, str, bool]:
    raw = response.get("usage")
    raw = raw if isinstance(raw, dict) else {}
    input_key, output_key = ("input_tokens", "output_tokens") if model == "gpt-6-luna" else ("prompt_tokens", "completion_tokens")
    details = raw.get(input_key + "_details")
    cached = details.get("cached_tokens", 0) if isinstance(details, dict) else 0
    values = [raw.get(input_key), raw.get(output_key), cached]
    known = all(type(v) is int and v >= 0 for v in values)
    inp, out, cached = [v if type(v) is int and v >= 0 else 0 for v in values]
    cached = min(cached, inp)
    usage = {"input_tokens": inp, "output_tokens": out, "cached_tokens": cached}
    # Verified 2026-10-09: developers.openai.com/api/docs/guides/decisions
    # and /api/docs/models/gpt-4o. Standard global endpoint; no regional uplift.
    if model == "gpt-6-luna":
        cost = Decimal(inp) * Decimal("0.10") / 1_000_000
    else:
        cost = (Decimal(inp - cached) * Decimal("2.50") + Decimal(cached) * Decimal("1.25")
                + Decimal(out) * Decimal("10.00")) / 1_000_000
    return usage, format(cost, "f"), known


def score_pair(full_bytes: bytes | None, nails_bytes: bytes | None, model: str, *, api_key: str | None = None) -> dict:
    """Assess available photos; all failures and uncertainty require human review.

    usage_known=False means cost_usd is only the known charge, never proof of zero
    billing. Caller must reserve a budget before calling and reconcile unknown usage.
    """
    if model not in _MODELS:
        raise ValueError("Unsupported appearance model")
    if any(data is not None and not isinstance(data, bytes) for data in (full_bytes, nails_bytes)):
        raise TypeError("Photos must be bytes or None")
    started = time.monotonic()
    missing = not full_bytes or not nails_bytes
    result = {
        "model": model, "rubric_version": RUBRIC_VERSION,
        "status": "missing_photos" if missing else "ok",
        "answers": {name: _empty_answer(name) for name in _NAMES},
        "overall_status": "CANNOT_ASSESS", "review_required": True, "api_called": False,
        "usage": {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0},
        "usage_known": True, "cost_usd": "0", "latency_ms": 0, "error": None,
        "request_fingerprint": request_fingerprint(full_bytes, nails_bytes),
    }
    if not full_bytes and not nails_bytes:
        return result
    if model in BEDROCK_MODELS:
        _score_bedrock(result, full_bytes, nails_bytes, model, missing)
        result["latency_ms"] = round((time.monotonic() - started) * 1000)
        return result
    key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY")
    if not key:
        result.update(status="error", error="OPENAI_API_KEY_MISSING")
        return result
    try:
        endpoint, payload = _request(full_bytes, nails_bytes, model)
        request = urllib.request.Request("https://api.openai.com/v1/" + endpoint,
                                         data=json.dumps(payload).encode(), method="POST",
                                         headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        result["usage_known"] = False
        result["api_called"] = True
        with urllib.request.urlopen(request, timeout=90) as response:
            body = json.load(response)
        if not isinstance(body, dict):
            raise ValueError("INVALID_RESPONSE")
        result["usage"], result["cost_usd"], result["usage_known"] = _usage_and_cost(body, model)
        result["answers"], result["error"] = (_decisions_answers(body) if model == "gpt-6-luna" else _chat_answers(body))
        _finish(result, missing)
    except urllib.error.HTTPError as exc:
        result.update(status="error", error=f"OPENAI_HTTP_{exc.code}")
        try:
            body = json.loads(exc.read(16384))
            detail = body.get("error") if isinstance(body, dict) else None
            if isinstance(detail, dict):
                code = detail.get("code")
                if isinstance(code, str) and code in _QUOTA_REASONS:
                    result["error"] = _QUOTA_REASONS[code]
                elif any(detail.get(k) == "insufficient_quota" for k in ("type", "code")):
                    result["error"] = "OPENAI_INSUFFICIENT_QUOTA"
        except (OSError, ValueError, TypeError, RecursionError, http.client.HTTPException):
            pass  # Optional allowlisted diagnostic; never persist raw error bodies.
        exc.close()
    except (OSError, ValueError, TypeError, http.client.HTTPException) as exc:
        # Never expose provider bodies, photo data, request headers, or exception text.
        result.update(status="error", error="INVALID_RESPONSE" if isinstance(exc, (ValueError, TypeError)) else "OPENAI_REQUEST_FAILED")
    result["latency_ms"] = round((time.monotonic() - started) * 1000)
    return result


def _finish(result: dict, missing: bool) -> None:
    if result["error"]:
        result["status"] = "error"
    result["review_required"] = bool(missing or any(a["review_required"] for a in result["answers"].values()))
    eligible_fail = any(a["verdict"] == "FAIL" and not a["review_only"] for a in result["answers"].values())
    result["overall_status"] = "FAIL" if eligible_fail else ("CANNOT_ASSESS" if result["review_required"] else "PASS")


def _score_bedrock(result: dict, full: bytes | None, nails: bytes | None, model: str, missing: bool) -> None:
    try:
        request = _bedrock_request(full, nails, model)
    except ValueError:
        result.update(status="error", error="INVALID_RESPONSE")
        return
    result["usage_known"] = False
    result["api_called"] = True
    try:
        body = _bedrock().converse(**request)
    except Exception as exc:
        # Never expose provider messages, photo data or credentials.
        error, reached = _bedrock_error(exc)
        result.update(status="error", error=error, api_called=reached, usage_known=not reached)
        return
    if not isinstance(body, dict):
        result.update(status="error", error="INVALID_RESPONSE")
        return
    result["usage"], result["cost_usd"], result["usage_known"] = _bedrock_usage_and_cost(body, model)
    result["answers"], result["error"] = _bedrock_answers(body)
    _finish(result, missing)
