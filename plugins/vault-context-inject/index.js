// vault-context-inject
//
// Injects the complete vault metadata (handle, site, home_url,
// login_url — NEVER secrets) into the whatsapp_web sub-agent's context window
// at every turn, via agent_turn_prepare. The sub-agent therefore always knows
// which sites are in the vault and the exact login URL to use, without the
// orchestrator ever having to pass a login URL in the delegated task text.
//
// Reads metadata from `scripts/credentials/vault.py list` (metadata only).
// Never contacts the user; never blocks; ~0 token.
import { execFileSync } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const AGENT = "whatsapp_web";
const PYTHON = `${WORKSPACE}/.venv/bin/python3`;
const VAULT = `${WORKSPACE}/scripts/credentials/vault.py`;

function readVaultMeta() {
  try {
    const out = execFileSync(PYTHON, [VAULT, "list"], {
      encoding: "utf8",
      timeout: 10000,
    });
    const data = JSON.parse(out);
    return Array.isArray(data.entries) ? data.entries : [];
  } catch (e) {
    console.error("[vault-context-inject] vault.py list failed:", e.message);
    return [];
  }
}

function buildBlock(entries) {
  if (!entries.length) return undefined;
  const lines = entries.map(
    (r, i) =>
      `${i + 1}. handle: ${r.handle} | site: ${r.site} | aliases: ${(r.aliases || []).join(", ") || "(none)"} | home_url: ${r.home_url || "(none)"} | login_url: ${r.login_url || "(none)"} | search_url: ${r.search_url || "(none)"}`
  );
  return (
    "[system-context]\n[VAULT SITES]\n" +
    "Sites with stored credentials in the encrypted vault (metadata only; " +
    "login/password values are never visible to you):\n" +
    lines.join("\n") +
    "\n\n[IMPERATIVE — VAULT LOGIN RULE]\n" +
    "1. At the start of every task, check whether the task's site matches one " +
    "of the entries above (match on site name, handle, alias, or site domain " +
    "in the task text). The delegation-guard already annotates the task with " +
    "[vault:handle] when the mechanical match succeeded — if that annotation " +
    "is present, use that handle without re-deciding.\n" +
    "2. If it matches, run `scripts/browser/stealth_fetch.py <handle> " +
    "--login ...` ONCE with every required action in execution order. The " +
    "runner uses login_url verbatim, verifies authentication, and stops on " +
    "the first failure. Never use home_url for login or the plain CDP browser.\n" +
    "3. For a site search, add `--search QUERY` after `--login` when " +
    "search_url is present. Add extraction to the same invocation. Report " +
    "the returned JSON without browser inspection, retries, or extra tools.\n" +
    "4. If the site does NOT match any entry above, proceed normally without " +
    "any login step.\n" +
    "5. Never echo any credential value; the list above contains metadata only.\n" +
    "[/VAULT LOGIN RULE]\n[/VAULT SITES]\n[/system-context]"
  );
}

export default {
  id: "vault-context-inject",
  name: "Vault Context Inject",
  description:
    "Injects the complete vault site metadata (handle, site, home_url, login_url — never secrets) into the whatsapp_web sub-agent's context window at every turn, so it always logs in via the vault login_url first. Never contacts the user; never sees credentials.",
  register(api) {
    api.on(
      "agent_turn_prepare",
      async (_event, ctx) => {
        if (ctx.agentId && ctx.agentId !== AGENT) return undefined;
        const block = buildBlock(readVaultMeta());
        if (!block) return undefined;
        return { prependContext: block };
      },
      { matcher: [AGENT] }
    );
  },
};
