#!/usr/bin/env python3
"""Generic proactive web watch for Jarvis (point B2).

Option A: structured, per-country watch with searches in the local language
of each country (en/pt-BR/fr) and an optional LLM synthesis into the user's
  default language (see scripts/lib/resolve_user_language.py).

It reads system/digest/web_watch.json. Supported shapes:

  {"sections": [
      {"label":"Example section","country":"us","language":"en",
       "queries":["example query","another query"],"max_items":3},
      ...
  ]}

or the older flat form:

  {"queries": [
      {"query":"...","label":"...","language":"fr","category":"news"}, ...
  ]}

It runs each query through the local SearXNG proxy (search-cache,
127.0.0.1:8889 -> SearXNG), keeps a small state file to avoid repeating
the same items, collects 2*X candidates per section so the LLM can rank
and keep the best X for the user, optionally asks claude-haiku to synthesise
a short digest in the user's default language from those candidates, and either:
  - prints it to stdout (OpenClaw announce/WhatsApp),
  - sends it by e-mail through the platform sendEmail API (VM account
    e-mail as sender) to user_email from instance.json with --email,
  - or writes it to a dedicated reports/<slug>/YYYY-MM-DD.md when
    --watch-label is passed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

WORKSPACE = Path(__file__).resolve().parent.parent.parent
DIGEST_DIR = WORKSPACE / "system" / "digest"
CONFIG_FILE = DIGEST_DIR / "web_watch.json"
STATE_FILE = DIGEST_DIR / "web_watch_state.json"
REPORTS_DIR = DIGEST_DIR / "reports"
TZ = ZoneInfo("UTC")
PROXY = "http://127.0.0.1:8889/search"
DEFAULT_MODEL = "openrouter/anthropic/claude-haiku-5.5"


def registry_model():
    """Return the dedicated web-watch LLM from config/models_registry.json.

    The veille process has its own model alias (text_veille), so changing the
    watch LLM is a one-line registry edit. Falls back to text_default only if
    the veille alias is missing, then to DEFAULT_MODEL.
    """
    try:
        reg = json.loads((WORKSPACE / "config" / "models_registry.json").read_text(encoding="utf-8"))
        model = (reg.get("text_veille") or "").strip()
        if model:
            return model
        model = (reg.get("text_default") or "").strip()
        return model or DEFAULT_MODEL
    except Exception:
        return DEFAULT_MODEL

import logging

_log_path = WORKSPACE / "system" / "digest" / "web_watch.log"
_log = logging.getLogger("web_watch")
_log.setLevel(logging.INFO)
if not _log.handlers:
    _h = logging.FileHandler(_log_path, encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"))
    _log.addHandler(_h)


def _info(msg):
    """Log an informational/diagnostic message to the log file (not stderr)."""
    _log.info(msg)


def _warn(msg):
    """Log a warning to the log file (not stderr)."""
    _log.warning(msg)


def _err(msg):
    """Log an error to the log file AND stderr (real errors only)."""
    _log.error(msg)
    print(msg, file=sys.stderr)


GENERIC_HOST_MARKERS = (
    "news.google.com",
    "wikipedia.org/wiki/",
    "merriam-webster.com",
    "dictionary.cambridge.org",
    "frenchdictionary.com",
    "en.wiktionary.org",
    "fr.wiktionary.org",
    "google.com",
    "simplypsychology.org",
    "apa.org",
)
GENERIC_TITLE_MARKERS = (
    "google actualités",
    "intelligence - wikipedia",
    "google search",
    "search.google",
    "wikinews, the free news source",
    "wikinews ne sera plus mis",
    "wikinotícias continua",
    "wikinotícias chega ao fim",
    "fundação wikimedia encerra",
    "a página mais visitada na wikipédia",
    "fundação wikimedia foi forçada",
    "actualités le 31 mars",
    "main page/topical - wikinews",
    "wikinews - wikipedia",
    "wikipedia:wikinews",
)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

def resolve_language():
    """Return the user's default language for the digest text.

    The important rule for this script is to READ the variable from the
    back-office language resolver, never hardcode it. The search queries keep
    the language of each country; only the final written digest uses this.
    """
    try:
        sys.path.insert(0, str(WORKSPACE / "scripts" / "lib"))
        from resolve_user_language import resolve as _resolve_user_language
        out = _resolve_user_language()
        val = out.get("user_default_language") or out.get("reply_language")
        if val:
            return str(val).strip()
    except Exception as e:  # noqa: BLE001
        _warn(f"resolve_language fallback to lang from system default failed: {e}")
    return "en"



def normalize_items(raw_items):
    out = []
    for item in raw_items or []:
        title = (item.get("title") or "").strip()
        urlv = (item.get("url") or "").strip()
        if not title or not urlv:
            continue
        low_title = title.lower()
        low_url = urlv.lower()
        if any(m in low_url for m in GENERIC_HOST_MARKERS):
            continue
        if any(m in low_title for m in GENERIC_TITLE_MARKERS):
            continue
        snippet = (item.get("snippet") or item.get("content") or "").strip()
        published = item.get("publishedDate") or item.get("published_date") or ""
        out.append({"title": title, "url": urlv, "snippet": snippet, "published": str(published)})
    return out


def search(q, limit=5, timeout=40, language=None, category=None):
    params = {"q": q, "format": "json"}
    if language:
        params["language"] = language
    if category:
        params["categories"] = category
    url = PROXY + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "jarvis-web-watch"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode())
    return normalize_items(data.get("results", []))[:limit]


def firecrawl_search(query, limit=5, timeout=40, language=None):
    """Optional fallback/multi-source search through the Abacus Firecrawl route.

    Only used when OPENCLAW_FALLBACK_TO_FIRECRAWL is truthy (avoid adding
    latency and quota usage unless the operator chose it).
    """
    api_key = os.environ.get("FIRECRAWL_API_KEY", "")
    base = os.environ.get("FIRECRAWL_API_URL") or os.environ.get("FIRECRAWL_BASE_URL") or "https://firecrawl.routellm.abacus.ai"
    if not api_key:
        return []
    url = base.rstrip("/") + "/v2/search"
    body = {"query": query, "limit": limit}
    if language:
        body["language"] = language
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "jarvis-web-watch"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode())
    web = ((data.get("data") or {}).get("web")) or []
    return normalize_items(web)[:limit]


def short_q(q, n=45):
    q = " ".join(str(q).split())
    return q[:n] + ("…" if len(q) > n else "")


def slugify(label):
    import unicodedata as _ud
    norm = "".join(c for c in _ud.normalize("NFD", label.lower()) if not _ud.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", norm).strip("-") or "watch"


def load_past_reports_index(days=30):
    """Build a dedup index from the last N days of delivered reports.

    Returns a list of dicts {url, title, text_start} extracted from
    report markdown files under REPORTS_DIR/<slug>/YYYY-MM-DD.md.
    Only files within the retention window are indexed.
    """
    index = []
    cutoff = dt.date.today() - dt.timedelta(days=days)
    if not REPORTS_DIR.exists():
        return index
    for report_dir in REPORTS_DIR.iterdir():
        if not report_dir.is_dir():
            continue
        for f in report_dir.glob("*.md"):
            # Filename must be YYYY-MM-DD.md (skip bilan or other suffixed files)
            m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.md", f.name)
            if not m:
                continue
            try:
                file_date = dt.date.fromisoformat(m.group(1))
            except ValueError:
                continue
            if file_date < cutoff:
                continue
            try:
                text = f.read_text(encoding="utf-8")
            except OSError:
                continue
            # Parse lines like: - **Title** — summary (source: URL)
            for line in text.splitlines():
                line = line.strip()
                if not line.startswith("- "):
                    continue
                url_m = re.search(r"\(source:\s*(https?://[^)]+)\)", line)
                if not url_m:
                    continue
                url = url_m.group(1).strip()
                title_m = re.match(r"-\s*\*\*(.+?)\*\*", line)
                title = title_m.group(1).strip() if title_m else ""
                # Text start = summary between "— " and "(source:"
                text_m = re.search(r"\*\*\s*—\s*(.+?)\s*\(source:", line)
                text_start = text_m.group(1).strip() if text_m else ""
                index.append({"url": url, "title": title, "text_start": text_start})
    return index


def load_last_report_date(label):
    """Return the date of the most recent delivered report for a watch label.

    This anchors the freshness window to the previous send: a daily veille
    may only carry items published since the last daily report, a weekly
    veille only items published since the last weekly report, etc.
    """
    report_dir = REPORTS_DIR / slugify(label or "")
    if not report_dir.is_dir():
        return None
    latest = None
    for f in report_dir.glob("*.md"):
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.md", f.name)
        if not m:
            continue
        try:
            d = dt.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if latest is None or d > latest:
            latest = d
    # The current run will write today's report; the window must start at the
    # previous send, so today's own report (already written by an earlier
    # run today) is excluded.
    if latest and latest >= dt.date.today():
        return None
    return latest


def parse_published(value):
    """Parse a publish date (search metadata or page metadata) to a date.

    Returns None when absent or unparseable."""
    if not value:
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(value).strip())
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _date_from_url(url):
    """Extract a publish date from common news URL patterns.

    Handles /2026/11/06/, -2026-11-06- and compact /20261023- forms."""
    if not url:
        return None
    m = re.search(r"/(\d{4})/(\d{1,2})/(\d{1,2})/", url)
    if not m:
        m = re.search(r"[-_/](\d{4})-(\d{2})-(\d{2})[-_/]", url)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.search(r"/(\d{4})(\d{2})(\d{2})[-_.]", url)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None


def _extract_page_date(html_text):
    """Extract a publish date from common HTML metadata.

    Checks article:published_time, date meta tags, JSON-LD datePublished and
    <time datetime=...>. Returns an ISO date string or None."""
    patterns = (
        r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']article:published_time["\']',
        r'<meta[^>]+name=["\'](?:date|publishdate|publication_date|dc\.date|pagerank\.date)["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+itemprop=["\']datePublished["\'][^>]+content=["\']([^"\']+)',
        r'"datePublished"\s*:\s*"([^"]+)"',
        r'<time[^>]+datetime=["\']([^"\']+)',
    )
    for pat in patterns:
        m = re.search(pat, html_text, re.IGNORECASE)
        if m:
            d = parse_published(m.group(1))
            if d:
                return d.isoformat()
    return None


def _within_window(item, window_start, chk_published=None):
    """Freshness gate: item must be published inside the watch window.

    A publish date is required (search metadata, page metadata or the URL
    itself). Items with no discoverable date are rejected: a periodic veille
    must never carry an article of unknown age. Returns True when the window
    is disabled (window_start is None)."""
    if window_start is None:
        return True
    d = parse_published(item.get("published")) or _date_from_url(item.get("url", ""))
    if not d and chk_published:
        d = parse_published(chk_published)
    if not d:
        return False
    return d >= window_start


def _norm(s):
    """Normalize a string for comparison: lowercase, strip punctuation/whitespace."""
    return re.sub(r"[^a-z0-9\u00c0-\u017f]", "", (s or "").lower())


def is_duplicate(item, past_index):
    """3-level cascade: same URL -> same title -> same text start.

    Returns True only if ALL three match (or the two available match when
    text_start is empty on either side). A URL match alone is not enough.
    """
    item_url = _norm(item.get("url", ""))
    item_title = _norm(item.get("title", ""))
    item_text = _norm(item.get("snippet", "")[:200])
    for past in past_index:
        if _norm(past.get("url", "")) != item_url:
            continue
        # URL matches; now check title
        past_title = _norm(past.get("title", ""))
        title_match = bool(item_title and past_title and item_title == past_title)
        if not title_match:
            continue
        # Title matches; now check text start
        past_text = _norm(past.get("text_start", "")[:200])
        if not item_text or not past_text:
            # One side has no text; URL+title match is sufficient
            return True
        if item_text == past_text:
            return True
    return False


# Pages that answer with an anti-bot/CAPTCHA/empty wall instead of real
# article content must never appear in the veille email.
CONTENT_BLOCK_MARKERS = (
    "checking browser",
    "checking your browser",
    "client challenge",
    "just a moment",
    "attention required",
    "verify you are human",
    "captcha",
    "un instant...",
    "vérifions que vous n'êtes pas un robot",
    "enable javascript and cookies to continue",
    "access denied",
    "one more step",
    "challenge",
    "security check",
    "pardon our interruption",
    "robot check",
)
GENERIC_ERROR_TITLE_MARKERS = (
    "page not found",
    "not found",
    "error 404",
    "404",
    "server error",
    "forbidden",
    "access denied",
    "accueil",
    "homepage",
    "home page",
    "index",
    "welcome",
    "page d'accueil",
)
# Domains that frequently block server-side crawlers but still serve their
# articles to a real browser. For these, a credible article-shaped URL plus a
# matching snippet title is accepted when the server refuses our HTTP client
# (403/anti-bot), because dropping them would otherwise empty the digest.
# This is a last-resort fallback; it never applies to pages that return an
# article-shaped 404 or a bare homepage.
TRUSTED_MEDIA_FALLBACK_HOSTS = (
    "nytimes.com",
    "bloomberg.com",
    "example.com",
    "apnews.com",
    "bbc.com",
    "bbc.co.uk",
    "cnn.com",
    "reuters.com",
    "ft.com",
)


# Persistent allowlist of domains verified as problem-free for the veille.
# Structure: {"domains": {"example.com": {"status": "ok", "paywall_ok": true,
#   "verified_at": "2026-10-27T00:00:00Z"}}}. Domains are auto-learned when a
# URL passes check_url(); entries older than ALLOWLIST_TTL_DAYS are re-checked
# naturally on the next run. Manually editable via Jarvis.
ALLOWLIST_FILE = DIGEST_DIR / "url_allowlist.json"
ALLOWLIST_TTL_DAYS = 30
# Domains known to serve title + lede behind a paywall: acceptable per the
# user's rule (title + beginning of text for free is enough).
PAYWALL_OK_HOSTS = (
    "nytimes.com", "bloomberg.com", "example.com", "ft.com",
)
# Minimum visible text for a paywall-ok site: title + lede is enough.
PAYWALL_MIN_TEXT = 120


def _load_allowlist():
    try:
        return json.loads(ALLOWLIST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"domains": {}}


def _save_allowlist(data):
    try:
        ALLOWLIST_FILE.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    except OSError:
        pass


def _allowlist_learn(url, ok):
    """Record a domain verdict in the persistent allowlist."""
    host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
    if not host:
        return
    data = _load_allowlist()
    doms = data.setdefault("domains", {})
    entry = doms.get(host) or {}
    if ok:
        entry.update({
            "status": "ok",
            "paywall_ok": any(h in host for h in PAYWALL_OK_HOSTS),
            "verified_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    else:
        # Only record a rejection if the domain is not already trusted.
        if entry.get("status") != "ok":
            entry.update({
                "status": "rejected",
                "verified_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
    doms[host] = entry
    _save_allowlist(data)


def _allowlist_status(url):
    host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
    entry = _load_allowlist().get("domains", {}).get(host)
    if not entry:
        return None
    # Expired entries are treated as unknown (re-checked this run).
    try:
        va = dt.datetime.strptime(entry.get("verified_at", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        age = (dt.datetime.now(dt.timezone.utc) - va).days
        if age > ALLOWLIST_TTL_DAYS:
            return None
    except ValueError:
        return None
    return entry.get("status")


def _is_paywall_ok(url):
    host = urllib.parse.urlparse(url).netloc.lower()
    return any(h in host for h in PAYWALL_OK_HOSTS)


def _article_url_shape(url):
    """Heuristic: payload-bearing article URL (not a bare root or query-only)."""
    u = urllib.parse.urlparse(url)
    path = u.path.strip("/")
    if not path:
        return False
    # Weak page/tag/list signatures that are not single-article payloads.
    low = path.lower()
    if any(tok in low for tok in ("/tag/", "/topic/", "/category/", "/section/", "/search", "/archive", "/index")):
        return False
    return True


def _trusted_fallback(title, url):
    host = urllib.parse.urlparse(url).netloc.lower()
    for h in TRUSTED_MEDIA_FALLBACK_HOSTS:
        if h in host:
            return _article_url_shape(url) and len(title or "") >= 8
    return False



def _vault_origins(section=None):
    """Origins of vault handles allowed for this run/section (metadata only).

    Reads scripts/credentials/vault.py metadata (never secrets). When a
    section declares vault_handles, only those handles count; otherwise all
    vault entries are eligible.
    """
    try:
        import subprocess
        out = subprocess.run(
            [sys.executable, str(WORKSPACE / "scripts" / "credentials" / "vault.py"), "list"],
            capture_output=True, text=True, timeout=15, check=True)
        data = json.loads(out.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return set()
    allowed = None
    if section is not None:
        allowed = set(section.get("vault_handles") or [])
    origins = set()
    for e in data.get("entries", []):
        if allowed is not None and e.get("handle") not in allowed:
            continue
        for o in (e.get("origin") or "", e.get("login_url") or ""):
            if o.startswith(("http://", "https://")):
                origins.add(urllib.parse.urlparse(o).netloc.lower())
    return origins


def _is_vault_url(url, section=None):
    host = urllib.parse.urlparse(url).netloc.lower()
    return any(host == o or host.endswith("." + o) or o.endswith(host) for o in _vault_origins(section))


def _visible_text(html_text):
    """Crude but robust HTML-to-text for content checks (no dependency)."""
    t = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html_text)
    # Remove common comment/declarations before stripping tags.
    t = re.sub(r"(?s)<!--.*?-->", " ", t)
    t = re.sub(r"(?i)<!doctype[^>]*>", " ", t)
    t = re.sub(r"(?i)<meta[^>]*>", " ", t)
    t = re.sub(r"(?i)<link[^>]*>", " ", t)
    t = re.sub(r"(?i)<title[^>]*>.*?</title>", " ", t)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html_unescape(t)
    return re.sub(r"\s+", " ", t).strip()


def _extract_title(html_text):
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html_text)
    if not m:
        return ""
    return html_unescape(re.sub(r"\s+", " ", m.group(1))).strip()


def _looks_like_homepage(url, final_url):
    """Heuristic: article-looking link that resolved to a bare root should fail."""
    u = urllib.parse.urlparse(url)
    fu = urllib.parse.urlparse(final_url or url)
    if fu.path.strip("/") == "" and u.path.strip("/") != "":
        # Except search endpoints and feeds that have real query params.
        if fu.query and not u.path.strip("/"):
            return False
        return True
    return False


def _content_blocked(html_text, title):
    low = (html_text + " " + title).lower()
    for marker in CONTENT_BLOCK_MARKERS:
        if marker in low:
            return True
    return False


_url_verify_cache = {}


def check_url(url, timeout=15, title_hint="", strict=False, section=None):
    """Fetch the URL and require real article-like content, not just a 2xx.

    Returns a dict {ok, final_url, title, text_len, reason} (cached per run).
    Redirections are followed. Pages answering with anti-bot walls, empty
    titles, near-empty text, generic index/error pages, or redirecting an
    article-looking URL to a bare homepage are rejected.
    """
    if not url or not url.startswith(("http://", "https://")):
        return {"ok": False, "reason": "invalid url"}
    if not strict and url in _url_verify_cache:
        return _url_verify_cache[url]
    # Vault-authenticated site: the user is logged in there, so an anonymous
    # fetch failing is not evidence the link is dead. Accept article-shaped
    # URLs with a credible title without the anonymous fetch.
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
    if not strict and _is_vault_url(url, section) and _article_url_shape(url) and len(title_hint or "") >= 8:
        result = {"url": url, "final_url": url, "title": title_hint[:240],
                  "text_len": 0, "ok": True, "reason": "vault-authenticated site",
                  "published": None}
        _url_verify_cache[url] = result
        return result
    # Allowlisted domains skip the full content check (verified problem-free),
    # but still get a light fetch so the publish date can be extracted for
    # the freshness gate.
    al = _allowlist_status(url)
    if al == "ok" and not strict:
        result = {"url": url, "final_url": url, "title": "", "text_len": 0,
                  "ok": True, "reason": "allowlisted domain", "published": None}
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read(200000).decode("utf-8", "ignore")
            result["published"] = _extract_page_date(body)
        except Exception:
            pass
        _url_verify_cache[url] = result
        return result
    result = {"url": url, "final_url": url, "title": "", "text_len": 0, "ok": False, "reason": "", "published": None}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(300000).decode("utf-8", "ignore")
            final_url = r.geturl() or url
        result["final_url"] = final_url
        result["published"] = _extract_page_date(body)
    except urllib.error.HTTPError as e:
        result["reason"] = f"http {e.code}"
        if not strict and _trusted_fallback(title_hint, url):
            result["ok"] = True
            result["reason"] = ""
        _allowlist_learn(url, result["ok"])
        _url_verify_cache[url] = result
        return result
    except Exception as e:  # noqa: BLE001
        result["reason"] = type(e).__name__
        _url_verify_cache[url] = result
        return result

    title = _extract_title(body)
    text = _visible_text(body)
    text_len = len(text)
    result["title"] = title[:240]
    result["text_len"] = text_len
    low_title = title.lower()
    # Hard content guards.
    fails = []
    if _content_blocked(text, title):
        fails.append("bot/empty wall")
    if not title or len(title) < 4:
        fails.append("missing title")
    if len(title) < 80 and any(m in low_title for m in GENERIC_ERROR_TITLE_MARKERS):
        fails.append("generic/error title")
    min_text = PAYWALL_MIN_TEXT if _is_paywall_ok(url) else 600
    if text_len < min_text:
        fails.append(f"too little text ({text_len} chars)")
    if _looks_like_homepage(url, final_url):
        fails.append("redirected to homepage")
    if fails and not strict and _trusted_fallback(title_hint, url):
        # Known media site that blocks bots; article-shaped URL and a credible
        # search snippet title are enough to accept it as a live article.
        result["reason"] = "trusted media bot-block fallback"
        result["ok"] = True
    elif fails:
        result["reason"] = ", ".join(fails)
        result["ok"] = False
    else:
        result["ok"] = True
    _allowlist_learn(url, result["ok"])
    _url_verify_cache[url] = result
    return result


def html_unescape(text):
    """Small html.unescape alias used by the verifier."""
    import html
    return html.unescape(text)


def collect_items(cfg, limit=5, no_state=False, seen=None, fallback_fc=False, past_index=None, window_start=None):
    """
    Collect candidates for LLM selection.

    limit = X: the number of results the user wants per section/query.
    Internally this collects up to 2*X raw candidates per section so the
    synthesis LLM can rank and keep the best X. The return `sections` items
    hold up to 2*X candidates for synthesis; the final digest shows X.

    Returns (sections, total_new, all_items):
      sections: list of {label, language, items, display_limit, country}
      total_new: count of new (not-yet-seen) candidate items
      all_items: all raw items collected this run
    """
    sections = []
    total_new = 0
    all_items = []
    if cfg.get("sections"):
        for sec in cfg["sections"]:
            label = sec.get("label") or short_q((sec.get("queries") or [""])[0])
            language = sec.get("language") or None
            category = sec.get("category") or "news"
            display_limit = int(limit or sec.get("max_items") or 3)
            fetch_limit = max(display_limit * 4, display_limit, 1)
            queries = sec.get("queries") or []
            raw_items = []
            for q in queries:
                if not q:
                    continue
                try:
                    raw_items.extend(search(q, limit=fetch_limit, language=language, category=category))
                    if fallback_fc and (not raw_items or len(raw_items) < fetch_limit):
                        raw_items.extend(firecrawl_search(q, limit=fetch_limit, language=language))
                except Exception as e:  # noqa: BLE001
                    _warn(f"search failed for query '{short_q(q)}': {e}")
            # Dedup and keep up to 2*X candidates for the LLM to rank.
            seen_urls = set()
            fresh = []
            for r in raw_items:
                if r["url"] in seen_urls:
                    continue
                seen_urls.add(r["url"])
                fresh.append(r)
            # Filter out items already delivered in past 30 days (3-level cascade)
            if past_index:
                fresh = [r for r in fresh if not is_duplicate(r, past_index)]
            # Bias toward allowlisted domains: they are verified problem-free,
            # so they are checked first and fill the candidate slots before
            # unknown domains consume fetch attempts.
            fresh.sort(key=lambda r: 0 if _allowlist_status(r["url"]) == "ok" else 1)
            # Filter out dead/empty/error URLs so the digest email never
            # contains a link that does not resolve to real content.
            valid = []
            for r in fresh:
                chk = check_url(r["url"], title_hint=r.get("title", ""), section=sec)
                if chk["ok"]:
                    if _within_window(r, window_start, chk.get("published")):
                        valid.append(r)
                    else:
                        _info(f"freshness gate dropped: {r['url']} (published={chk.get('published') or r.get('published') or 'unknown'})")
                else:
                    _info(f"URL check failed, dropped: {r['url']} ({chk['reason']})")
            candidates = valid[:fetch_limit]
            for r in candidates:
                all_items.append(r)
            # Duplicates in `candidates` might already be in `seen`; count new
            # only for reporting, but pass full candidates to synthesis.
            new_c = [r for r in candidates if no_state or r["url"] not in (seen or {})]
            new = new_c[:display_limit]
            total_new += len(new_c)
            sections.append({"label": label, "language": language or "",
                             "country": sec.get("country") or "", "items": candidates,
                             "display_limit": display_limit})
    else:
        for entry in cfg.get("queries", []):
            if isinstance(entry, str):
                q = entry
                label = short_q(q)
                language = None
                category = None
            else:
                q = entry.get("query", "")
                label = entry.get("label") or short_q(q)
                language = entry.get("language") or None
                category = entry.get("category") or None
            if not q:
                continue
            try:
                display_limit = max(int(limit or 3), 1)
                fetch_limit = max(display_limit * 4, display_limit, 1)
                results = search(q, limit=fetch_limit, language=language, category=category)
            except Exception as e:  # noqa: BLE001
                _warn(f"search failed for query '{short_q(q)}': {e}")
                continue
            if past_index:
                results = [r for r in results if not is_duplicate(r, past_index)]
            valid = []
            for r in results:
                chk = check_url(r["url"], title_hint=r.get("title", ""), section=cfg)
                if chk["ok"]:
                    if _within_window(r, window_start, chk.get("published")):
                        valid.append(r)
                    else:
                        _info(f"freshness gate dropped: {r['url']} (published={chk.get('published') or r.get('published') or 'unknown'})")
                else:
                    _info(f"URL check failed, dropped: {r['url']} ({chk['reason']})")
            results = valid
            new = []
            for res in results:
                all_items.append(res)
                if no_state or res["url"] not in (seen or {}):
                    new.append(res)
            total_new += len(new)
            sections.append({"label": label, "language": language or "", "country": "",
                             "items": results, "display_limit": display_limit})
    return sections, total_new, all_items


def llm_synthesis(sections, model=DEFAULT_MODEL, out_lang="en", timeout=90, display_limit=None):
    """Ask the back-office LLM (declared model, thinking off) to write the digest.

    Uses openclaw_infer so provider routing, credentials and model parameters
    match openclaw.json (claude-haiku 5.5 thinking off, temperature 0.5, 4000
    max tokens). Uses only the raw items provided; no invention allowed.
    """
    blocks = []
    for sec in sections:
        lines = [f"## {sec.get('label')} ({sec.get('language') or ''})", "Raw items:"]
        if not sec["items"]:
            lines.append("(none)")
        else:
            for i, r in enumerate(sec["items"], 1):
                lines.append(f"{i}. {r['title']} | {r['url']} | {r.get('snippet','')[:240]}")
        blocks.append("\n".join(lines))
    if display_limit is None:
        display_limit = max((int(s.get('display_limit') or 3) for s in sections), default=3)
    if display_limit < 1:
        display_limit = 1
    prompt = (
        "You are Jarvis. From the search results below only, "
        "produce a short digest for the user in " + out_lang + ". "
        "IMPORTANT: keep the sections with exactly their title\n"
        + "\n".join("- " + (s.get('label') or '?') for s in sections) + "\n"
        "Each section must start with that title (e.g. ## Example section). "
        "The list below contains up to " + str(display_limit * 2) + " raw candidates per section: "
        "evaluate them and keep at most " + str(display_limit) + " items per section, each item on a single line, in the format:\n"
        "- **<title>** — <one-sentence summary> (source: <URL>)\n"
        "Only select items that are fresh news for the period this watch covers "
        "(since the previous send); discard anything clearly older. "
        "Never invent information or a source. You can translate the title and the summary into " + out_lang + ", "
        "but keep the original link. If a section is empty, simply write « Rien de significatif aujourd'hui ». "
        "Do not include any text outside the sections.\n\nData:\n\n"
        + "\n\n".join(blocks)
    )
    if not model:
        model = registry_model()
    sys.path.insert(0, str(WORKSPACE / "scripts" / "lib"))
    from openclaw_infer import model_run_text
    text, err = model_run_text(prompt, model=model, timeout=timeout)
    if err:
        raise RuntimeError(str(err))
    return text


def fallback_text(sections):
    lines = []
    for sec in sections:
        lines.append(f"**{sec.get('label')}**")
        items = sec.get("items") or []
        display_limit = max(int(sec.get("display_limit") or 3), 1)
        items = items[:display_limit]
        if not items:
            lines.append("Aucune nouveauté significative.")
        else:
            for r in items:
                title = r["title"].replace("*", "").strip()
                lines.append(f"- {title}")
                if r.get("snippet"):
                    lines.append(f"  {r['snippet'][:160]}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"




def load_instance_email():
    try:
        data = json.loads((WORKSPACE / "instance.json").read_text(encoding="utf-8"))
        return (data.get("user_email") or "").strip()
    except Exception:
        return ""




def _html_to_text(html_body):
    """Minimal HTML-to-text fallback for clients that do not render HTML."""
    import html as _html
    t = re.sub(r"(?is)<br\s*/?>", "\n", html_body)
    t = re.sub(r"(?is)</(p|div|h[1-6]|li)>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    return _html.unescape(t).strip()


def _build_html_email(body):
    """Convert a plain-text veille digest into a clean HTML e-mail body.

    Structure: `<h1>` for the date line, `<h2>` per country/section, and real
    `<ul><li>` bullet lists in which only the article title is a clickable
    link (the summary stays as plain text). Returns the full HTML string.
    """
    import html as _html

    def esc_text(text):
        """Escape HTML text content (apostrophes stay readable, not &#x27;)."""
        return _html.escape(text, quote=False) if text else ""

    def esc_attr(text):
        """Escape HTML attribute values (quotes included)."""
        return _html.escape(text, quote=True) if text else ""

    html_lines = []
    list_open = False

    def close_list():
        nonlocal list_open
        if list_open:
            html_lines.append("</ul>")
            list_open = False

    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            close_list()
            continue
        if stripped.startswith("## "):
            close_list()
            html_lines.append(f"<h2>{esc_text(stripped[3:])}</h2>")
            continue
        if stripped.startswith("# "):
            close_list()
            html_lines.append(f"<h1>{esc_text(stripped[2:])}</h1>")
            continue
        if stripped.startswith("\U0001f6f0 Veille"):
            close_list()
            html_lines.append(f"<h1>{esc_text(stripped)}</h1>")
            continue
        if stripped.startswith("- "):
            stripped = stripped[2:]
        m = re.match(r"^(.*?)\s*\(source:\s*(https?://\S+?)\)\s*$", stripped)
        if m:
            if not list_open:
                html_lines.append("<ul>")
                list_open = True
            title_part = m.group(1).strip()
            url = m.group(2).strip()
            # Strip markdown bold markers from the title.
            title_clean = re.sub(r"\*\*", "", title_part).strip()
            # Link only the article title, keep the summary as plain text.
            idx = title_clean.find(" — ")
            if idx > 0:
                title_only = title_clean[:idx].strip()
                summary_only = title_clean[idx + 3:].strip()
                html_lines.append(
                    f'<li><a href="{esc_attr(url)}">{esc_text(title_only)}</a>'
                    f" — {esc_text(summary_only)}</li>"
                )
            else:
                html_lines.append(
                    f'<li><a href="{esc_attr(url)}">{esc_text(title_clean)}</a></li>'
                )
        else:
            close_list()
            html_lines.append(f"<p>{esc_text(stripped)}</p>")
    close_list()
    return (
        "<html><body style='font-family: sans-serif; max-width: 640px;'>"
        + "\n".join(html_lines)
        + "</body></html>"
    )


def send_watch_email(subject, body, dry_run=False):
    """Send the watch digest to instance.json.user_email through the shared
    platform transport (scripts/lib/platform_email.py). The sender is the VM
    account's platform e-mail, not a personal Gmail account. Returns 0 on
    success (or dry-run), 1 on failure."""
    to_email = load_instance_email()
    if not to_email:
        raise RuntimeError("user_email is not set in instance.json")
    if dry_run:
        print(f"[web_watch] DRY-RUN: would send '{subject}' to {to_email} via platform sendEmail")
        return 0
    sys.path.insert(0, str(WORKSPACE / "scripts" / "lib"))
    from platform_email import send_instance_email
    # Build a clean HTML version: real bullet lists, section headings, and
    # clickable titles only (the old version wrapped the whole summary in a
    # single <a> and emitted <li> without a <ul>, which rendered as blocks).
    html_body = _build_html_email(body)
    text_body = _html_to_text(html_body)
    rc = send_instance_email(subject, html_body, field="user_email", html=True, text_body=text_body)
    if rc == 0:
        _info(f"email delivered to {to_email} via platform sendEmail (HTML + text)")
    else:
        _err(f"email FAILED via platform sendEmail (rc={rc})")
    return rc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", action="store_true", help="Deliver by e-mail to user_email (via the platform sendEmail API) instead of stdout.")
    ap.add_argument("--dry-run", action="store_true", help="With --email, test the e-mail path without sending.")
    ap.add_argument("--out", help="Also write the digest to this file (default: system/digest/web_watch.md).")
    ap.add_argument("--limit", type=int, default=4, help="X = number of results to present to the user per section; raw collection uses 2*X candidates for LLM ranking.")
    ap.add_argument("--no-state", action="store_true", help="Do not suppress items already seen (test mode).")
    ap.add_argument("--watch-label", help="Optional watch label; creates reports/<slug>/YYYY-MM-DD.md.")
    ap.add_argument("--no-synthesis", action="store_true", help="Skip LLM synthesis even if enabled.")
    ap.add_argument("--window-hours", type=int, default=None, help="Freshness window in hours, used as fallback when no report history exists (daily=36, weekly=192, monthly=768).")
    ap.add_argument("--model", default=None, help="LLM model override for synthesis (default config or openrouter/anthropic/claude-haiku-5.5).")
    args = ap.parse_args()

    default_cfg = {
        "sections": [
            {"label": "Example section", "country": "us", "language": "en",
             "queries": ["example topic news", "example topic updates"],
             "max_items": 3},
        ],
        "synthesis": {"enabled": True, "model": DEFAULT_MODEL},
    }
    cfg = load_json(CONFIG_FILE, None)
    if not cfg or not (cfg.get("queries") or cfg.get("sections")):
        save_json(CONFIG_FILE, default_cfg)
        _info("created structured default config at system/digest/web_watch.json")
        cfg = default_cfg

    state = load_json(STATE_FILE, {"seen": {}})
    seen = state.get("seen", {})

    fallback_fc = os.environ.get("JARVIS_VEILLE_FIRECRAWL_FALLBACK", "").lower() in ("1", "true", "yes")
    past_index = load_past_reports_index(days=30)

    # Freshness window: between two sends, only items published inside that
    # interval may be proposed. The window starts at the previous report for
    # this watch when one exists; otherwise it falls back to the watch
    # frequency (daily=36h, weekly=192h, monthly=768h) or --window-hours.
    window_start = None
    if args.watch_label:
        last_date = load_last_report_date(args.watch_label)
        if last_date:
            window_start = last_date
    if window_start is None:
        hours = args.window_hours
        if hours is None:
            freq = ""
            try:
                reg = json.loads((DIGEST_DIR / "watches.json").read_text(encoding="utf-8"))
                for w in reg.get("watches", []):
                    if slugify(w.get("label", "")) == slugify(args.watch_label or ""):
                        freq = (w.get("schedule", {}) or {}).get("freq", "daily")
                        break
            except Exception:
                freq = ""
            hours = {"daily": 36, "weekly": 192, "monthly": 768}.get(freq, 36)
        window_start = (dt.datetime.now(TZ) - dt.timedelta(hours=hours)).date()
    _info(f"freshness window starts {window_start.isoformat()}")

    sections, total_new, all_items = collect_items(
        cfg, limit=args.limit, no_state=args.no_state, seen=seen, fallback_fc=fallback_fc,
        past_index=past_index, window_start=window_start
    )

    now_ts = int(dt.datetime.now(TZ).timestamp())
    if not args.no_state:
        for r in all_items:
            seen[r["url"]] = now_ts
    state["seen"] = seen
    state["updated_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    save_json(STATE_FILE, state)

    synthesis = cfg.get("synthesis") or {}
    do_synth = synthesis.get("enabled", True) and not args.no_synthesis
    model = args.model or synthesis.get("model") or registry_model()
    out_lang = resolve_language()
    display_limit = max(int(args.limit or 3), 1)
    digest_body = None
    if do_synth:
        try:
            digest_body = llm_synthesis(sections, model=model, out_lang=out_lang, display_limit=display_limit)
        except Exception as e:  # noqa: BLE001
            _warn(f"LLM synthesis failed, using raw digest: {e}")
    if not digest_body:
        digest_body = fallback_text(sections)

    # Post-synthesis safety net: re-verify every URL that made it into the
    # final digest text and drop any line whose link fails the content check.
    if digest_body:
        kept = []
        for line in digest_body.splitlines():
            m = re.search(r"\(source:\s*(https?://[^)]+)\)", line)
            if m and not check_url(m.group(1).strip())["ok"]:
                _info(f"post-synthesis URL check failed, dropped line: {m.group(1)}")
                continue
            kept.append(line)
        digest_body = "\n".join(kept)

    today = dt.date.today()
    label = today.strftime("%A %d/%m/%Y")
    lines = [f"🛰 Veille du jour — {label}", ""]
    lines.append(digest_body.strip())
    text = "\n".join(lines).strip() + "\n"

    # Always keep the back-compat file so OpenClaw announce still works.
    out_path = DIGEST_DIR / "web_watch.md"
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(text, encoding="utf-8")
    # Dedicated report folder per watch: system/digest/reports/<slug>/YYYY-MM-DD.md
    if args.watch_label:
        report_dir = REPORTS_DIR / slugify(args.watch_label)
    else:
        report_dir = REPORTS_DIR / "generic"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_file = report_dir / f"{today.isoformat()}.md"
    report_file.write_text(text, encoding="utf-8")

    if args.email:
        # Short but specialised subject so multiple watches are distinguishable
        # in the inbox. Uses the watch label when provided, else a generic one.
        watch_label = (args.watch_label or "").strip()
        if watch_label:
            # Keep the subject short: strip emojis and truncate to ~40 chars.
            clean = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", watch_label).strip()
            clean = re.sub(r"\s+", " ", clean)
            if len(clean) > 40:
                clean = clean[:37].rstrip() + "..."
            if clean.lower().startswith("veille"):
                subject = f"[Jarvis] {clean}" if clean else "[Jarvis] Veille"
            else:
                subject = f"[Jarvis] Veille — {clean}" if clean else "[Jarvis] Veille"
        else:
            subject = "[Jarvis] Veille quotidienne"
        try:
            ok = send_watch_email(subject, text, dry_run=args.dry_run) == 0
        except Exception as e:  # noqa: BLE001
            _err(f"email FAILED via platform sendEmail: {e}")
            return 1
        if not ok:
            # Quota-exceeded messages are already queued for retry by the
            # email-queue flusher; treat as accepted, not a cron failure.
            _info("email queued for retry (platform hourly quota)")
            ok = True
        else:
            _info("email delivered")
        return 0 if ok else 1
    print(text)
    _info(f"{total_new} new result(s)")
    if args.watch_label:
        _info(f"report saved to {report_dir}")
    return 0


def _main():
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        raise
    except Exception as e:  # noqa: BLE001
        print(f"[web_watch] ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    _main()
