import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const workspace = mkdtempSync(join(tmpdir(), "jarvis-web-guard-"));
mkdirSync(join(workspace, "system", "web"), { recursive: true });
writeFileSync(join(workspace, "system", "web", "web_results.jsonl"), JSON.stringify({
  id: 42,
  site: "example",
  status: "ok",
  created_at: new Date().toISOString(),
  items: [{ title: "Example result", url: "https://example.com/result" }],
}) + "\n");
process.env.JARVIS_WORKSPACE = workspace;
process.env.OPENCLAW_BIN = join(workspace, "no-openclaw");
const { default: plugin, evaluateOutboundText } = await import("../plugins/web-results-false-negative-guard/index.js");

test("blocks a failure message when a recent successful result exists", () => {
  const verdict = evaluateOutboundText(
    "J'ai dû renoncer : la connexion à example.com n'a pas abouti malgré plusieurs tentatives (le site bloque la connexion).",
  );
  assert.ok(verdict);
  assert.equal(verdict.site, "example");
  assert.equal(verdict.id, 42);
});

test("ignores ordinary messages and unrelated sites", () => {
  assert.equal(evaluateOutboundText("Here are the latest example articles."), undefined);
  assert.equal(evaluateOutboundText("La connexion à other.test n'a pas abouti."), undefined);
});

test("plugin registers both outbound hooks without invoking a real wake", () => {
  const registrations = [];
  plugin.register({ on(name, handler) { registrations.push([name, handler]); } });
  assert.deepEqual(registrations.map(([name]) => name), ["message_sending", "reply_payload_sending"]);
  const blocked = registrations[0][1](
    { content: "le site bloque la connexion à example.com" },
    { channelId: "whatsapp", runId: "r1" },
  );
  assert.equal(blocked.cancel, true);
  assert.match(blocked.cancelReason, /web_results\[42\]/);
});
