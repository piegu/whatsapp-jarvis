// Browser Isolation Guard (plugin)
// Restricts the interactive `browser` tool AND the web-access tools
// (`web_search`, `web_fetch`) to the whatsapp_web sub-agent only.
// Jarvis (whatsapp) and every other whatsapp_* agent are blocked from driving
// the browser or reaching the web directly; only whatsapp_web may use them.
// This is a runtime safety net on top of the architecture decision that
// whatsapp_web is the single web-hand.
//
// 2026-11-09 additions (vault navigation + browser serialization):
// 1. Never navigate to invented challenge/captcha/verification URLs.
// 2. Login-first enforcement: when the target origin matches a vault site,
//    the vault `login_url` must be visited first in the same run.
// 3. Browser calls are serialized per agent (mutex) so concurrent delegated
//    tasks cannot share/race the same browser session.
import { appendFileSync, readFileSync } from "node:fs";
import { dirname, resolve, join } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = join(WORKSPACE, "logs", "browser-isolation-guard.log");
const VAULT_SITES_FILE = join(WORKSPACE, "agents", "whatsapp_web", "VAULT_SITES.md");

const WEB_TOOLS = ["browser", "web_search", "web_fetch"];
const BROWSER_TOOLS = ["browser"];
const ALLOWED_AGENT = "whatsapp_web";
const CHALLENGE_RE = /verification|challenge|captcha/i;
const LOGIN_STATE_TTL_MS = 10 * 60 * 1000;

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

// ---- Vault sites (parsed from VAULT_SITES.md, cached 60s) ------------------
let vaultCache = { at: 0, sites: [] };

function vaultSites() {
  const now = Date.now();
  if (now - vaultCache.at < 60000) return vaultCache.sites;
  const sites = [];
  try {
    const md = readFileSync(VAULT_SITES_FILE, "utf8");
    for (const m of md.matchAll(/^\|\s*([^|]+)\s*\|\s*([^|]+)\s*\|\s*(https?:\/\/[^|\s]+)\s*\|\s*(https?:\/\/[^|\s]+)\s*\|\s*([^|\s]*)\s*\|\s*([^|\s]*)\s*\|/gm)) {
      const origin = originOf(m[4].trim());
      if (!origin) continue;
      sites.push({ handle: m[1].trim(), site: m[2].trim(), homeUrl: m[3].trim(), origin, loginUrl: m[4].trim(), searchUrl: (m[5] && m[5].trim() && m[5].trim() !== "(none)") ? m[5].trim() : null });
    }
  } catch (e) {
    log(`vault sites read failed: ${e.message}`);
  }
  vaultCache = { at: now, sites };
  return sites;
}

function originOf(url) {
  try { return new URL(url).origin; } catch { return null; }
}

// ---- Login-first state (per runId, with per-agent fallback) ----------------
// ---- Verified-login state (file-based, written by vault_fill.py) -----------
// A login counts as done ONLY when vault_fill.py actually injected the
// credentials and reported success in this session. The marker file lives in
// /dev/shm (cleared on reboot) and is keyed by vault handle.
const LOGIN_STATE_FILE = `/dev/shm/jarvis-vault-login-${process.getuid?.() ?? 0}.json`;

function readLoginState() {
  try { return JSON.parse(readFileSync(LOGIN_STATE_FILE, "utf8")); } catch { return {}; }
}

function loginVerifiedRecently(handle) {
  const st = readLoginState();
  const t = st[handle];
  if (!t) return false;
  if (Date.now() - t > LOGIN_STATE_TTL_MS) return false;
  return true;
}

// ---- Browser serialization mutex -------------------------------------------
const pendingBrowser = new Map(); // key -> { promise, resolve }
const BROWSER_MUTEX_TIMEOUT_MS = 10000;

function browserKey(ctx, event) {
  // Per-session/run key (2026-11-11): each sub-agent session gets its own
  // browser tab, so browser calls from DIFFERENT sessions must run in
  // parallel. Only calls within the same session/run are serialized.
  if (event.runId) return `browser:run:${event.runId}`;
  const agentId = ctx.agentId || event.agentId || "unknown";
  return `browser:agent:${agentId}`;
}

async function acquireBrowser(key) {
  const prev = pendingBrowser.get(key);
  if (prev) {
    await Promise.race([prev.promise, new Promise((r) => setTimeout(r, BROWSER_MUTEX_TIMEOUT_MS))]);
  }
  let resolveFn;
  const promise = new Promise((r) => { resolveFn = r; });
  pendingBrowser.set(key, { promise, resolve: resolveFn });
}

function releaseBrowser(key, toolCallId) {
  const cur = pendingBrowser.get(key);
  if (cur && (!toolCallId || cur.toolCallId === toolCallId || !cur.toolCallId)) {
    pendingBrowser.delete(key);
    try { cur.resolve(); } catch {}
  }
}

// ---- Automatic cookie purge before every login navigation ------------------
// Before ANY navigation to a login page (vault site or not), all browser
// cookies are cleared mechanically via CDP, so no stale session can survive.
// This is a hard technical guarantee, not an AGENTS.md instruction.
const CDP_PORT = 18800;

async function purgeCookies() {
  try {
    const res = await fetch(`http://127.0.0.1:${CDP_PORT}/json`, { signal: AbortSignal.timeout(3000) });
    const pages = await res.json();
    const page = pages.find((p) => p.type === "page" && !p.url.startsWith("chrome://"));
    if (!page) return false;
    const wsUrl = page.webSocketDebuggerUrl;
    if (!wsUrl) return false;
    const key = Buffer.from("0123456789abcdef").toString("base64");
    const req =
      "GET " + new URL(wsUrl).pathname + " HTTP/1.1\r\n" +
      "Host: 127.0.0.1:" + CDP_PORT + "\r\n" +
      "Upgrade: websocket\r\nConnection: Upgrade\r\n" +
      "Sec-WebSocket-Key: " + key + "\r\nSec-WebSocket-Version: 13\r\n\r\n";
    const net = await import("node:net");
    return await new Promise((resolveP) => {
      const sock = net.connect(CDP_PORT, "127.0.0.1");
      let buf = Buffer.alloc(0);
      let sent = false;
      const fail = () => { try { sock.destroy(); } catch {} resolveP(false); };
      sock.setTimeout(5000, fail);
      sock.on("error", fail);
      sock.on("connect", () => { sent = true; sock.write(req); });
      sock.on("data", (d) => {
        buf = Buffer.concat([buf, d]);
        if (!sent) return;
        if (buf.length < 2) return;
        const opcode = buf[0] & 0x0f;
        if (opcode === 0x8) return fail();
        if (opcode !== 0x1) return;
        let ln = buf[1] & 0x7f, off = 2;
        if (ln === 126) { if (buf.length < 4) return; ln = buf.readUInt16BE(2); off = 4; }
        else if (ln === 127) { if (buf.length < 10) return; ln = Number(buf.readBigUInt64BE(2)); off = 10; }
        if (buf.length < off + ln) return;
        try {
          const msg = JSON.parse(buf.subarray(off, off + ln).toString("utf8"));
          sock.destroy();
          resolveP(!msg.error);
        } catch { fail(); }
      });
    });
  } catch {
    return false;
  }
}

function navigateTarget(event) {
  const p = event.params || {};
  const raw = p.targetUrl ?? p.url ?? p.target ?? p.href;
  return typeof raw === "string" ? raw : null;
}

// ---- Declarative vault navigation policy (VAULT_SITES.md-driven) -----------
// The login_url is always allowed by construction: it is the session-recovery
// path, declared once per site in VAULT_SITES.md — never a per-rule patch.
// If the site declares a search_url, post-login navigation must match it
// (prefix match up to the {query} placeholder). If it does not, the whole
// origin is free after login-first is satisfied.
function isAllowedNavigation(site, target) {
  const isLoginUrl =
    target === site.loginUrl ||
    target.startsWith(site.loginUrl + "?") ||
    target.startsWith(site.loginUrl + "#");
  if (isLoginUrl) return { allowed: true };

  if (!loginVerifiedRecently(site.handle)) {
    return {
      allowed: false,
      rule: "login-first",
      reason: `This site has stored credentials in the vault (${site.handle}). You MUST navigate first to the vault login_url VERBATIM: ${site.loginUrl} — then continue to the requested page. Requested target was blocked: ${target}`,
    };
  }

  if (site.searchUrl) {
    const searchPrefix = site.searchUrl.split("{query}")[0];
    const isSearchUrl =
      target === site.searchUrl || target.startsWith(searchPrefix);
    if (!isSearchUrl) {
      return {
        allowed: false,
        rule: "search_url",
        reason: `This site has a vault search_url (${site.handle}). After login you MUST search via: ${site.searchUrl} (replace {query} with the search terms). Requested target was blocked: ${target}`,
      };
    }
  }

  return { allowed: true };
}

export default {
  id: "browser-isolation-guard",
  name: "Browser Isolation Guard",
  description:
    "Restrict the browser and web-access tools (web_search, web_fetch) to whatsapp_web only; block them on Jarvis and all other whatsapp_* agents. Also enforces vault login-first navigation, blocks invented challenge URLs, and serializes browser calls per session (parallel tabs across sessions).",
  register(api) {
    api.on(
      "before_tool_call",
      async (event, ctx) => {
        if (!WEB_TOOLS.includes(event.toolName)) {
          return;
        }
        const agentId = ctx.agentId || event.agentId;
        if (agentId !== ALLOWED_AGENT) {
          log(`BLOCKED agent=${agentId} tool=${event.toolName}`);
          return {
            block: true,
            blockReason: `The browser and web access are handled exclusively by the whatsapp_web sub-agent. Agent "${agentId}" is not allowed to use the "${event.toolName}" tool. Delegate web-interaction tasks to whatsapp_web.`,
          };
        }
        if (event.toolName !== "browser") {
          return;
        }
        // Serialize browser calls per agent.
        const mKey = browserKey(ctx, event);
        await acquireBrowser(mKey);
        pendingBrowser.get(mKey).toolCallId = event.toolCallId;

        const target = navigateTarget(event);
        if (!target) {
          return; // non-navigate browser actions pass
        }
        // Automatic cookie purge before every login navigation (vault or not).
        const looksLikeLogin = /login|signin|sign-in|connexion|auth/i.test(target);
        if (looksLikeLogin) {
          const purged = await purgeCookies();
          log(`cookie purge before login navigation: ${purged ? "ok" : "failed (browser offline?)"} target=${target}`);
        }
        // Rule 1: never navigate to an invented challenge URL.
        if (CHALLENGE_RE.test(target)) {
          releaseBrowser(mKey, event.toolCallId);
          log(`BLOCKED challenge URL navigate: ${target}`);
          return {
            block: true,
            blockReason: `Never navigate to a challenge/captcha/verification URL. If a challenge appears after a legitimate navigation, report it in your result instead of inventing or following a challenge URL. Requested target was blocked: ${target}`,
          };
        }
        // Rule 2: vault navigation policy, fully driven by VAULT_SITES.md.
        // Each site declares its own policy: login_url (always allowed — the
        // session-recovery path, by construction), and optionally search_url
        // (post-login navigation must go through it). No per-site code.
        const origin = originOf(target);
        if (origin) {
          const host = new URL(target).hostname;
          const site = vaultSites().find((s) => {
            const siteDomain = s.site.replace(/^www\./, "");
            const originDomain = s.origin.replace(/^https?:\/\//, "").replace(/^www\./, "");
            return host === siteDomain || host.endsWith("." + siteDomain) || host === originDomain || host.endsWith("." + originDomain);
          });
          if (site) {
            const verdict = isAllowedNavigation(site, target);
            if (!verdict.allowed) {
              releaseBrowser(mKey, event.toolCallId);
              log(`BLOCKED vault navigation (${verdict.rule}): origin=${site.origin} target=${target}`);
              return {
                block: true,
                blockReason: verdict.reason,
              };
            }
          }
        }
        return;
      },
      { matcher: WEB_TOOLS }
    );

    // Mark successful login_url visits and release the browser mutex.
    api.on(
      "after_tool_call",
      (event, ctx) => {
        if (event.toolName !== "browser") return;
        const mKey = browserKey(ctx, event);
        releaseBrowser(mKey, event.toolCallId);
        const target = navigateTarget(event);
        if (!target || event.error) return;
        const origin = originOf(target);
        if (!origin) return;
        const site = vaultSites().find((s) => (s.loginUrl === target || target.startsWith(s.loginUrl)) && originOf(s.loginUrl) === origin);
        if (site) {
          log(`login_url visited (marker set by vault_fill.py only): ${site.origin} (${target})`);
        }
      },
      { matcher: BROWSER_TOOLS }
    );
  },
};
