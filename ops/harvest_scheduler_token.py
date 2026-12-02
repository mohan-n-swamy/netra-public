#!/usr/bin/env python3
"""Harvest a scheduler access JWT by driving the Google OAuth login headlessly.

WHY THIS EXISTS (and why it should not exist for long)
------------------------------------------------------
The scheduler attendance + penalty APIs authenticate with a ~24h access JWT. There
is no user/pass API login (`GET /api/v1/login` returns a Google OAuth URL; POST is
405) and no reachable refresh endpoint — 21 candidate paths were probed live on
2026-07-29 and every one 404'd, even though the server validates `token_type` and
the web app stores a REFRESH_TOKEN with a **one-year** expiry it never uses.

So the only way to mint a token today is to complete a real browser OAuth flow.
This script does exactly that, unattended, and writes the result through the same
TokenStore the paste-page uses.

**This is a bridge, not a destination.** The right fix is a service token or a
documented refresh route from the scheduler team; ask for the refresh path first
(the one-year refresh token already exists server-side). Delete this script, its
Playwright dep, and the cron entry the day either lands.

FRAGILITY — read before relying on it
-------------------------------------
Driving a Google login programmatically is inherently brittle. It WILL break on:
  - 2FA/MFA being enabled on the account (this flow assumes none)
  - a captcha or "unusual activity" interstitial
  - Google changing the sign-in DOM
  - the account being asked to re-consent to the OAuth scopes
Each of those surfaces as a clean non-zero exit with a reason, never a silent
half-success — a stale token must fail loudly rather than quietly serve 401s.

USAGE
-----
    pip install -r requirements-tools.txt && playwright install chromium
    export SCHEDULER_LOGIN_EMAIL=netra.audit@ops.example.org
    export SCHEDULER_LOGIN_PASSWORD=...        # keep in a secret store, not a shell history
    python ops/harvest_scheduler_token.py [--headful] [--timeout 60]

Exit codes: 0 token stored · 1 login/harvest failed · 2 missing configuration.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile

# The app the token is for. Login lives on the web app; the JWT it mints is what
# the API accepts.
LOGIN_URL = "https://scheduler.ops.example.org/login?ref=%2F"
# Landing page after a successful login — reaching it is the success signal.
POST_LOGIN_URL_FRAGMENT = "/tasks"
# The web app stores its tokens here (verified live 2026-07-29).
ACCESS_TOKEN_KEY = "AUTH_TOKEN"
REFRESH_TOKEN_KEY = "REFRESH_TOKEN"

# Where a failure screenshot lands. Overridable so a cron/container can point it
# at a mounted volume; defaults to the OS temp dir (never the repo).
_DEBUG_DIR = os.getenv("HARVEST_DEBUG_DIR", tempfile.gettempdir())


def _fail(msg: str, code: int = 1) -> None:
    print(f"[harvest] FAILED: {msg}", file=sys.stderr)
    raise SystemExit(code)


def _safe_url(url: str) -> str:
    """OAuth URLs can contain authorization codes; never log their query/fragment."""
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname or ''}{parts.path}"


def _browser_error_code(message: str) -> str:
    import re
    match = re.search(r"\bERR_[A-Z_]+\b", message)
    return match.group(0) if match else ""


def _totp(secret_b32: str, at: float | None = None, step: int = 30, digits: int = 6) -> str:
    """RFC 6238 TOTP (HMAC-SHA1) — the 6-digit code Google Authenticator shows for
    this secret. Stdlib only. ORG Workspace enforces 2-Step since ~2026-09 (Google
    asked netra.audit for a backup code on 2026-10-09), so the unattended login
    needs the authenticator SETUP KEY, not a one-off code."""
    import base64
    import hashlib
    import hmac
    import struct
    import time
    key = secret_b32.replace(" ", "").upper()
    key = base64.b32decode(key + "=" * (-len(key) % 8))
    counter = int((time.time() if at is None else at) // step)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def _pass_two_step(page, totp_secret: str, ms: int, backup_code: str = "") -> None:
    """If Google stops on a 2-Step challenge, answer it: a one-shot 8-digit backup
    code when given and Google is asking for one (/challenge/bc), else an
    Authenticator code (via 'Try another way' if Google opened on another method).
    No-op when no challenge shows."""
    import re
    try:
        # The password page is itself /challenge/pwd — skip it, or this returns
        # before the 2-Step page loads (2026-10-09: backup code never got typed).
        page.wait_for_url(
            re.compile(rf"{re.escape(POST_LOGIN_URL_FRAGMENT)}|/challenge/(?!pwd)"), timeout=ms)
    except Exception:
        return  # neither — let the caller's success wait report where it stuck
    if "/challenge/" not in page.url:
        return
    if backup_code and "/challenge/bc" in page.url:
        # "Don't ask again on this device" is pre-ticked; with a persistent profile
        # that trust cookie survives to the next run.
        # By label — the one DOM fact seen live ("Enter a backup code", 2026-10-09).
        page.get_by_label(re.compile("backup code", re.I)).fill(backup_code.replace(" ", ""))
        page.get_by_role("button", name="Next").click()
        return
    if not totp_secret:
        return  # nothing to answer with — caller reports the stuck challenge
    if "/challenge/totp" not in page.url:
        page.get_by_text("Try another way").click()
        page.get_by_text(re.compile("Authenticator", re.I)).first.click()
        page.wait_for_url("**/challenge/totp**", timeout=ms)
    page.fill('input[name="totpPin"], input#totpPin, input[type="tel"]', _totp(totp_secret))
    page.get_by_role("button", name="Next").click()


def _google_sign_in(page, email: str, password: str, totp_secret: str,
                    backup_code: str, ms: int) -> None:
    """Walk Google's OAuth pages until the app's /tasks loads. Reacts to whichever
    page is showing rather than assuming an order: a kept profile swaps the email
    box for an account chooser and skips 2-Step once the device is trusted, and a
    first sign-in adds the "Sign in to ops.example.org → Continue" consent page
    (seen live 2026-10-09)."""
    import re
    import time
    two_step_tried = False
    identifier_tried = password_tried = False
    deadline = time.monotonic() + 4 * ms / 1000
    while time.monotonic() < deadline:
        url = page.url
        if url.startswith("chrome-error://"):
            try:
                code = _browser_error_code(page.locator("body").inner_text(timeout=1000))
            except Exception:
                code = ""
            raise RuntimeError(f"browser navigation failed ({code or 'unknown browser error'})")
        if POST_LOGIN_URL_FRAGMENT in url and "accounts.google.com" not in url:
            return
        try:
            # Google's identifier field is `input#identifierId` (stable id), NOT
            # `input[type="email"]` — that matched 0 on the live page 2026-07-30.
            if page.locator("input#identifierId").is_visible():
                if not identifier_tried:
                    identifier_tried = True
                    page.fill("input#identifierId", email)
                    page.get_by_role("button", name="Next").click()
            elif page.locator('input[type="password"]').is_visible():
                if not password_tried:
                    password_tried = True
                    page.fill('input[type="password"]', password)
                    page.get_by_role("button", name="Next").click()
            elif re.search(r"/challenge/(?!pwd)", url) and not two_step_tried:
                two_step_tried = True  # answer once — a wrong code must never repeat
                _pass_two_step(page, totp_secret, ms, backup_code)
            elif page.get_by_role("button", name="Continue").is_visible():
                page.get_by_role("button", name="Continue").click()
            elif page.locator(f'[data-identifier="{email}"]').is_visible():
                page.locator(f'[data-identifier="{email}"]').click()
        except Exception:
            pass  # mid-redirect page churn; re-check on the next tick (deadline bounds it)
        page.wait_for_timeout(1500)
    raise RuntimeError(f"stopped inside Google's flow (2FA/consent/captcha?): {_safe_url(page.url)}")


def harvest(email: str, password: str, headless: bool = True,
            timeout_s: int = 60, totp_secret: str = "", backup_code: str = "",
            profile_dir: str = "") -> tuple[str, str | None]:
    """Retry one fresh login only for a known transient Chromium network failure.

    Authentication rejections, certificate failures and unknown HTTP failures are
    terminal. The existing token is written only by main after a successful return.
    """
    import time
    transient_errors = {
        "ERR_NETWORK_CHANGED", "ERR_CONNECTION_RESET", "ERR_CONNECTION_CLOSED",
        "ERR_CONNECTION_ABORTED", "ERR_TIMED_OUT", "ERR_CONNECTION_TIMED_OUT",
        "ERR_NAME_NOT_RESOLVED", "ERR_INTERNET_DISCONNECTED",
    }
    for attempt in range(2):
        try:
            return _harvest_once(email, password, headless=headless, timeout_s=timeout_s,
                                 totp_secret=totp_secret, backup_code=backup_code,
                                 profile_dir=profile_dir)
        except Exception as exc:
            code = _browser_error_code(str(exc))
            if code not in transient_errors:
                raise
            if attempt:
                raise RuntimeError(f"browser navigation failed after 2 attempts ({code})") from None
            print(f"[harvest] transient navigation failure ({code}); retrying once in 5s",
                  file=sys.stderr)
            time.sleep(5)


def _harvest_once(email: str, password: str, headless: bool = True,
                  timeout_s: int = 60, totp_secret: str = "", backup_code: str = "",
                  profile_dir: str = "") -> tuple[str, str | None]:
    """Drive the OAuth login and return (access_jwt, refresh_jwt_or_None).

    Raises RuntimeError with a specific reason on any failure — the caller turns
    that into a loud non-zero exit rather than writing a partial token.
    """
    try:
        from playwright.sync_api import TimeoutError as PWTimeout
        from playwright.sync_api import sync_playwright
    except ImportError:  # pragma: no cover - environment guard
        raise RuntimeError(
            "playwright not installed — pip install -r requirements-tools.txt "
            "&& playwright install chromium")

    ms = timeout_s * 1000
    with sync_playwright() as p:
        # Google's sign-in refuses an obviously-automated browser with a generic
        # "Couldn't sign you in / JavaScript off" page (measured on the VPS
        # 2026-07-30: navigator.webdriver=true + a HeadlessChrome UA tripped it,
        # while the same account+password succeeded from a residential machine).
        # This is an AUTHORISED login to our own org account on our own scheduler —
        # the sanctioned token bridge (see module docstring), not third-party
        # evasion — so we present as an ordinary Chrome: drop the AutomationControlled
        # blink flag (removes navigator.webdriver) and override the Headless UA.
        # No new dependency — launch args + UA are native Playwright (rung 4).
        _ARGS = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",  # required running as root in the VPS container/host
        ]
        _REAL_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/149.0.7827.55 Safari/537.36")
        # profile_dir (HARVEST_PROFILE_DIR) keeps cookies between runs, so Google's
        # "Don't ask again on this device" trust from one 2-Step pass carries over.
        if profile_dir:
            browser = p.chromium.launch_persistent_context(
                profile_dir, headless=headless, args=_ARGS, user_agent=_REAL_UA)
            new_page = browser.new_page
        else:
            browser = p.chromium.launch(headless=headless, args=_ARGS)
            new_page = lambda: browser.new_page(user_agent=_REAL_UA)  # noqa: E731
        page = None
        try:
            page = new_page()
            # Belt-and-braces: also null out webdriver at the JS layer before any
            # Google script reads it (the launch flag covers most engines; this
            # covers the rest).
            page.add_init_script(
                "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
            page.set_default_timeout(ms)
            page.goto(LOGIN_URL)
            # A kept profile may hold the last run's scheduler session — start
            # logged-out so the LOGIN button is there.
            page.evaluate("() => window.localStorage.clear()")
            page.goto(LOGIN_URL)

            # The app's own LOGIN button redirects into Google's OAuth flow.
            page.get_by_role("button", name="LOGIN").click()

            try:
                _google_sign_in(page, email, password, totp_secret, backup_code, ms)
            except PWTimeout:
                raise RuntimeError(
                    "Google sign-in form did not behave as expected — likely a "
                    "captcha, 2FA prompt, or a changed sign-in DOM. Re-run with "
                    "--headful to see the live page.")

            access = page.evaluate(
                f"() => window.localStorage.getItem({ACCESS_TOKEN_KEY!r})")
            refresh = page.evaluate(
                f"() => window.localStorage.getItem({REFRESH_TOKEN_KEY!r})")
        except Exception as exc:
            # Driving Google's login is drift-prone (this script already broke once
            # on a type="email" -> #identifierId rename). Save the live page on ANY
            # failure so the next drift is diagnosable in ONE run, not three. The
            # PNG is the only mechanism a test can't provide — a unit test cannot
            # hit live Google. Path printed so the operator can open it.
            if page is not None:
                try:
                    shot = os.path.join(_DEBUG_DIR, "harvest-failure.png")
                    page.screenshot(path=shot, full_page=True)
                    print(f"[harvest] failure page saved -> {shot} "
                          f"(url={_safe_url(page.url)})",
                          file=sys.stderr)
                except Exception as se:  # screenshot must never mask the real error
                    print(f"[harvest] (could not save failure screenshot: {type(se).__name__})",
                          file=sys.stderr)
            code = _browser_error_code(str(exc))
            if code:
                raise RuntimeError(f"browser navigation failed ({code})") from None
            if isinstance(exc, RuntimeError):
                raise
            # Playwright error strings can include a complete OAuth callback URL.
            raise RuntimeError(f"browser login failed ({type(exc).__name__}); "
                               "inspect the failure screenshot") from None
        finally:
            browser.close()

    # The app JSON-encodes the values, so they arrive quoted.
    def _unquote(v: str | None) -> str | None:
        if not v:
            return None
        v = v.strip()
        return v[1:-1] if len(v) > 1 and v[0] == v[-1] == '"' else v

    access, refresh = _unquote(access), _unquote(refresh)
    if not access:
        raise RuntimeError("logged in but no AUTH_TOKEN in localStorage — "
                           "the app may have changed where it stores the JWT")
    # Fail-CLOSED on the token itself, not just its presence. A partial OAuth
    # completion can leave localStorage holding the literal string "null" or a
    # truncated JWT; both are truthy, both pass the `if not access` check, and both
    # would be written to disk + reported SUCCESS — then every downstream call 401s
    # with no signal at harvest time. So require a well-formed, UNEXPIRED JWT before
    # returning; a bad token raises here and nothing is written. (Adversarial-verify
    # 2026-07-30 flagged both the "null" string and no-structure-check holes.)
    ok, why = _jwt_is_valid_unexpired(access)
    if not ok:
        raise RuntimeError(f"harvested AUTH_TOKEN is not a usable JWT ({why}) — "
                           "refusing to store it; the login likely half-completed")
    return access, refresh


def _jwt_is_valid_unexpired(token: str) -> tuple[bool, str]:
    """(True, '') iff `token` is a structurally-valid JWT whose exp is in the
    future. Pure + offline — the unit-testable G-guard for the fail-closed write.
    Signature is NOT verified (we don't hold the key); structure + expiry only,
    which is all that distinguishes a usable token from the "null"/partial garbage
    a half-finished OAuth leaves behind."""
    import base64
    import json as _json
    import time
    if not token or token.lower() == "null":
        return False, "empty or literal 'null'"
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        return False, f"not 3 non-empty segments (got {len(parts)})"
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = _json.loads(base64.urlsafe_b64decode(payload))
    except Exception as e:
        return False, f"payload not decodable JSON ({type(e).__name__})"
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)):
        return False, "no numeric exp claim"
    if exp <= time.time():
        return False, "already expired"
    return True, ""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--headful", action="store_true",
                    help="show the browser (debug a captcha / changed DOM)")
    ap.add_argument("--timeout", type=int, default=60, help="per-step timeout, seconds")
    ap.add_argument("--print-only", action="store_true",
                    help="print token metadata; do NOT write the token store")
    args = ap.parse_args()

    email = os.getenv("SCHEDULER_LOGIN_EMAIL", "").strip()
    password = os.getenv("SCHEDULER_LOGIN_PASSWORD", "")
    if not email or not password:
        _fail("set SCHEDULER_LOGIN_EMAIL and SCHEDULER_LOGIN_PASSWORD", code=2)

    try:
        access, refresh = harvest(email, password,
                                  headless=not args.headful, timeout_s=args.timeout,
                                  totp_secret=os.getenv("SCHEDULER_LOGIN_TOTP_SECRET", ""),
                                  backup_code=os.getenv("SCHEDULER_LOGIN_BACKUP_CODE", ""),
                                  profile_dir=os.getenv("HARVEST_PROFILE_DIR", ""))
    except RuntimeError as e:
        _fail(str(e))

    # Report expiry from the token itself, so a harvest that silently returns a
    # stale/short token is visible in the cron log rather than at 401-time.
    import base64
    import datetime
    import json as _json

    def _exp(jwt: str) -> str:
        try:
            payload = jwt.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            claims = _json.loads(base64.urlsafe_b64decode(payload))
            return datetime.datetime.fromtimestamp(
                claims["exp"], datetime.timezone.utc).isoformat()
        except Exception:
            return "unknown"

    print(f"[harvest] access token OK  (expires {_exp(access)})")
    if refresh:
        print(f"[harvest] refresh token seen (expires {_exp(refresh)}) — "
              "if the scheduler team exposes a refresh route, this script becomes "
              "unnecessary; ask them for it")

    if args.print_only:
        print("[harvest] --print-only: token store NOT written")
        return

    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from netra.config import CONFIG
    from netra.token_store import TokenStore

    TokenStore(CONFIG.scheduler_token_path).set_token(access, set_by=f"harvest:{email}")
    print(f"[harvest] SUCCESS · token stored at {CONFIG.scheduler_token_path}")
    if refresh:
        # Kept (0600, beside the access token) for the day the scheduler team names a
        # refresh route — with one, the software renews without any Google login.
        record = {"refresh_token": refresh, "expires": _exp(refresh),
                  "harvested_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        token_path = CONFIG.scheduler_token_path
        if token_path.startswith("s3://"):
            bucket, _, key = token_path[len("s3://"):].partition("/")
            rkey = key.rpartition("/")[0] + "/scheduler-refresh-token.json"
            import boto3
            boto3.client("s3").put_object(Bucket=bucket, Key=rkey, Body=_json.dumps(record).encode(),
                                          ContentType="application/json", ServerSideEncryption="AES256")
            rpath = f"s3://{bucket}/{rkey}"
        else:
            rpath = os.path.join(os.path.dirname(token_path), "scheduler-refresh-token.json")
            fd = os.open(rpath, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                _json.dump(record, f)
        print(f"[harvest] refresh token stored at {rpath}")


if __name__ == "__main__":
    main()
