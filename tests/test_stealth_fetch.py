#!/usr/bin/env python3
"""Focused tests for the generic vault browser runner."""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "browser" / "stealth_fetch.py"
SPEC = importlib.util.spec_from_file_location("stealth_fetch", SCRIPT)
stealth = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(stealth)


class FakeLocator:
    def __init__(self, visible=False, texts=()):
        self.visible = visible
        self.first = self
        self.texts = list(texts)

    def count(self):
        return int(self.visible)

    def is_visible(self):
        return self.visible

    def inner_text(self, timeout=None):
        return self.texts.pop(0)


class FakePage:
    def __init__(self, url, selectors=None, title="", body="content", page_title=""):
        self.url = url
        self.selectors = selectors or {}
        self.title_value = title
        self.body = body
        self.page_title = page_title

    def evaluate(self, _script):
        return self.page_title
        self.keyboard = type("Keyboard", (), {"press": lambda *_: None})()
        self.context = type("Context", (), {
            "cookies": lambda *_: [],
            "clear_cookies": lambda *_: None,
        })()

    def locator(self, selector):
        return self.selectors.get(selector, FakeLocator())

    def title(self):
        return self.title_value

    def inner_text(self, selector, timeout=None):
        return self.body


class AuthenticationEvidenceTests(unittest.TestCase):
    def test_explicit_logout_marker_is_positive_evidence(self):
        page = FakePage("https://example.test/account")
        page.locator = lambda selector: "explicit" if "data-user-state" in selector else FakeLocator()
        with patch.object(stealth, "_visible", side_effect=lambda loc: loc == "explicit"):
            self.assertEqual(
                stealth._authentication_evidence(page, "https://example.test/login"),
                ["authenticated_or_logout_marker"],
            )

    def test_error_redirect_is_not_authentication(self):
        page = FakePage("https://example.test/login?error=1")
        self.assertEqual(stealth._authentication_evidence(page, "https://example.test/login"), [])

    def test_logout_button_is_positive_evidence(self):
        page = FakePage("https://example.test/dashboard")
        page.locator = lambda selector: "explicit" if "button:text-matches" in selector else FakeLocator()
        with patch.object(stealth, "_visible", side_effect=lambda loc: loc == "explicit"):
            self.assertEqual(
                stealth._authentication_evidence(page, "https://example.test/login"),
                ["authenticated_or_logout_marker"],
            )

    def test_password_form_is_not_authentication(self):
        page = FakePage(
            "https://example.test/account",
            {"input[type='password']": FakeLocator(visible=True)},
        )
        self.assertEqual(stealth._authentication_evidence(page, "https://example.test/login"), [])

    def test_clean_redirect_without_positive_markers_is_not_authentication(self):
        page = FakePage("https://example.test/dashboard")
        self.assertEqual(
            stealth._authentication_evidence(page, "https://example.test/login"),
            [],
        )

    def test_anonymous_evidence_overrides_explicit_authenticated_marker(self):
        page = FakePage(
            "https://example.test/account",
            {"input[type='password']": FakeLocator(visible=True)},
        )
        page.locator = lambda selector: (
            "explicit" if "data-user-state" in selector
            else page.selectors.get(selector, FakeLocator())
        )
        with patch.object(stealth, "_visible", side_effect=lambda loc: loc == "explicit" or loc.visible):
            self.assertEqual(
                stealth._authentication_evidence(page, "https://example.test/login"),
                [],
            )

    def test_challenge_title_is_detected(self):
        page = FakePage("https://example.test/login", title="Client Challenge")
        self.assertEqual(stealth._challenge_reason(page), "Client Challenge")


    def test_text_action_falls_back_to_dom_text(self):
        page = FakePage("https://example.test/", body="")
        page.locator = lambda selector: (
            type("Body", (), {"text_content": lambda *_, **__: "Rendered fallback text"})()
            if selector == "body" else FakeLocator()
        )
        args = argparse.Namespace(wait_ms=0, timeout_ms=1000, max_chars=100, max_items=5)
        result = stealth.run_actions(page, [("text", True)], {}, args)
        self.assertTrue(result["success"])
        self.assertEqual(result["steps"][0]["text"], "Rendered fallback text")


class BrowserRuntimeTests(unittest.TestCase):
    def test_system_python_reexecs_into_project_venv(self):
        with (
            patch.object(stealth.importlib.util, "find_spec", return_value=None),
            patch.object(stealth.Path, "is_file", return_value=True),
            patch.object(stealth.sys, "executable", "/usr/bin/python3"),
            patch.object(stealth.os, "execv") as execv,
        ):
            stealth._ensure_browser_runtime()
        execv.assert_called_once()
        interpreter, argv = execv.call_args.args
        self.assertTrue(interpreter.endswith("/.venv/bin/python"))
        self.assertEqual(argv[0], interpreter)
        self.assertTrue(argv[1].endswith("/scripts/browser/stealth_fetch.py"))

    def test_available_browser_runtime_does_not_reexec(self):
        with (
            patch.object(stealth.importlib.util, "find_spec", return_value=object()),
            patch.object(stealth.os, "execv") as execv,
        ):
            stealth._ensure_browser_runtime()
        execv.assert_not_called()


class RunnerTests(unittest.TestCase):
    def test_cli_preserves_action_order(self):
        args = stealth.build_parser().parse_args(
            ["handle", "--text", "--login", "--search", "query", "--extract", "article"]
        )
        self.assertEqual(
            args.actions,
            [("text", True), ("login", True), ("search", "query"), ("extract", "article")],
        )

    def test_missing_metadata_fails_before_later_actions(self):
        args = argparse.Namespace(timeout_ms=100, wait_ms=0, max_items=2, max_chars=100)
        result = stealth.run_actions(FakePage("https://example.test"), [("login", True), ("text", True)], {}, args)
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "missing_credentials_metadata")
        self.assertEqual([step["action"] for step in result["steps"]], ["login"])

    def test_login_clears_cookies_before_navigation(self):
        events = []
        context = type("Context", (), {
            "cookies": lambda *_: [{"name": "stale"}],
            "clear_cookies": lambda *_: events.append("clear"),
        })()
        page = FakePage("https://example.test/login")
        page.context = context
        page.goto = lambda *_args, **_kwargs: events.append("goto")
        args = argparse.Namespace(timeout_ms=100, wait_ms=0, max_items=2, max_chars=100)
        entry = {"login_url": "https://example.test/login", "login": "user", "password": "pass"}
        with patch.object(stealth, "_fill_login_fields", return_value=(False, False)):
            result = stealth.run_actions(page, [("login", True)], entry, args)
        self.assertEqual(events, ["clear", "goto"])
        self.assertEqual(result["steps"][0]["cookies_before_login"], 1)

    def test_safe_error_redacts_secrets_and_local_paths(self):
        error = RuntimeError("bad secret /home/user/file and /tmp/socket")
        safe = stealth._safe_error(error, ("secret",))
        self.assertNotIn("secret", safe)
        self.assertNotIn("/home/", safe)
        self.assertNotIn("/tmp/", safe)


class FakeBrowser:
    def __init__(self, page):
        self.page = page

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def new_page(self):
        return self.page


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def blocks(self):
        return stealth.web_registry.read_blocks(stealth.web_registry.active_path(self.root, "web"))

    def test_registry_flag_is_parsed_after_actions(self):
        args = stealth.build_parser().parse_args(
            ["example", "--search", "ia", "--extract", "a.teaser", "--registry"]
        )
        self.assertEqual(
            args.actions,
            [("search", "ia"), ("extract", "a.teaser"), ("registry", True)],
        )

    def test_registry_flag_is_not_a_web_action(self):
        args = stealth.build_parser().parse_args(["example", "--registry", "--text"])
        self.assertEqual([action for action in args.actions if action[0] != "registry"], [("text", True)])

    def test_append_web_block_writes_schema(self):
        text = "Titre de l'article\n" + "x" * 400
        result = {
            "success": True,
            "error": None,
            "error_code": None,
            "steps": [
                {"action": "search", "success": True, "query": "intelligence artificielle",
                 "url": "https://www.example.com/recherche/?q=ia"},
                {"action": "extract", "success": True, "selector": "a.teaser__link",
                 "items": [{"text": text, "href": "/monde/article_1.html"}]},
            ],
        }
        block_id = stealth._append_web_block(result, argparse.Namespace(handle="example"), root=self.root)
        self.assertEqual(block_id, 1)
        self.assertEqual(result["registry_ref"], "web_results[1]")
        block = self.blocks()[0]
        self.assertEqual(block["id"], 1)
        self.assertEqual(block["site"], "example")
        self.assertEqual(block["status"], "ok")
        self.assertEqual(block["query"], "intelligence artificielle")
        self.assertNotIn("error_code", block)
        self.assertRegex(block["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        item = block["items"][0]
        self.assertEqual(item["title"], "")
        self.assertEqual(item["label"], text)
        self.assertEqual(item["url"], "https://www.example.com/monde/article_1.html")
        self.assertIsNone(item["date"])
        self.assertEqual(item["excerpt"], text[:300])
        self.assertEqual(item["full_text"], text)

    def test_text_item_carries_official_title_and_step_url(self):
        text = "T" * 500
        result = {"success": True, "steps": [{"action": "text", "success": True, "text": text,
                                              "url": "https://www.example.com/monde/article_1.html",
                                              "page_title": "Titre officiel"}]}
        stealth._append_web_block(result, argparse.Namespace(handle="example"), root=self.root)
        item = self.blocks()[0]["items"][0]
        self.assertEqual(item["title"], "Titre officiel")
        self.assertEqual(item["url"], "https://www.example.com/monde/article_1.html")
        self.assertIsNone(item["date"])
        self.assertEqual(item["excerpt"], text[:300])

    def test_date_derived_from_url_path(self):
        self.assertEqual(stealth._date_from_url("https://x.fr/2025/11/17/article/"), "2025-11-17")
        self.assertIsNone(stealth._date_from_url("https://x.fr/article/"))

    def test_failed_run_is_persisted_with_empty_items(self):
        result = {
            "success": False,
            "error": "timeout",
            "error_code": "timeout",
            "steps": [{"action": "extract", "success": False, "error_code": "timeout"}],
        }
        stealth._append_web_block(result, argparse.Namespace(handle="example"), root=self.root)
        block = self.blocks()[0]
        self.assertEqual(block["status"], "error")
        self.assertEqual(block["error_code"], "timeout")
        self.assertEqual(block["items"], [])
        self.assertIsNone(block["query"])

    def test_second_block_gets_next_id(self):
        result = {"success": True, "steps": [{"action": "text", "success": True, "text": "corps"}]}
        args = argparse.Namespace(handle="example")
        stealth._append_web_block(result, args, root=self.root)
        stealth._append_web_block(result, args, root=self.root)
        self.assertEqual([block["id"] for block in self.blocks()], [1, 2])
        self.assertEqual(result["registry_ref"], "web_results[2]")


class MainRegistryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def run_main(self, argv, page, extra=()):
        module = types.SimpleNamespace(InvisiblePlaywright=lambda **kwargs: FakeBrowser(page))
        out = io.StringIO()
        code = None
        with ExitStack() as stack:
            stack.enter_context(patch.object(stealth, "_ensure_browser_runtime"))
            stack.enter_context(patch.object(stealth, "_load", return_value={"entries": {"example": {}}}))
            stack.enter_context(patch.dict(sys.modules, {"invisible_playwright": module}))
            stack.enter_context(patch.object(stealth.web_registry, "ROOT", self.root))
            stack.enter_context(patch.object(sys, "argv", ["stealth_fetch.py", *argv]))
            stack.enter_context(redirect_stdout(out))
            for manager in extra:
                stack.enter_context(manager)
            try:
                stealth.main()
            except SystemExit as exc:
                code = exc.code
        return code, json.loads(out.getvalue())

    def registry_file(self):
        return stealth.web_registry.active_path(self.root, "web")

    def test_registry_flag_is_filtered_and_ref_is_returned(self):
        page = FakePage("https://example.test/", body="Corps de page")
        code, output = self.run_main(["example", "--text", "--registry"], page)
        self.assertIsNone(code)
        self.assertEqual(output["registry_ref"], "web_results[1]")
        self.assertEqual([step["action"] for step in output["steps"]], ["text"])
        self.assertEqual(len(stealth.web_registry.read_blocks(self.registry_file())), 1)

    def test_no_registry_without_flag(self):
        page = FakePage("https://example.test/", body="Corps de page")
        code, output = self.run_main(["example", "--text"], page)
        self.assertIsNone(code)
        self.assertNotIn("registry_ref", output)
        self.assertFalse(self.registry_file().exists())

    def test_missing_actions_writes_nothing(self):
        page = FakePage("https://example.test/", body="Corps de page")
        code, output = self.run_main(["example", "--registry"], page)
        self.assertEqual(code, 2)
        self.assertEqual(output["error_code"], "missing_actions")
        self.assertFalse(self.registry_file().exists())

    def test_write_failure_exits_nonzero_without_ref(self):
        page = FakePage("https://example.test/", body="Corps de page")
        failure = patch.object(stealth.web_registry, "append_block", side_effect=OSError("disk full"))
        code, output = self.run_main(["example", "--text", "--registry"], page, extra=[failure])
        self.assertEqual(code, 1)
        self.assertEqual(output["error_code"], "registry_write_failed")
        self.assertNotIn("registry_ref", output)
        self.assertFalse(self.registry_file().exists())


class AutoExtractSearchTests(unittest.TestCase):
    """--search without --extract auto-collects result links (2026-11-16)."""

    def test_search_without_extract_populates_items(self):
        class FakeLocator:
            def __init__(self, text, href):
                self._text, self._href = text, href
            def inner_text(self, timeout=None):
                return self._text
            def evaluate(self, _script):
                return self._href

        class FakePage:
            def __init__(self):
                self.links = [
                                        FakeLocator("Example headline", "/news/2026-11-14/example-headline"),
                    FakeLocator("Second example headline", "/news/2026-11-15/second-example"),
                ]
            url = "https://www.example.com/recherche/"
            def locator(self, _selector):
                class LocatorList(list):
                    def all(self):
                        return list(self)
                    def count(self):
                        return 0
                return LocatorList(self.links)
            def goto(self, url, wait_until=None, timeout=None):
                self.url = url
            def title(self):
                return "Recherche | ExampleSite"
            def inner_text(self, selector, timeout=None):
                return "x" * 3000

        args = stealth.build_parser().parse_args(["example", "--search", "Example query"])
        args.actions = [("search", "Example query")]
        page = FakePage()
        steps = stealth.run_actions(page, args.actions, {"search_url": "https://www.example.com/recherche/?search_keywords={query}"}, args)
        search_step = next(s for s in steps["steps"] if s["action"] == "search")
        self.assertTrue(search_step["success"])
        self.assertTrue(search_step.get("auto_extract"))
        self.assertEqual(search_step["count"], 2)
        self.assertEqual(search_step["items"][0]["text"], "Second example headline")

    def test_web_items_uses_auto_extracted_search_items(self):
        steps = [
            {"action": "search", "success": True, "query": "Example query",
             "url": "https://www.example.com/recherche/", "auto_extract": True,
             "items": [{"text": "Example headline", "href": "/news/2026-11-14/x"}]},
        ]
        items, query = stealth._web_items(steps)
        self.assertEqual(query, "Example query")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://www.example.com/news/2026-11-14/x")
        self.assertEqual(items[0]["title"], "")


if __name__ == "__main__":
    unittest.main()

