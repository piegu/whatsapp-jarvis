// web-watch
//
// Back-office for the veille sub-orchestrator (whatsapp_veille), point B2.
//
// The web_watch_* tools and the [WEB WATCHES] injection are exposed ONLY to
// whatsapp_veille. Jarvis (root whatsapp) is a pure orchestrator and delegates
// every veille request to whatsapp_veille; the context-tool-masking plugin
// removes web_watch_* from the root agent prompt entirely.
//
// This plugin is the conversational/mechanical layer; it never contacts the user,
// never runs the web pump itself, and adds ~0 tokens.
import { appendFileSync, mkdirSync } from "node:fs";
import { execFileSync, spawn } from "node:child_process";
import { homedir } from "node:os";
import { env as processEnv } from "node:process";
import { resolve } from "node:path";

const __dirname0 = resolve(new URL(".", import.meta.url).pathname);
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname0, "..", "..");
const PYTHON = process.env.AGENT_PYTHON || `${WORKSPACE}/.venv/bin/python3`;
const MANAGE = `${WORKSPACE}/scripts/digest/manage_watch.py`;
const VEILLE_AGENT = "whatsapp_veille";

function inheritedEnv() {
  const base = {
    ...processEnv,
    JARVIS_WORKSPACE: WORKSPACE,
    AGENT_PYTHON: PYTHON,
    PYTHONUNBUFFERED: "1",
  };
  if (!base.PATH) base.PATH = process.env.PATH || "/usr/local/bin:/usr/bin:/bin";
  if (!base.HOME) base.HOME = homedir();
  if (!base.XDG_RUNTIME_DIR) base.XDG_RUNTIME_DIR = `/run/user/${typeof process.getuid === "function" ? process.getuid() : 1000}`;
  return base;
}

function runScript(args) {
  const ext = { timeout: 90000, maxBuffer: 1024 * 1024, encoding: "utf8", env: inheritedEnv() };
  try {
    const stdout = execFileSync(PYTHON, [MANAGE, ...args], ext).trim();
    return stdout;
  } catch (e) {
    const stderr = e && e.stderr ? String(e.stderr).trim() : "";
    const stdout = e && e.stdout ? String(e.stdout).trim() : "";
    const detail = stderr || stdout || (e && e.message ? e.message : String(e));
    const full = [detail, stdout && stderr ? "stdout:" : "", stdout && stderr ? stdout : ""].filter(Boolean).join("\n");
    throw new Error(full.slice(0, 4000));
  }
}

function runScriptAsync(args) {
  const child = spawn(PYTHON, [MANAGE, ...args], {
    detached: true,
    stdio: "ignore",
    env: inheritedEnv(),
  });
  child.unref();
  return { ok: true, note: "Queued in background: " + args[0] };
}

function reinjectBlock() {
  try {
    return runScript(["reinject"]) || null;
  } catch (_) {
    return null;
  }
}

export default {
  id: "web-watch",
  name: "Web Watch",
  description:
    "Jarvis proactive web watch workflow: propose/refine/finalize/cancel watches and manage schedule/channels. Injects proposed and active watches into the root-agent context every turn so Jarvis asks about pending decisions and lets the user edit/cancel anytime.",
  register(api) {
    const LOG_DIR = resolve(WORKSPACE, "logs");
    const LOG_FILE = resolve(LOG_DIR, "web-watch-ctx.log");
    try {
      mkdirSync(LOG_DIR, { recursive: true });
    } catch (_) {}
    const logCtx = (tag, toolContext) => {
      if (processEnv.JARVIS_DEBUG_WEBWATCH === "0") return;
      try {
        appendFileSync(
          LOG_FILE,
          `${new Date().toISOString()} ${tag} agentId=${JSON.stringify(toolContext?.agentId)} sessionKey=${JSON.stringify(toolContext?.sessionKey)} sessionId=${JSON.stringify(toolContext?.sessionId)} keys=${JSON.stringify(Object.keys(toolContext || {}))}\n`
        );
      } catch (e) {}
    };
    api.registerTool(
      (toolContext) => {
        logCtx("factory", toolContext);
        if (toolContext.agentId !== VEILLE_AGENT) return null;
        return ({
        name: "web_watch_propose",
        label: "Web Watch Propose",
        description:
          "Record a proposed web watch that still needs the user's final decision. Returns an internal id the tools can use. After a definitive yes, call web_watch_finalize and then web_watch_apply_cron.",
        parameters: {
          type: "object",
          properties: {
            label: { type: "string", description: "Short user-facing label, e.g. 'Flight price watch'." },
            query: { type: "string", description: "Search query for the web watch." },
            freq: { type: "string", enum: ["daily", "weekly", "monthly"], default: "daily" },
            time: { type: "string", description: "HH:MM local time, e.g. 06:30." },
            channel: { type: "string", enum: ["whatsapp", "email", "both"], description: "Delivery channel; ask the user before finalizing." }
          },
          required: ["label", "query"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          const args = ["propose", "--label", String(raw.label || ""), "--query", String(raw.query || "")];
          if (raw.freq) args.push("--freq", String(raw.freq));
          if (raw.time) args.push("--time", String(raw.time));
          if (raw.channel) args.push("--channel", String(raw.channel));
          try {
            const out = runScript(args);
            return { content: [{ type: "text", text: out || JSON.stringify({ ok: true }) }], details: { ok: true } };
          } catch (e) {
            return { content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }], details: { error: e.message } };
          }
        }
      }); },
      { name: 'web_watch_propose' }
    );

    api.registerTool(
      (toolContext) => {
        logCtx("factory", toolContext);
        if (toolContext.agentId !== VEILLE_AGENT) return null;
        return ({
        name: "web_watch_list",
        label: "Web Watch List",
        description: "List web watches, optionally filtered by status (proposed, active, cancelled, all).",
        parameters: {
          type: "object",
          properties: {
            status: { type: "string", enum: ["proposed", "active", "cancelled", "all"], default: "all" }
          },
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const status = (params && params.status) || "all";
          try {
            const out = runScript(["list", "--status", String(status)]);
            return { content: [{ type: "text", text: out || JSON.stringify({ ok: true, watches: [] }) }], details: { ok: true } };
          } catch (e) {
            return { content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }], details: { error: e.message } };
          }
        }
      }); },
      { name: 'web_watch_list' }
    );

    api.registerTool(
      (toolContext) => {
        logCtx("factory", toolContext);
        if (toolContext.agentId !== VEILLE_AGENT) return null;
        return ({
        name: "web_watch_edit",
        label: "Web Watch Edit",
        description: "Edit the label/query/language/category of an existing watch. Use for user refinements before finalization.",
        parameters: {
          type: "object",
          properties: {
            id: { type: "string" },
            label: { type: "string" },
            query: { type: "string" },
            language: { type: "string" },
            category: { type: "string" }
          },
          required: ["id"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          const args = ["edit", String(raw.id || "")];
          if (raw.label) args.push("--label", String(raw.label));
          if (raw.query) args.push("--query", String(raw.query));
          if (raw.language) args.push("--language", String(raw.language));
          if (raw.category) args.push("--category", String(raw.category));
          try {
            const out = runScript(args);
            return { content: [{ type: "text", text: out || JSON.stringify({ ok: true }) }], details: { ok: true } };
          } catch (e) {
            return { content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }], details: { error: e.message } };
          }
        }
      }); },
      { name: 'web_watch_edit' }
    );

    api.registerTool(
      (toolContext) => {
        logCtx("factory", toolContext);
        if (toolContext.agentId !== VEILLE_AGENT) return null;
        return ({
        name: "web_watch_set_schedule",
        label: "Web Watch Set Schedule",
        description: "Set frequency (daily|weekly|monthly) and time (HH:MM) of a watch.",
        parameters: {
          type: "object",
          properties: {
            id: { type: "string" },
            freq: { type: "string", enum: ["daily", "weekly", "monthly"] },
            time: { type: "string", description: "HH:MM local time, e.g. 06:30." }
          },
          required: ["id", "freq", "time"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          try {
            const out = runScript(["set-schedule", String(raw.id || ""), "--freq", String(raw.freq || "daily"), "--time", String(raw.time || "06:30")]);
            return { content: [{ type: "text", text: out || JSON.stringify({ ok: true }) }], details: { ok: true } };
          } catch (e) {
            return { content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }], details: { error: e.message } };
          }
        }
      }); },
      { name: 'web_watch_set_schedule' }
    );

    api.registerTool(
      (toolContext) => {
        logCtx("factory", toolContext);
        if (toolContext.agentId !== VEILLE_AGENT) return null;
        return ({
        name: "web_watch_set_channel",
        label: "Web Watch Set Channel",
        description: "Set delivery channel(s): whatsapp, email, or both for a watch. If the watch is active, this also re-applies the schedule so delivery takes effect immediately. Always ask the user first.",
        parameters: {
          type: "object",
          properties: {
            id: { type: "string" },
            channel: { type: "string", enum: ["whatsapp", "email", "both"] }
          },
          required: ["id", "channel"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          // Apply the registry update and trigger cron reapply in background.
          // Never block this gateway turn on a nested OpenClaw CLI call: that
          // can deadlock (the CLI waits on the gateway which waits on this tool).
          try {
            const out = runScript(["set-channel", String(raw.id || ""), String(raw.channel || "whatsapp"), "--no-apply-cron"]);
            runScriptAsync(["apply-cron", "--id", String(raw.id || "")]);
            return { content: [{ type: "text", text: out || JSON.stringify({ ok: true }) }], details: { ok: true, queued: true } };
          } catch (e) {
            return { content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }], details: { error: e.message } };
          }
        }
      }); },
      { name: 'web_watch_set_channel' }
    );

    api.registerTool(
      (toolContext) => {
        logCtx("factory", toolContext);
        if (toolContext.agentId !== VEILLE_AGENT) return null;
        return ({
        name: "web_watch_finalize",
        label: "Web Watch Finalize",
        description:
          "Activate a proposed watch after the user gives a definitive yes. Use after the user confirms the final formulation, schedule and channel(s). Then call web_watch_apply_cron to create/update the real OpenClaw cron.",
        parameters: {
          type: "object",
          properties: {
            id: { type: "string" }
          },
          required: ["id"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          try {
            const out = runScript(["finalize", String(raw.id || "")]);
            return { content: [{ type: "text", text: out || JSON.stringify({ ok: true }) }], details: { ok: true } };
          } catch (e) {
            return { content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }], details: { error: e.message } };
          }
        }
      }); },
      { name: 'web_watch_finalize' }
    );

    api.registerTool(
      (toolContext) => {
        logCtx("factory", toolContext);
        if (toolContext.agentId !== VEILLE_AGENT) return null;
        return ({
        name: "web_watch_apply_cron",
        label: "Web Watch Apply Cron",
        description:
          "Create or update the real OpenClaw automation for a web watch (or all active watches) from the local registry. Use after a definitive yes and after channels/schedule are confirmed. Returns a short confirmation; never expose internal watch ids to the user.",
        parameters: {
          type: "object",
          properties: {
            id: { type: "string", description: "Optional internal watch id; default all active." }
          },
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          try {
            // Background-apply so a nested CLI call never deadlocks this turn.
            const args = ["apply-cron"].concat(raw.id ? ["--id", String(raw.id)] : []);
            const out = runScriptAsync(args);
            return { content: [{ type: "text", text: JSON.stringify(out) }], details: { ok: true, queued: true } };
          } catch (e) {
            return { content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }], details: { error: e.message } };
          }
        }
      }); },
      { name: 'web_watch_apply_cron' }
    );

    api.registerTool(
      (toolContext) => {
        logCtx("factory", toolContext);
        if (toolContext.agentId !== VEILLE_AGENT) return null;
        return ({
        name: "web_watch_cancel",
        label: "Web Watch Cancel",
        description: "Cancel a watch (soft delete, stays in history).",
        parameters: {
          type: "object",
          properties: {
            id: { type: "string" }
          },
          required: ["id"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          try {
            const out = runScript(["cancel", String(raw.id || "")]);
            return { content: [{ type: "text", text: out || JSON.stringify({ ok: true }) }], details: { ok: true } };
          } catch (e) {
            return { content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }], details: { error: e.message } };
          }
        }
      }); },
      { name: 'web_watch_cancel' }
    );

    api.registerTool(
      (toolContext) => {
        logCtx("factory", toolContext);
        if (toolContext.agentId !== VEILLE_AGENT) return null;
        return ({
        name: "web_watch_sync_cron",
        label: "Web Watch Sync Cron",
        description:
          "Print the OpenClaw automation command(s) for a watch (or all active watches). For actually creating or updating the cron, use web_watch_apply_cron.",
        parameters: {
          type: "object",
          properties: {
            id: { type: "string", description: "Optional watch id; default all active." }
          },
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          try {
            const out = runScript(["sync-cron"].concat(raw.id ? ["--id", String(raw.id)] : []));
            return { content: [{ type: "text", text: out || JSON.stringify({ ok: true }) }], details: { ok: true } };
          } catch (e) {
            return { content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }], details: { error: e.message } };
          }
        }
      }); },
      { name: 'web_watch_sync_cron' }
    );

    api.on(
      "agent_turn_prepare",
      async (event, ctx) => {
        logCtx("turn_prepare", ctx);
        if (ctx.agentId && ctx.agentId !== VEILLE_AGENT) return undefined;
        const block = reinjectBlock();
        if (!block) return undefined;
        return { prependContext: "[system-context]\n" + block + "\n[/system-context]" };
      },
      { matcher: [VEILLE_AGENT] }
    );
  },
};
