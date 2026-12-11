#!/usr/bin/env python3
"""Replay engine for Jarvis web recipes (0-token, CDP-driven).

Executes a saved recipe against the OpenClaw browser over CDP. Recipes contain
no secrets: login/password are injected server-side from the encrypted vault by
handle. Designed to run from an OpenClaw cron `--command` with `--announce` so
the result is delivered to WhatsApp without any LLM tokens.

Step actions supported:
  navigate  {url}                     -> navigate the current page
  fill      {selector, value}         -> set an input value (non-secret)
  click     {selector}                -> click first matching element
  wait      {ms}                      -> sleep
  wait_for  {selector, timeout_ms}    -> poll until selector exists
  verify    {selector}                -> assert selector exists (else fail)
  verify_text {text}                  -> assert body contains text (else fail)
  comment   {text}                    -> no-op note recorded in recipe steps
  login     {vault_handle}            -> inject vault credentials (origin-bound)

Usage:
  replay.py <recipe_id> [--cdp-port 18800] [--dry-run]

Output (stdout, JSON):
  {"recipe": <id>, "success": true|false, "steps_done": N, "steps_total": M,
   "error": <msg or null>, "final_url": <url>, "final_text_snippet": <str>}
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "credentials"))

import cdp_lib  # noqa: E402
from recipe import _load as _load_recipes  # noqa: E402
from vault import _load as _load_vault  # noqa: E402


def _inject_login(page, handle: str, cdp_port: int) -> dict:
    """Inject vault credentials for a handle into the current page (origin-bound)."""
    vault = _load_vault()
    entry = vault["entries"].get(handle)
    if entry is None:
        raise SystemExit(f"No vault entry for handle '{handle}'.")
    bound = entry.get("origin", "")
    actual = cdp_lib.origin_of(cdp_lib.page_url(page))
    if not bound:
        raise RuntimeError(f"Handle '{handle}' has no bound origin; refusing to inject.")
    login_url = entry.get("login_url", "")
    if actual != bound and not (
        login_url and actual == cdp_lib.origin_of(login_url)
    ):
        raise RuntimeError(
            f"Origin mismatch: page is '{actual}' but handle '{handle}' is bound to '{bound}'."
        )
    # General rule: clear session cookies before navigating to the login URL,
    # so the login form is always shown (no stale-session redirect).
    if login_url:
        cdp_lib.clear_cookies(page)
        if actual != cdp_lib.origin_of(login_url):
            cdp_lib.navigate(page, login_url)
            actual = cdp_lib.origin_of(cdp_lib.page_url(page))
            if actual != bound and actual != cdp_lib.origin_of(login_url):
                raise RuntimeError(
                    f"Origin mismatch after navigating to login_url: page is '{actual}'."
                )
    login = entry.get("login", "")
    password = entry.get("password", "")

    js = r"""
    (function (login, password) {
      const locked = [];
      const filled = [];
      function setValue(el, value) {
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement : HTMLInputElement;
        const setter = Object.getOwnPropertyDescriptor(proto.prototype, 'value').set;
        setter.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      }
      function isLocked(el) {
        const t = (el.getAttribute('type') || '').toLowerCase();
        const n = (el.getAttribute('name') || '').toLowerCase();
        const id = (el.getAttribute('id') || '').toLowerCase();
        const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
        return t === 'new-password' || t === 'one-time-code' ||
               n.includes('new-password') || n.includes('otp') || n.includes('2fa') ||
               id.includes('new-password') || id.includes('otp') || id.includes('2fa') ||
               auto === 'new-password' || auto === 'one-time-code';
      }
      function isLogin(el) {
        const t = (el.getAttribute('type') || '').toLowerCase();
        const n = (el.getAttribute('name') || '').toLowerCase();
        const id = (el.getAttribute('id') || '').toLowerCase();
        const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
        if (t === 'password' || t === 'new-password') return false;
        if (auto === 'username' || auto === 'email' || auto === 'login') return true;
        if (n.includes('user') || n.includes('login') || n.includes('email') ||
            n.includes('account')) return true;
        if (id.includes('user') || id.includes('login') || id.includes('email') ||
            id.includes('account')) return true;
        return false;
      }
      function isPassword(el) {
        const t = (el.getAttribute('type') || '').toLowerCase();
        const n = (el.getAttribute('name') || '').toLowerCase();
        const id = (el.getAttribute('id') || '').toLowerCase();
        if (t === 'password') return true;
        if (n.includes('pass') || id.includes('pass')) return true;
        return false;
      }
      const inputs = Array.from(document.querySelectorAll('input, textarea'))
        .filter(el => !el.disabled && !el.readOnly && el.type !== 'hidden');
      let loginEl = null, passEl = null;
      for (const el of inputs) {
        if (isLocked(el)) { locked.push(el.getAttribute('name') || el.getAttribute('id') || '?'); continue; }
        if (!loginEl && isLogin(el)) loginEl = el;
        if (!passEl && isPassword(el)) passEl = el;
      }
      if (loginEl) { setValue(loginEl, login); filled.push('login'); }
      if (passEl) { setValue(passEl, password); filled.push('password'); }
      return { filled: filled, locked: locked };
    })
    """
    result = cdp_lib.eval_js(page, f"({js})({json.dumps(login)},{json.dumps(password)})")
    value = result or {}
    filled = value.get("filled", [])
    if not filled:
        raise RuntimeError("No login/password field found on the current page.")
    return {"filled": filled, "locked": value.get("locked", [])}


def _run_step(page, step: dict, cdp_port: int, dry_run: bool) -> dict:
    action = step.get("action")
    if action == "navigate":
        url = step["url"]
        if dry_run:
            return {"ok": True, "note": f"would navigate {url}"}
        # Automatic cookie purge before every login navigation (vault or not).
        if cdp_lib.LOGIN_HINT_RE.search(url):
            cdp_lib.clear_cookies(page)
        cdp_lib.navigate(page, url)
        return {"ok": True, "url": cdp_lib.page_url(page)}
    if action == "fill":
        sel, value = step["selector"], step.get("value", "")
        if dry_run:
            return {"ok": True, "note": f"would fill {sel}"}
        ok = cdp_lib.fill_selector(page, sel, value)
        return {"ok": ok, "note": f"fill {sel}"}
    if action == "click":
        sel = step["selector"]
        if dry_run:
            return {"ok": True, "note": f"would click {sel}"}
        if ":has-text(" in sel:
            import re as _re
            m = _re.match(r'^(.*?)\:has-text\(["\'](.*)["\']\)$', sel)
            if not m:
                raise ValueError(f"bad has-text selector: {sel}")
            base, text = m.group(1) or "*", m.group(2)
            js = ("(function (base, text) {"
                  "const els = Array.from(document.querySelectorAll(base));"
                  "const el = els.find(e => (e.innerText || '').trim().toLowerCase() === text.toLowerCase());"
                  "if (!el) return false; el.scrollIntoView({block:'center'}); el.click(); return true; })")
            ok = bool(cdp_lib.eval_js(page, f"({js})({json.dumps(base)}, {json.dumps(text)})", timeout=10))
        else:
            ok = cdp_lib.click_selector(page, sel)
        return {"ok": ok, "note": f"click {sel}"}
    if action == "wait":
        cdp_lib.wait_ms(int(step.get("ms", 1000)))
        return {"ok": True, "note": f"wait {step.get('ms', 1000)}ms"}
    if action == "wait_for":
        sel = step["selector"]
        timeout = int(step.get("timeout_ms", 15000))
        found = True if dry_run else cdp_lib.wait_selector(page, sel, timeout)
        return {"ok": found, "note": f"wait_for {sel}"}
    if action == "verify":
        sel = step["selector"]
        found = True if dry_run else bool(cdp_lib.eval_js(
            page, f"!!document.querySelector({json.dumps(sel)})"))
        return {"ok": found, "note": f"verify {sel}"}
    if action == "verify_text":
        text = step["text"]
        if dry_run:
            return {"ok": True, "note": f"verify_text {text}"}
        timeout_ms = int(step.get("timeout_ms", 15000))
        import time as _time
        deadline = _time.time() + timeout_ms / 1000
        found = False
        while _time.time() < deadline:
            body = cdp_lib.page_text(page, 4000)
            if text.lower() in body.lower():
                found = True
                break
            _time.sleep(1)
        return {"ok": found, "note": f"verify_text {text}"}
    if action == "comment":
        return {"ok": True, "note": f"comment: {step.get('text', '')[:80]}"}
    if action == "login":
        handle = step.get("vault_handle") or step.get("handle")
        if dry_run:
            return {"ok": True, "note": f"would inject {handle}"}
        res = _inject_login(page, handle, cdp_port)
        return {"ok": True, "filled": res["filled"], "locked": res["locked"]}
    return {"ok": False, "note": f"unknown action '{action}'"}


def main() -> None:
    p = argparse.ArgumentParser(description="Replay a saved Jarvis web recipe")
    p.add_argument("recipe_id", type=int)
    p.add_argument("--cdp-port", type=int, default=cdp_lib.CDP_DEFAULT)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    recipes = _load_recipes()
    recipe = None
    for r in recipes:
        if r["id"] == args.recipe_id:
            recipe = r
            break
    if recipe is None:
        raise SystemExit(f"No recipe with id {args.recipe_id}.")

    steps = recipe.get("steps", [])
    done = 0
    error = None
    page = None
    if not args.dry_run:
        page = cdp_lib.find_page(args.cdp_port)
        if page is None:
            raise SystemExit("No usable browser page found on CDP. Start the browser first.")
    for i, step in enumerate(steps):
        try:
            res = _run_step(page, step, args.cdp_port, args.dry_run)
        except Exception as e:  # noqa: BLE001
            error = f"step {i + 1} ({step.get('action')}): {e}"
            break
        if not res.get("ok"):
            error = f"step {i + 1} ({step.get('action')}): {res.get('note', 'failed')}"
            break
        done += 1

    final_url = cdp_lib.page_url(page) if page else ""
    snippet = cdp_lib.page_text(page, 300) if (page and not error) else ""
    login_failed = bool(error and "login" in error.lower())
    report = {
        "recipe": args.recipe_id,
        "success": error is None,
        "steps_done": done,
        "steps_total": len(steps),
        "error": error,
        "login_failed": login_failed,
        "final_url": final_url,
        "final_text_snippet": snippet,
    }
    print(json.dumps(report, ensure_ascii=False))
    sys.exit(0 if error is None else 2)


if __name__ == "__main__":
    main()
