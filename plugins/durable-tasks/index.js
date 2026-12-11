// durable-tasks
//
// Jarvis point B1: durable tasks with user approval and receipt.
//
// Lifecycle:
//   proposed -> approved -> executing -> done (or rejected).
//
// The root agent (Jarvis) is the orchestrator. This plugin:
//   1. Injects the open durable-task block into Jarvis's context at each
//      root-agent turn (before_prompt_build), so he asks the user about every
//      proposed action and finishes approved/executing ones.
//   2. Exposes the mechanical 0-token tools durable_task_propose,
//      durable_task_status, durable_task_list so Jarvis can record the user's
//      decisions and write a real receipt after actual execution succeeds.
//   3. Never contacts the user; never blocks; ~0 token.
import { execFileSync } from "node:child_process";
import { homedir } from "node:os";
import { resolve } from "node:path";

const __dirname0 = resolve(new URL(".", import.meta.url).pathname);
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname0, "..", "..");
const PYTHON = process.env.AGENT_PYTHON || `${WORKSPACE}/.venv/bin/python3`;
const MANAGE = `${WORKSPACE}/scripts/durable_tasks/manage_task.py`;
const ROOT_AGENT = "whatsapp";

function runScript(args) {
  try {
    return execFileSync(PYTHON, [MANAGE, ...args], {
      timeout: 15000,
      maxBuffer: 64 * 1024,
      encoding: "utf8",
    }).trim();
  } catch (e) {
    const msg = e && e.stderr && String(e.stderr).trim() ? String(e.stderr).trim() : (e && e.message ? e.message : String(e));
    throw new Error(msg);
  }
}

function reinjectBlock() {
  try {
    return runScript(["reinject"]) || null;
  } catch (_) {
    return null;
  }
}

export default {
  id: "durable-tasks",
  name: "Durable Tasks",
  description:
    "Jarvis durable tasks with user approval: injects open durable-task decisions/executions into the root-agent context every turn and exposes 0-token durable_task_* tools for propose/status/list. Never contacts the user; never blocks.",
  register(api) {
    api.registerTool(
      (toolContext) => ({
        name: "durable_task_propose",
        label: "Durable Task Propose",
        description:
          "Record a proposed durable action (type: email | calendar_event | payment | purchase | reservation | document | other) that still needs the user's approval. Returns the new task id.",
        parameters: {
          type: "object",
          properties: {
            type: { type: "string", enum: ["email", "calendar_event", "payment", "purchase", "reservation", "document", "other"] },
            action: { type: "string", description: "Short user-facing action, e.g. 'send email to X confirming Y'." },
            notes: { type: "string", description: "Optional internal notes (not user-facing)." }
          },
          required: ["type", "action"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          try {
            const out = runScript(["propose", String(raw.type || "other"), String(raw.action || "")].concat(raw.notes ? ["--notes", String(raw.notes)] : []));
            return {
              content: [{ type: "text", text: out || JSON.stringify({ ok: true }) }],
              details: { ok: true }
            };
          } catch (e) {
            return {
              content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }],
              details: { error: e.message }
            };
          }
        }
      }),
      { matcher: [ROOT_AGENT] }
    );

    api.registerTool(
      (toolContext) => ({
        name: "durable_task_status",
        label: "Durable Task Status",
        description:
          "Move a durable task to approved | executing | done | rejected. Receipt is REQUIRED when marking done and must describe what was actually executed successfully. Call after the user approves (approved), after delegating (executing optional), and after REAL tool success (done with receipt).",
        parameters: {
          type: "object",
          properties: {
            id: { type: "string", description: "Task id, e.g. TASK-YYYYMMDD-N." },
            status: { type: "string", enum: ["approved", "executing", "done", "rejected"] },
            receipt: { type: "string", description: "Short French confirmation, required when marking done." }
          },
          required: ["id", "status"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          const args = ["status", String(raw.id || ""), String(raw.status || "")];
          if (raw.receipt) args.push("--receipt", String(raw.receipt));
          try {
            const out = runScript(args);
            return {
              content: [{ type: "text", text: out || JSON.stringify({ ok: true }) }],
              details: { ok: true }
            };
          } catch (e) {
            return {
              content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }],
              details: { error: e.message }
            };
          }
        }
      }),
      { matcher: [ROOT_AGENT] }
    );

    api.registerTool(
      (toolContext) => ({
        name: "durable_task_list",
        label: "Durable Task List",
        description: "List durable tasks, optionally filtered by status (comma-separated) or --pending.",
        parameters: {
          type: "object",
          properties: {
            status: { type: "string", description: "Filter by status, e.g. proposed or approved,done." },
            pending: { type: "boolean", description: "Only proposed/approved/executing." }
          },
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          const args = ["list"];
          if (raw.pending) args.push("--pending");
          if (typeof raw.status === "string" && raw.status.trim()) args.push("--status", raw.status.trim());
          try {
            const out = runScript(args);
            return {
              content: [{ type: "text", text: out || JSON.stringify({ ok: true, tasks: [] }) }],
              details: { ok: true }
            };
          } catch (e) {
            return {
              content: [{ type: "text", text: JSON.stringify({ error: e.message }, null, 2) }],
              details: { error: e.message }
            };
          }
        }
      }),
      { matcher: [ROOT_AGENT] }
    );

    // Re-inject open durable tasks at every root-agent turn. This is the
    // "guardrail": Jarvis cannot forget a proposed action or an approved task.
    api.on(
      "before_prompt_build",
      async (event, ctx) => {
        if (ctx.agentId && ctx.agentId !== ROOT_AGENT) return undefined;
        const block = reinjectBlock();
        if (!block) return undefined;
        return { appendSystemContext: block };
      },
      { matcher: [ROOT_AGENT] }
    );
  },
};
