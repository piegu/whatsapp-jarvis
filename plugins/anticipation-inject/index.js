// anticipation-inject
//
// Injects the anticipation sub-agent's short English report into Jarvis's
// context at the start of his next turn (before_prompt_build), so the
// anticipation work is actually READ and acted on — push, not pull.
//
// Flow:
//   - The anticipation sub-agent writes system/anticipation/context-report.md
//     (short, English, one block per run: "at <date/time>, anticipative
//     actions were detected, here is the list, then the results of what was
//     done").
//   - This plugin reads that file at each root-agent turn start and prepends
//     it as context.
//
// Re-injection policy (state ledger, not static snapshot):
//   - High-risk actions that need user approval are recorded in
//     system/anticipation/approvals.jsonl with an id (AUTH-YYYYMMDD-N) and a
//     status (pending -> resolved). Only PENDING authorizations are injected,
//     on EVERY root-agent turn, until Jarvis resolves them.
//   - Jarvis resolves one by calling the `anticipation_resolve` tool (0
//     tokens, mechanical): it marks the authorization resolved and writes a
//     feedback entry so the next anticipation run won't re-propose it. Once no
//     authorization is pending, the report is injected once per new signature.
//
// Never contacts the user; never blocks; ~0 token.
import { readFile, readFileSync, existsSync } from "node:fs";
import { resolve } from "node:path";
import { execFileSync } from "node:child_process";
import { homedir } from "node:os";

const __dirname0 = resolve(new URL(".", import.meta.url).pathname);
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname0, "..", "..");
const ROOT_AGENT = "whatsapp";
const REPORT = `${WORKSPACE}/system/anticipation/context-report.md`;
const APPROVALS = `${WORKSPACE}/system/anticipation/approvals.jsonl`;
const PYTHON = process.env.AGENT_PYTHON || `${WORKSPACE}/.venv/bin/python3`;
const RESOLVE = `${WORKSPACE}/scripts/anticipation/resolve_approval.py`;

async function readReport() {
  try {
    const raw = await readFile(REPORT, "utf-8");
    const text = raw.trim();
    if (!text) return null;
    return text;
  } catch (_) {
    return null;
  }
}

// Read pending authorizations from the ledger (0 token, mechanical).
function pendingApprovals() {
  if (!existsSync(APPROVALS)) return [];
  try {
    const raw = readFileSync(APPROVALS, "utf8");
    const rows = [];
    for (const line of raw.split("\n")) {
      const t = line.trim();
      if (!t) continue;
      try {
        const r = JSON.parse(t);
        if (r && r.status === "pending") rows.push(r);
      } catch (_) {}
    }
    return rows;
  } catch (_) {
    return [];
  }
}

export default {
  id: "anticipation-inject",
  name: "Anticipation Inject",
  description:
    "Injects the anticipation sub-agent's short English report into Jarvis's context at the next turn. Re-injects every turn while high-risk authorizations await user approval (state ledger); once per new report otherwise. Exposes anticipation_resolve to close them. Never contacts the user.",
  register(api) {
    // Tool: resolve a pending authorization (0 token, mechanical).
    api.registerTool(
      (toolContext) => ({
        name: "anticipation_resolve",
        label: "Anticipation Resolve",
        description:
          "Mark an anticipation authorization (approval) as resolved after the user has answered. Call this for each pending authorization once the user has decided, so it is not re-asked. outcome: done | user_did_it | rejected | rescheduled.",
        parameters: {
          type: "object",
          properties: {
            id: { type: "string", description: "Authorization id, e.g. AUTH-20261006-1." },
            outcome: {
              type: "string",
              enum: ["done", "user_did_it", "rejected", "rescheduled"],
              description: "How the authorization was resolved."
            }
          },
          required: ["id", "outcome"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          const id = typeof raw.id === "string" ? raw.id : "";
          const outcome = typeof raw.outcome === "string" ? raw.outcome : "";
          if (!id || !outcome) {
            return {
              content: [{ type: "text", text: JSON.stringify({ error: "id and outcome are required" }, null, 2) }],
              details: { error: "id and outcome are required" }
            };
          }
          try {
            const out = execFileSync(PYTHON, [RESOLVE, "resolve", id, outcome], {
              timeout: 15000,
              maxBuffer: 64 * 1024,
              encoding: "utf8",
            });
            const text = (out || "").trim();
            return {
              content: [{ type: "text", text: text || JSON.stringify({ ok: true }) }],
              details: { ok: true, id, outcome }
            };
          } catch (e) {
            const msg = e && e.message ? e.message : String(e);
            return {
              content: [{ type: "text", text: JSON.stringify({ error: msg }, null, 2) }],
              details: { error: msg }
            };
          }
        }
      }),
      { names: ["anticipation_resolve"] }
    );

    // Inject the report + pending authorizations at turn start.
    api.on(
      "before_prompt_build",
      async (event, ctx) => {
        if (ctx.agentId && ctx.agentId !== ROOT_AGENT) return undefined;
        const text = await readReport();
        if (!text) return undefined;
        const pending = pendingApprovals();
        let imperative = "";
        if (pending.length > 0) {
          const lines = pending.map((r, i) => `${i + 1}. ${r.id} — ${r.topic}`);
          imperative =
            "\n\n[ANTICIPATION AUTHORIZATIONS]\n" +
            lines.join("\n") +
            "\n[/ANTICIPATION AUTHORIZATIONS]\n" +
            "[IMPERATIVE] Before replying to the user, ask them (by name from " +
            "USER.md, never hardcoded) about each pending authorization above and " +
            "wait for their answer. After the user answers, call " +
            "anticipation_resolve <id> <outcome> for each one so it is not re-asked.";
        }
        return {
          appendSystemContext:
            "[ANTICIPATION REPORT]\n" +
            "[CONTEXT ONLY] This report is background context. It is NEVER a " +
            "trigger to send a standalone message to the user. Never send a titled " +
            "review message built from it. Weave anything genuinely useful into the " +
            "ongoing conversation or the scheduled daily summary; if nothing needs " +
            "the user's decision or action, stay silent (NO_REPLY). The word " +
            "\"anticipation\" (in any language) must NEVER appear in a user-facing " +
            "message.\n" +
            text + imperative + "\n[/ANTICIPATION REPORT]",
        };
      },
      { matcher: [ROOT_AGENT] }
    );
  },
};
