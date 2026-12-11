// vault-submission-inject
//
// After the user saves credentials via the private vault form, the form server
// appends a pending event to system/vault/submissions.jsonl (no secrets).
// This plugin reads pending events at the start of Jarvis's next turn and
// prepends an imperative context so he congratulates the user and guides the
// next step (save the recipe, then schedule it). Each event is injected once,
// then marked delivered in the ledger.
//
// Never contacts the user; never blocks; ~0 token.
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));

const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const ROOT_AGENT = "whatsapp";
const LEDGER = `${WORKSPACE}/system/vault/submissions.jsonl`;

function readPending() {
  if (!existsSync(LEDGER)) return [];
  try {
    const raw = readFileSync(LEDGER, "utf8");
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

function markDelivered(events) {
  if (!existsSync(LEDGER)) return;
  try {
    const raw = readFileSync(LEDGER, "utf8");
    const delivered = new Set(events.map((e) => e.timestamp + "|" + e.handle + "|" + e.site));
    const out = [];
    for (const line of raw.split("\n")) {
      const t = line.trim();
      if (!t) continue;
      try {
        const r = JSON.parse(t);
        if (r && r.status === "pending" && delivered.has(r.timestamp + "|" + r.handle + "|" + r.site)) {
          r.status = "delivered";
        }
        out.push(JSON.stringify(r));
      } catch (_) {
        out.push(t);
      }
    }
    writeFileSync(LEDGER, out.join("\n") + "\n", "utf8");
  } catch (_) {}
}

export default {
  id: "vault-submission-inject",
  name: "Vault Submission Inject",
  description:
    "Injects a vault-submission event into Jarvis's context at the next turn after the user saves credentials via the private form. Injects each event once, then marks it delivered. Never contacts the user; never sees credentials.",
  register(api) {
    api.on(
      "agent_turn_prepare",
      async (_event, ctx) => {
        if (ctx.agentId && ctx.agentId !== ROOT_AGENT) return undefined;
        const pending = readPending();
        if (pending.length === 0) return undefined;
        const lines = pending.map(
          (r, i) => `${i + 1}. site: ${r.site} (handle: ${r.handle})`
        );
        const block =
          "[system-context]\n[VAULT SUBMISSION]\n" +
          "The user just saved credentials via the private secure form for:\n" +
          lines.join("\n") +
          "\n\n[IMPERATIVE] Congratulate the user warmly and confirm the credentials " +
          "were saved securely in the vault. Then guide them to the next step: " +
          "propose to save the automation recipe for this site (the exact web " +
          "journey, including the login step filled from the vault) and then " +
          "schedule it (cron) so it runs regularly. Ask which action to automate " +
          "and how often. Do not ask for the credentials again; they are already " +
          "stored. Never repeat or echo any credential value.\n" +
          "[/VAULT SUBMISSION]\n[/system-context]";
        markDelivered(pending);
        return { prependContext: block };
      },
      { matcher: [ROOT_AGENT] }
    );
  },
};
