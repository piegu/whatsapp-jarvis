#!/usr/bin/env python3
"""Run an ordered web task in one generic stealth-browser session.

Credentials and URLs come from the encrypted vault. The model only supplies
generic actions and never receives credential values. Every requested action
is mandatory: the first failure stops the task and returns structured JSON.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "credentials"))
from vault import _load  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))
import registry as web_registry  # noqa: E402


PROCESS_STARTED = time.monotonic()


def _ensure_browser_runtime() -> None:
    """Re-exec once into the project venv when system Python lacks the browser."""
    if importlib.util.find_spec("invisible_playwright") is not None:
        return
    script = Path(__file__).resolve()
    venv_python = script.parents[2] / ".venv" / "bin" / "python"
    if not venv_python.is_file() or Path(sys.executable).absolute() == venv_python.absolute():
        return
    os.execv(str(venv_python), [str(venv_python), str(script), *sys.argv[1:]])


class OrderedAction(argparse.Action):
    """Append CLI actions to one list so argparse preserves their order."""

    def __call__(self, parser, namespace, values, option_string=None):
        actions = getattr(namespace, "actions", None)
        if actions is None:
            actions = []
            setattr(namespace, "actions", actions)
        actions.append((self.dest, values))


class OrderedFlag(OrderedAction):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, nargs=0, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        super().__call__(parser, namespace, True, option_string)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Generic fail-fast stealth browser task runner")
    p.add_argument("handle")
    p.add_argument("--login", dest="login", action=OrderedFlag, help="Verify a vault login")
    p.add_argument("--search", dest="search", action=OrderedAction, metavar="QUERY")
    p.add_argument("--goto", dest="goto", action=OrderedAction, metavar="URL")
    p.add_argument("--extract", dest="extract", action=OrderedAction, metavar="SELECTOR")
    p.add_argument("--text", dest="text", action=OrderedFlag)
    p.add_argument("--click", dest="click", action=OrderedAction, metavar="TEXT_OR_SELECTOR")
    p.add_argument("--fill", dest="fill", action=OrderedAction, metavar="SELECTOR=VALUE")
    p.add_argument("--submit", dest="submit", action=OrderedFlag)
    p.add_argument("--registry", dest="registry", action=OrderedFlag,
                   help="Append results to system/web/web_results.jsonl")
    p.add_argument("--wait-ms", type=int, default=0, help="Optional final wait, not a per-action delay")
    p.add_argument("--timeout-ms", type=int, default=20000)
    p.add_argument("--max-chars", type=int, default=8000)
    p.add_argument("--max-items", type=int, default=20)
    return p


def _visible(locator) -> bool:
    try:
        return locator.count() > 0 and locator.first.is_visible()
    except Exception:
        return False


def _type_login_field(page, locator, value: str) -> None:
    """Focus and type through real key events without long fill() hesitations.

    A bounded per-field gap keeps the rhythm human and varies between fields;
    the library still supplies persona-based key dwell and modifier timing.
    """
    locator.focus()
    page.keyboard.press("ControlOrMeta+A")
    page.keyboard.type(value, delay=random.uniform(8.0, 20.0))


def _fill_login_fields(page, login: str, password: str, timeout_ms: int = 20000) -> tuple[bool, bool]:
    login_filled = password_filled = False
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        candidates = page.locator("input, textarea").all()
        if any(el.is_visible() for el in candidates):
            break
        if time.monotonic() >= deadline:
            return False, False
        page.wait_for_timeout(100)
    for el in candidates:
        try:
            if not el.is_visible():
                continue
            el_type = (el.get_attribute("type") or "").lower()
            el_name = (el.get_attribute("name") or "").lower()
            el_id = (el.get_attribute("id") or "").lower()
            autocomplete = (el.get_attribute("autocomplete") or "").lower()
            if el_type == "hidden" or autocomplete in ("new-password", "one-time-code"):
                continue
            if not password_filled and el_type == "password":
                _type_login_field(page, el, password)
                password_filled = True
            elif not login_filled and (
                el_type in ("email", "text")
                or any(k in el_name or k in el_id for k in ("user", "login", "email", "account"))
            ):
                _type_login_field(page, el, login)
                login_filled = True
        except Exception:
            continue
    return login_filled, password_filled


def _extract_search_results(page, args) -> list[dict]:
    """Collect result links from a search results page (generic, no site code).

    Anchors are ranked by visible text length so navigation links lose against
    real result titles; the caller caps the count with --max-items.
    """
    try:
        handles = page.locator("main a[href], article a[href], h1 a[href], h2 a[href], h3 a[href]").all()
    except Exception:
        handles = []
    if not handles:
        try:
            handles = page.locator("a[href]").all()
        except Exception:
            handles = []
    candidates: list[tuple[int, str, str]] = []
    for node in handles:
        try:
            text = (node.inner_text(timeout=1000) or "").strip()
            href = node.evaluate("el => el.getAttribute('href') || ''")
        except Exception:
            continue
        if not text or not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        candidates.append((len(text), text, href))
    candidates.sort(key=lambda entry: entry[0], reverse=True)
    items = []
    for _, text, href in candidates[: max(1, args.max_items)]:
        items.append({"text": text[: args.max_chars], "href": href})
    return items


def _challenge_reason(page) -> str | None:
    """Detect challenge pages without treating ordinary article text as one."""
    try:
        title = page.title().strip()
    except Exception:
        title = ""
    if re.search(r"client challenge|captcha|verify (?:that )?you(?:'re| are) human|checking your browser", title, re.I):
        return title or "anti-bot challenge"
    challenge_selectors = (
        "iframe[src*='captcha' i]", "iframe[src*='turnstile' i]",
        "[class*='captcha' i]", "[id*='captcha' i]",
        "[class*='cf-challenge' i]", "[id*='cf-challenge' i]",
    )
    if any(_visible(page.locator(selector)) for selector in challenge_selectors):
        return title or "anti-bot challenge"
    try:
        text = page.inner_text("body", timeout=2000)[:2000]
    except Exception:
        text = ""
    if len(text) < 2000 and re.search(
        r"verify (?:that )?you(?:'re| are) human|checking your browser|client challenge",
        text,
        re.I,
    ):
        return title or "anti-bot challenge"
    return None


def _authentication_evidence(page, login_url: str) -> list[str]:
    """Return positive authentication evidence and reject anonymous pages."""
    if _anonymous_page_evidence(page):
        return []
    evidence: list[str] = []
    explicit = page.locator(
        "[data-user-state='connected' i], [data-authenticated='true' i], "
        "[data-logged-in='true' i], [href*='logout' i], "
        "[href*='log-out' i], [href*='signout' i], [href*='sign-out' i], "
        "[href*='deconnexion' i], [href*='sair' i], "
        "[data-action*='logout' i], [data-action*='signout' i], "
        "[id*='logout' i], [id*='signout' i], "
        "[class*='logout' i], [class*='signout' i], "
        "button[aria-label*='logout' i], button[aria-label*='sair' i], "
        "button[title*='logout' i], button[title*='sair' i], "
        "button:text-matches('^(?:log\\\\s*out|sign\\\\s*out|sair|déconnexion|se\\\\s+déconnecter)$', 'i'), "
        "a:text-matches('^(?:log\\\\s*out|sign\\\\s*out|sair|déconnexion|se\\\\s+déconnecter)$', 'i')"
    )
    if _visible(explicit):
        evidence.append("authenticated_or_logout_marker")
    return evidence


def _anonymous_page_evidence(page) -> list[str]:
    """Find generic signs that a redirected page still represents a login."""
    evidence: list[str] = []
    if _visible(page.locator("input[type='password']")):
        evidence.append("password_form")
    anonymous = page.locator(
        "a[href*='login' i], a[href*='signin' i], a[href*='sign-in' i], "
        "a[href*='connexion' i], button[data-action*='login' i]"
    )
    if _visible(anonymous):
        evidence.append("login_navigation")
    try:
        current = urlsplit(page.url)
    except Exception:
        current = urlsplit("")
    auth_path = re.search(r"/(?:login|signin|sign-in|auth|connexion)(?:/|$)", current.path, re.I)
    if auth_path or re.search(r"(?:^|[?&])(?:error|login_error|auth_error)=", current.query, re.I):
        evidence.append("login_or_error_url")
    try:
        alert = page.locator(
            "[role='alert'], [aria-invalid='true'], .alert-danger, .login-error, .auth-error"
        )
        if _visible(alert):
            evidence.append("visible_error")
    except Exception:
        pass
    return evidence


def _same_document(first: str, second: str) -> bool:
    a, b = urlsplit(first), urlsplit(second)
    return (a.scheme, a.netloc, a.path.rstrip("/"), a.query) == (
        b.scheme, b.netloc, b.path.rstrip("/"), b.query
    )


def _safe_error(exc: BaseException, secrets: tuple[str, ...] = ()) -> str:
    """Keep diagnostics useful without leaking credentials or local paths."""
    text = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    text = re.sub(r"(?:/home/|/tmp/|/opt/)\S+", "[local-path]", text)
    return text[:240]


def _error_code(exc: BaseException) -> str:
    if "Timeout" in exc.__class__.__name__:
        return "timeout"
    return "action_failed"


def run_actions(page, actions, entry, args) -> dict:
    steps: list[dict] = []
    overall: dict = {"steps": steps, "success": False, "error": None, "error_code": None}
    started = time.monotonic()
    secrets = (entry.get("login", ""), entry.get("password", ""))

    def fail(step, code, message):
        step.update(success=False, error_code=code, error=message)
        overall.update(error=message, error_code=code)

    for action, value in actions:
        step_started = time.monotonic()
        step = {"action": action, "success": False}
        steps.append(step)
        try:
            if action == "login":
                login_url = entry.get("login_url", "")
                login, password = entry.get("login", ""), entry.get("password", "")
                if not login_url or not login or not password:
                    fail(step, "missing_credentials_metadata", "Vault entry requires login_url, login, and password.")
                else:
                    phase_started = time.monotonic()
                    cookies_before = len(page.context.cookies())
                    page.context.clear_cookies()
                    step["cookies_before_login"] = cookies_before
                    step["cookie_clear_duration_ms"] = round((time.monotonic() - phase_started) * 1000)
                    phase_started = time.monotonic()
                    page.goto(login_url, wait_until="domcontentloaded", timeout=args.timeout_ms)
                    step["navigation_duration_ms"] = round((time.monotonic() - phase_started) * 1000)
                    phase_started = time.monotonic()
                    challenge = _challenge_reason(page)
                    step["challenge_check_duration_ms"] = round((time.monotonic() - phase_started) * 1000)
                    if challenge:
                        fail(step, "challenge_detected", "The login page presented an anti-bot challenge.")
                    else:
                        phase_started = time.monotonic()
                        lf, pf = _fill_login_fields(page, login, password, args.timeout_ms)
                        step["field_fill_duration_ms"] = round((time.monotonic() - phase_started) * 1000)
                        if not (lf and pf):
                            fail(step, "login_fields_not_found", "Visible login and password fields were not found.")
                        else:
                            phase_started = time.monotonic()
                            page.keyboard.press("Enter")
                            step["submit_duration_ms"] = round((time.monotonic() - phase_started) * 1000)
                            phase_started = time.monotonic()
                            deadline = time.monotonic() + args.timeout_ms / 1000
                            challenge = None
                            evidence = []
                            while True:
                                challenge = _challenge_reason(page)
                                evidence = _authentication_evidence(page, login_url)
                                if challenge or evidence or time.monotonic() >= deadline:
                                    break
                                page.wait_for_timeout(100)
                            step["authentication_wait_duration_ms"] = round((time.monotonic() - phase_started) * 1000)
                            step["url"] = page.url
                            step["authentication_evidence"] = evidence
                            if challenge:
                                fail(step, "challenge_detected", "Authentication presented an anti-bot challenge.")
                            elif not evidence:
                                fail(step, "login_unverified", "The page did not provide evidence of a successful login.")
                            else:
                                step["success"] = True
            elif action == "search":
                search_url = entry.get("search_url", "")
                step["query"] = value
                if not search_url or "{query}" not in search_url:
                    fail(step, "missing_search_url", "Vault search_url must contain a {query} placeholder.")
                else:
                    url = search_url.replace("{query}", quote_plus(value))
                    page.goto(url, wait_until="domcontentloaded", timeout=args.timeout_ms)
                    step.update(url=page.url, title=page.title())
                    challenge = _challenge_reason(page)
                    if challenge:
                        fail(step, "challenge_detected", "The search page presented an anti-bot challenge.")
                    else:
                        step["success"] = True
                        if not any(a[0] == "extract" for a in args.actions):
                            items = _extract_search_results(page, args)
                            if items:
                                step["auto_extract"] = True
                                step["items"] = items
                                step["count"] = len(items)
            elif action == "goto":
                page.goto(value, wait_until="domcontentloaded", timeout=args.timeout_ms)
                step.update(url=page.url, title=page.title())
                challenge = _challenge_reason(page)
                if challenge:
                    fail(step, "challenge_detected", "The requested page presented an anti-bot challenge.")
                else:
                    step["success"] = True
            elif action == "fill":
                selector, separator, fill_value = value.partition("=")
                step["target"] = selector
                if not separator or not selector.strip():
                    fail(step, "invalid_fill", "Fill must use SELECTOR=VALUE.")
                else:
                    page.locator(selector).first.fill(fill_value, timeout=args.timeout_ms)
                    step["success"] = True
            elif action == "click":
                step["target"] = value
                locator = (page.locator(value).first if value.strip().startswith((".", "#", "["))
                           else page.get_by_text(value, exact=False).first)
                locator.click(timeout=args.timeout_ms)
                page.wait_for_load_state("domcontentloaded", timeout=args.timeout_ms)
                step["url"] = page.url
                challenge = _challenge_reason(page)
                if challenge:
                    fail(step, "challenge_detected", "The click led to an anti-bot challenge.")
                else:
                    step["success"] = True
            elif action == "submit":
                page.keyboard.press("Enter")
                page.wait_for_load_state("domcontentloaded", timeout=args.timeout_ms)
                step["url"] = page.url
                challenge = _challenge_reason(page)
                if challenge:
                    fail(step, "challenge_detected", "The submission led to an anti-bot challenge.")
                else:
                    step["success"] = True
            elif action in ("extract", "text"):
                challenge = _challenge_reason(page)
                if challenge:
                    fail(step, "challenge_detected", "Content extraction stopped on an anti-bot challenge.")
                elif action == "extract":
                    if not value.strip():
                        fail(step, "invalid_extract", "Extract requires a non-empty CSS selector.")
                        continue
                    step["selector"] = value
                    locator = page.locator(value)
                    count = locator.count()
                    items = []
                    for index in range(min(count, args.max_items)):
                        node = locator.nth(index)
                        item = {"text": node.inner_text(timeout=args.timeout_ms)[:args.max_chars]}
                        href = node.evaluate("el => el.getAttribute('href') || (el.querySelector('a[href]') && el.querySelector('a[href]').getAttribute('href')) || ''")
                        if href:
                            item["href"] = href
                        items.append(item)
                    step.update(count=count, items=items, success=True)
                else:
                    text = page.inner_text("body", timeout=args.timeout_ms)
                    if not text.strip():
                        # Some rendered pages expose no layout innerText on body;
                        # retain a generic DOM text fallback for extraction.
                        text = page.locator("body").text_content(timeout=args.timeout_ms) or ""
                    text = text[:args.max_chars]
                    if not text.strip():
                        fail(step, "empty_content", "The page returned no visible text.")
                    else:
                        # Official page title, from authoritative DOM sources only:
                        # og:title meta first, then the first <h1>, then <title>.
                        page_title = page.evaluate(
                            "() => {"
                            " const m = document.querySelector(\"meta[property='og:title']\");"
                            " if (m && m.content && m.content.trim()) return m.content.trim();"
                            " const h = document.querySelector('h1');"
                            " if (h && h.textContent && h.textContent.trim()) return h.textContent.trim();"
                            " return document.title.trim();"
                            "}"
                        ) or ""
                        step.update(text=text, page_title=page_title, success=True)
            else:
                fail(step, "unknown_action", "Unsupported action.")
        except Exception as exc:
            fail(step, _error_code(exc), _safe_error(exc, secrets))
        step["duration_ms"] = round((time.monotonic() - step_started) * 1000)
        if not step["success"]:
            break

    if args.wait_ms and overall["error"] is None:
        page.wait_for_timeout(args.wait_ms)
    overall["success"] = bool(steps) and overall["error"] is None
    overall["total_duration_ms"] = round((time.monotonic() - started) * 1000)
    return overall


def _date_from_url(url: str) -> str | None:
    """Mechanical date from a generic /YYYY/MM/DD/ URL path (None otherwise)."""
    m = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", url or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def _absolute_url(base: str, href: str) -> str:
    """Resolve an extracted href against the page URL (empty when no href)."""
    if not href:
        return ""
    return urljoin(base, href) if base else href


def _web_items(steps) -> tuple[list[dict], str | None]:
    """Build registry items from the last successful extract/text step."""
    items: list[dict] = []
    query = None
    base = ""
    for step in steps:
        if step.get("url"):
            base = step["url"]
        if step.get("action") == "search" and step.get("query"):
            query = step["query"]
        if step.get("action") == "search" and step.get("success") and step.get("auto_extract"):
            items = []
            for entry in step.get("items") or []:
                text = entry.get("text") or ""
                url = _absolute_url(base, entry.get("href") or "")
                # `label` is the anchor's visible text, verbatim. `title` stays
                # empty at search time: it is filled only when the article page
                # is actually fetched (official og:title/h1), never invented.
                items.append({
                    "label": text,
                    "title": "",
                    "url": url,
                    "date": _date_from_url(url),
                    "excerpt": text[:300],
                    "full_text": text,
                })
        elif step.get("action") in ("extract", "text") and step.get("success"):
            items = []
            if step["action"] == "extract":
                for entry in step.get("items") or []:
                    text = entry.get("text") or ""
                    url = _absolute_url(base, entry.get("href") or "")
                    items.append({
                        "label": text,
                        "title": "",
                        "url": url,
                        "date": _date_from_url(url),
                        "excerpt": text[:300],
                        "full_text": text,
                    })
            else:
                text = step.get("text") or ""
                page_title = (step.get("page_title") or "").strip()
                items.append({
                    "title": page_title,
                    "url": step.get("url") or "",
                    "date": _date_from_url(step.get("url") or ""),
                    "excerpt": text[:300],
                    "full_text": text,
                })
    return items, query


def _backfill_search_titles(root, items) -> None:
    """Backfill search-block item titles from a fetched article (mechanical).

    When a `--text` step fetched an article page, the search block that first
    listed that URL gets its empty `title` filled with the official page title
    (og:title/h1). Match is by identical URL; nothing is rewritten.
    """
    fetched = {item["url"]: item["title"] for item in items
               if item.get("title") and item.get("url")}
    if not fetched:
        return
    path = web_registry.active_path(root, "web")
    with web_registry.registry_lock(root, "web"):
        records = web_registry.read_records(path)
        lines = []
        changed = False
        for block, raw in records:
            if block.get("items") and any(
                isinstance(it, dict) and not it.get("title") and it.get("url") in fetched
                for it in block["items"] if isinstance(it, dict)
            ):
                for it in block["items"]:
                    if isinstance(it, dict) and not it.get("title") and it.get("url") in fetched:
                        it["title"] = fetched[it["url"]]
                        changed = True
                raw = json.dumps(block, ensure_ascii=False) + "\n"
            lines.append(raw)
        if changed:
            path.write_text("".join(lines), encoding="utf-8")


def _append_web_block(result, args, root=None) -> int:
    """Append one web_results block (§6.1) and set result["registry_ref"]."""
    root = Path(root) if root is not None else web_registry.ROOT
    items, query = _web_items(result.get("steps") or [])
    status = "ok" if result.get("success") else "error"
    block = {
        "created_at": web_registry.utc_now(),
        "query": query,
        "site": args.handle,
        "status": status,
        "items": items,
    }
    if status == "error":
        block["error_code"] = result.get("error_code") or "unknown_error"
    block_id = web_registry.append_block(root, "web", block)
    result["registry_ref"] = f"web_results[{block_id}]"
    if status == "ok" and items:
        _backfill_search_titles(root, items)
    return block_id



def _install_lightweight_page(page, result: dict) -> None:
    """Cut memory-heavy resources and capture SPA JSON API responses.

    The OpenClaw exec supervisor kills any command tree above ~2 GiB RSS.
    Heavy single-page applications can exceed that while rendering images,
    fonts and media that text extraction never needs. Blocking them keeps
    the browser small; captured XHR/fetch JSON bodies often carry the data
    directly, so the page render matters even less.
    """
    blocked_types = {"image", "media", "font"}

    def _route(route):
        try:
            if route.request.resource_type in blocked_types:
                route.abort()
            else:
                route.continue_()
        except Exception:
            try:
                route.continue_()
            except Exception:
                pass

    try:
        page.route("**/*", _route)
    except Exception:
        pass

    api_responses: list[dict] = []

    def _on_response(response):
        try:
            req = response.request
            if req.resource_type not in ("xhr", "fetch", "document", "other", "websocket"):
                return
            body = response.text()
            if body and len(body) <= 300000:
                api_responses.append({
                    "url": response.url[:500],
                    "status": response.status,
                    "content_type": (response.headers or {}).get("content-type", ""),
                    "body": body[:100000],
                })
        except Exception:
            pass

    try:
        page.on("response", _on_response)
        page.on("requestfinished", lambda req: None)
    except Exception:
        pass

    result["_api_responses"] = api_responses


def main() -> None:
    _ensure_browser_runtime()
    args = build_parser().parse_args()
    # --registry is a persistence switch, never a web action.
    actions = getattr(args, "actions", None) or []
    registry_requested = any(action[0] == "registry" for action in actions)
    args.actions = [action for action in actions if action[0] != "registry"]
    result = {"steps": [], "success": False, "error": None, "error_code": None,
              "total_duration_ms": 0}
    if not args.actions:
        result.update(error="At least one action is required.", error_code="missing_actions")
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(2)
    entry = _load().get("entries", {}).get(args.handle)
    if entry is None:
        result.update(error="Unknown credentials handle.", error_code="unknown_handle")
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(1)
    try:
        from invisible_playwright import InvisiblePlaywright
        browser_started = time.monotonic()
        with InvisiblePlaywright(headless=True) as browser:
            page = browser.new_page()
            _install_lightweight_page(page, result)
            startup_ms = round((time.monotonic() - browser_started) * 1000)
            run_result = run_actions(page, args.actions, entry, args)
            api = result.pop("_api_responses", None)
            result = run_result
            if api:
                result["_api_responses"] = api
            result["browser_startup_duration_ms"] = startup_ms
    except Exception as exc:
        secrets = (entry.get("login", ""), entry.get("password", ""))
        result.update(error=_safe_error(exc, secrets), error_code=_error_code(exc))
    api = result.pop("_api_responses", None)
    if api:
        result["api_responses"] = api[:50]
    result["wall_clock_duration_ms"] = round((time.monotonic() - PROCESS_STARTED) * 1000)
    if registry_requested:
        try:
            _append_web_block(result, args)
        except Exception as exc:
            print(json.dumps({"error": _safe_error(exc), "error_code": "registry_write_failed"},
                             ensure_ascii=False))
            sys.exit(1)
    print(json.dumps(result, ensure_ascii=False))
    if not result["success"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
