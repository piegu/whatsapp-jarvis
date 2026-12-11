#!/usr/bin/env python3
"""Caching proxy in front of SearXNG (0 token).

OpenClaw's web_search plugin points at this proxy (127.0.0.1:8889). Identical
or semantically near-identical queries (bekko embedding via the intent
server, cosine >= SEM_THRESHOLD) are answered from a sqlite cache instead of
hitting the metasearch engines again. Time-sensitive queries get a short TTL.
Fail-open: any cache error falls through to the live SearXNG.
"""
import json
import math
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
DB = WORKSPACE / "system" / "digest" / "search_cache.sqlite"
UPSTREAM = "http://127.0.0.1:8888"
EMBED_URL = "http://127.0.0.1:8766/embed"
PORT = 8889
TTL_DEFAULT = 6 * 3600
TTL_FRESH = 15 * 60
MAX_ROWS = 1500
SEM_THRESHOLD = 0.72
SEM_SCAN = 400
FRESH_RE = re.compile(r"\b(today|aujourd'?hui|now|maintenant|news|actualit|latest|dernier|météo|meteo|weather|cours|prix|price|score|live|hoje|agora|notícia)", re.I)
lock = threading.Lock()


def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=5)
    c.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, q TEXT, ts REAL, ttl REAL, vec TEXT, body BLOB, hits INTEGER DEFAULT 0)")
    return c


def embed(text):
    try:
        req = urllib.request.Request(EMBED_URL, json.dumps({"text": text}).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=1.5) as r:
            return json.loads(r.read())["vec"]
    except Exception:
        return None


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b))


def make_key(params):
    q = " ".join(params.get("q", [""])[0].lower().split())
    rest = sorted((k, v[0]) for k, v in params.items() if k != "q")
    return q, json.dumps([q, rest])


def lookup(c, q, key, now):
    row = c.execute("SELECT body, ts, ttl FROM cache WHERE key=?", (key,)).fetchone()
    if row and now - row[1] < row[2]:
        c.execute("UPDATE cache SET hits=hits+1 WHERE key=?", (key,))
        c.commit()
        return row[0], "exact"
    vec = embed(q)
    if vec:
        suffix = json.dumps(json.loads(key)[1])
        best = None
        for k, ts, ttl, v, body in c.execute("SELECT key, ts, ttl, vec, body FROM cache WHERE vec IS NOT NULL AND ts > ? ORDER BY ts DESC LIMIT ?", (now - TTL_DEFAULT, SEM_SCAN)):
            if now - ts >= ttl or json.dumps(json.loads(k)[1]) != suffix:
                continue
            sim = cosine(vec, json.loads(v))
            if sim >= SEM_THRESHOLD and (best is None or sim > best[0]):
                best = (sim, body, k)
        if best:
            c.execute("UPDATE cache SET hits=hits+1 WHERE key=?", (best[2],))
            c.commit()
            return best[1], f"semantic({best[0]:.3f})"
    return None, vec


def store(c, q, key, vec, body, now):
    ttl = TTL_FRESH if FRESH_RE.search(q) else TTL_DEFAULT
    c.execute("INSERT OR REPLACE INTO cache (key, q, ts, ttl, vec, body) VALUES (?,?,?,?,?,?)", (key, q, now, ttl, json.dumps(vec) if vec else None, body))
    c.execute("DELETE FROM cache WHERE key NOT IN (SELECT key FROM cache ORDER BY ts DESC LIMIT ?)", (MAX_ROWS,))
    c.commit()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype, tag):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Jarvis-Cache", tag)
        self.end_headers()
        self.wfile.write(body)

    def proxy(self):
        try:
            with urllib.request.urlopen(urllib.request.Request(UPSTREAM + self.path, headers={"Accept": self.headers.get("Accept", "*/*")}), timeout=30) as r:
                return r.status, r.read(), r.headers.get("Content-Type", "application/json")
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers.get("Content-Type", "text/plain")
        except Exception as e:
            return 502, str(e).encode(), "text/plain"

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(u.query)
        cacheable = u.path == "/search" and params.get("q") and params.get("format", [""])[0] == "json"
        if not cacheable:
            code, body, ctype = self.proxy()
            return self.send(code, body, ctype, "bypass")
        q, key = make_key(params)
        vec = None
        try:
            with lock:
                c = db()
                body, info = lookup(c, q, key, time.time())
                c.close()
            if body:
                return self.send(200, body, "application/json", info)
            vec = info
        except Exception as e:
            print(f"cache lookup error: {e}", file=sys.stderr, flush=True)
        code, body, ctype = self.proxy()
        if code == 200:
            try:
                if json.loads(body).get("results"):
                    with lock:
                        c = db()
                        store(c, q, key, vec, body, time.time())
                        c.close()
            except Exception as e:
                print(f"cache store error: {e}", file=sys.stderr, flush=True)
        self.send(code, body, ctype, "miss")


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
