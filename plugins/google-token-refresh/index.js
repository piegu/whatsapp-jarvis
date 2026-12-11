// ---------------------------------------------------------------------------
// google-token-refresh
//
// Problem (2026-10-03): the google-workspace MCP server (mcp-google) only
// refreshes the OAuth access token when it is *expired* (or within 5 min of
// expiry). If the token is *revoked but not expired* (e.g. Google invalidates
// it server-side), the server keeps using the dead token and every Gmail /
// Calendar / Contacts call fails with `401 Invalid Credentials`. The token is
// shared across all Google tools, so one bad token breaks everything.
//
// Fix: this plugin hooks `after_tool_call` for every google-workspace tool.
// When the call fails with a 401 / Invalid Credentials / invalid_grant, it
// transparently refreshes the token via the refresh_token and writes the fresh
// token back to tokens.json. The vendored mcp-google server (patched) reloads
// the token from disk on every call, so the next Google call picks up the
// fresh token immediately. Idempotent: a refresh is only attempted once per
// short window to avoid loops.
//
// Retry fix (2026-10-07): `after_tool_call` runs fire-and-forget, so the
// refresh happened in the background while the sub-agent was already retrying.
// A `before_tool_call` hook waits for any in-flight refresh to complete before
// letting the next Google tool call through, so the retry reads the fresh
// token. (The earlier kill-process approach was abandoned: OpenClaw's MCP
// runtime reconnects lazily on the next request, so the retry hit the server
// before the reconnect finished and failed with "not connected".)
// ---------------------------------------------------------------------------

import { readFile, writeFile, rename } from "node:fs/promises";
import { homedir } from "node:os";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");

// Token + client secret locations (derived, no hardcoded absolute paths).
const TOKEN_PATH = `${homedir()}/.config/google-calendar-mcp/tokens.json`;
const CLIENT_SECRET_PATH = `${WORKSPACE}/credentials/client_secret.json`;
const TOKEN_URI = "https://oauth2.googleapis.com/token";

// Match every google-workspace MCP tool (Gmail, Calendar, Contacts).
const GOOGLE_TOOLS_PREFIX = "google-workspace__";

// Cooldown: only refresh once per window to avoid refresh loops.
const REFRESH_COOLDOWN_MS = 60_000;
let lastRefreshAt = 0;

// In-flight refresh, so `before_tool_call` can wait for it.
let refreshPromise = null;

function log(...args) {
  console.error("[google-token-refresh]", ...args);
}

function isAuthError(error) {
  if (!error || typeof error !== "string") return false;
  return (
    error.includes("401") ||
    error.includes("Invalid Credentials") ||
    error.includes("invalid_grant") ||
    error.includes("Invalid grant") ||
    error.includes("Authentication required")
  );
}

async function loadClientSecret() {
  const raw = await readFile(CLIENT_SECRET_PATH, "utf-8");
  const parsed = JSON.parse(raw);
  const inst = parsed.installed || parsed.web || {};
  if (!inst.client_id || !inst.client_secret) {
    throw new Error("client_secret.json missing client_id/client_secret");
  }
  return {
    client_id: inst.client_id,
    client_secret: inst.client_secret,
    token_uri: inst.token_uri || TOKEN_URI,
  };
}

async function loadTokens() {
  const raw = await readFile(TOKEN_PATH, "utf-8");
  return JSON.parse(raw);
}

async function refreshAccessToken(client, tokens) {
  if (!tokens.refresh_token) {
    throw new Error("no refresh_token available; manual re-auth required");
  }
  const body = new URLSearchParams({
    grant_type: "refresh_token",
    refresh_token: tokens.refresh_token,
    client_id: client.client_id,
    client_secret: client.client_secret,
  });
  const res = await fetch(client.token_uri, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: body.toString(),
  });
  const data = await res.json();
  if (!res.ok || !data.access_token) {
    const detail = data.error_description || data.error || res.status;
    throw new Error(`token refresh failed (${res.status}): ${detail}`);
  }
  return data;
}

async function persistTokens(updated) {
  // Keep a timestamped backup of the previous token file.
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  try {
    await rename(TOKEN_PATH, `${TOKEN_PATH}.bak-${stamp}`);
  } catch (err) {
    if (err.code !== "ENOENT") log("backup failed:", err.message);
  }
  await writeFile(TOKEN_PATH, JSON.stringify(updated, null, 2), { mode: 0o600 });
}

async function handleAuthError() {
  const now = Date.now();
  if (now - lastRefreshAt < REFRESH_COOLDOWN_MS) {
    log("refresh already attempted recently, skipping");
    return;
  }
  lastRefreshAt = now;

  try {
    const client = await loadClientSecret();
    const tokens = await loadTokens();
    const fresh = await refreshAccessToken(client, tokens);
    const updated = {
      ...tokens,
      access_token: fresh.access_token,
      token_type: fresh.token_type || tokens.token_type || "Bearer",
      expiry_date: fresh.expiry_date || Date.now() + (fresh.expires_in || 3600) * 1000,
      scope: fresh.scope || tokens.scope,
      refresh_token: fresh.refresh_token || tokens.refresh_token,
    };
    await persistTokens(updated);
    log("token refreshed and persisted");
  } catch (err) {
    log("refresh failed:", err.message);
  }
}

// Start a refresh if none is already in flight, and return the in-flight
// promise so callers can await it.
function triggerRefresh() {
  if (!refreshPromise) {
    refreshPromise = handleAuthError().finally(() => {
      refreshPromise = null;
    });
  }
  return refreshPromise;
}

// Wait (bounded) for any in-flight refresh to complete. Used by
// `before_tool_call` so a retry does not hit the MCP server before the fresh
// token has been persisted to disk.
async function waitForRefresh(timeoutMs = 25_000) {
  if (!refreshPromise) return;
  try {
    await Promise.race([
      refreshPromise,
      new Promise((_, reject) =>
        setTimeout(() => reject(new Error("timed out waiting for token refresh")), timeoutMs)
      ),
    ]);
  } catch (err) {
    log("waiting for refresh interrupted:", err.message);
  }
}

export default {
  id: "google-token-refresh",
  name: "Google Token Refresh",
  description:
    "Transparently refreshes a revoked-but-not-expired Google OAuth token on 401 and persists it to disk; the vendored mcp-google server reloads the token on every call, and before_tool_call waits for the refresh so the retry succeeds.",
  register(api) {
    api.on(
      "before_tool_call",
      async (event) => {
        if (!event.toolName || !event.toolName.startsWith(GOOGLE_TOOLS_PREFIX)) {
          return;
        }
        if (refreshPromise) {
          log(`waiting for in-flight token refresh before ${event.toolName}`);
          await waitForRefresh();
        }
      },
      { timeoutMs: 30_000 }
    );

    api.on(
      "after_tool_call",
      async (event) => {
        if (!event.toolName || !event.toolName.startsWith(GOOGLE_TOOLS_PREFIX)) {
          return;
        }
        if (!isAuthError(event.error)) {
          return;
        }
        log(`auth error on ${event.toolName}: ${event.error}`);
        triggerRefresh();
      }
    );
  },
};
