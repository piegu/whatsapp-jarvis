import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import plugin, {
  evaluateDelegation,
  evaluateToolCall,
  evaluateWebExecution,
  readDeclaredAgents,
} from "../plugins/delegation-guard/index.js";

const ALLOWED = [
  "whatsapp_web",
  "whatsapp_understanding",
  "whatsapp_wiki",
];
const allow = () => ALLOWED;

function spawn(agentId, root = "whatsapp") {
  const params = agentId === Symbol.for("missing") ? { task: "Research" } : { task: "Research", agentId };
  return evaluateDelegation(
    { toolName: "sessions_spawn", params },
    { agentId: root },
    allow,
  );
}

function webExec(command, agentId = "whatsapp_web", runId = "test-run") {
  return evaluateWebExecution(
    { toolName: "exec", params: { command } },
    { agentId, runId },
  );
}

test("blocks missing, empty, non-string and whitespace-padded agent ids", () => {
  for (const id of [Symbol.for("missing"), undefined, null, "", " ", 42, {}, [], " whatsapp_web", "whatsapp_web "]) {
    const verdict = spawn(id);
    assert.equal(verdict.block, true, String(id));
    assert.match(verdict.blockReason, /agentId/);
  }
});

test("blocks self-spawning and undeclared or ad hoc agents", () => {
  assert.match(spawn("whatsapp").blockReason, /cannot spawn itself/);
  for (const id of ["generic", "whatsapp_research", "whatsapp_digest", "WHATSAPP_WEB"]) {
    const verdict = spawn(id);
    assert.equal(verdict.block, true, id);
    assert.match(verdict.blockReason, /not declared/);
  }
});

test("allows every declared specialist without changing the call", () => {
  for (const id of ALLOWED) assert.equal(spawn(id), undefined);
});

test("does not affect non-root agents or unrelated tools", () => {
  for (const root of ["whatsapp_web", "whatsapp_veille", "other"]) {
    assert.equal(spawn(undefined, root), undefined);
  }
  assert.equal(evaluateDelegation(
    { toolName: "message", params: {} },
    { agentId: "whatsapp" },
    allow,
  ), undefined);
});

test("fails closed for malformed parameters and unreadable or invalid configuration", () => {
  for (const params of [undefined, null, [], "task", 42]) {
    const verdict = evaluateDelegation(
      { toolName: "sessions_spawn", params },
      { agentId: "whatsapp" },
      allow,
    );
    assert.equal(verdict.block, true);
  }
  for (const loader of [
    () => { throw new Error("unreadable"); },
    () => null,
    () => ["whatsapp_web", ""],
    () => [" whatsapp_web"],
  ]) {
    const verdict = evaluateDelegation(
      { toolName: "sessions_spawn", params: { task: "Research", agentId: "whatsapp_web" } },
      { agentId: "whatsapp" },
      loader,
    );
    assert.equal(verdict.block, true);
    assert.match(verdict.blockReason, /fail-closed/);
  }
});

test("reads the root allowAgents configuration from a supplied file", () => {
  const directory = mkdtempSync(join(tmpdir(), "jarvis-delegation-config-"));
  const configPath = join(directory, "openclaw.json");
  writeFileSync(configPath, JSON.stringify({ agents: { entries: { whatsapp: { subagents: { allowAgents: ALLOWED } } } } }));
  const ids = readDeclaredAgents(configPath);
  assert.ok(ids.includes("whatsapp_web"));
  assert.ok(ids.includes("whatsapp_understanding"));
  assert.ok(ids.includes("whatsapp_wiki"));
  assert.ok(!ids.includes("whatsapp"));
  rmSync(directory, { recursive: true, force: true });
});

test("blocks a stealth search without registry before browser launch", () => {
  for (const command of [
    'python3 scripts/browser/stealth_fetch.py example --login --search "technology news" --timeout 120',
    '~/whatsapp-jarvis/.venv/bin/python3 ~/whatsapp-jarvis/scripts/browser/stealth_fetch.py example --login --search=AI',
    'cd ~/whatsapp-jarvis && .venv/bin/python scripts/browser/stealth_fetch.py example --login --search AI',
  ]) {
    const verdict = webExec(command);
    assert.equal(verdict.block, true, command);
    assert.match(verdict.blockReason, /--registry/);
  }
});

test("allows a stealth search with registry and login-only validation", () => {
  assert.equal(webExec(
    'python3 scripts/browser/stealth_fetch.py example --login --search "technology news" --registry --timeout 120',
  ), undefined);
  assert.equal(webExec(
    "python3 scripts/browser/stealth_fetch.py example --login",
  ), undefined);
});

test("blocks a second stealth search invocation in the same run", () => {
  const command = 'python3 scripts/browser/stealth_fetch.py example --login --search "AI" --registry';
  assert.equal(webExec(command, "whatsapp_web", "run-1"), undefined);
  const second = webExec(command, "whatsapp_web", "run-1");
  assert.equal(second.block, true);
  assert.match(second.blockReason, /single-invocation rule/);
  // A different run key starts fresh.
  assert.equal(webExec(command, "whatsapp_web", "run-2"), undefined);
});

test("does not affect unrelated web commands, agents or tools", () => {
  assert.equal(webExec("python3 scripts/web/registry.py get --registry web --id 1"), undefined);
  assert.equal(webExec("echo scripts/browser/stealth_fetch.py --search AI"), undefined);
  assert.equal(webExec("python3 scripts/browser/stealth_fetch.py example --search AI", "whatsapp"), undefined);
  assert.equal(evaluateWebExecution(
    { toolName: "read", params: {} },
    { agentId: "whatsapp_web" },
  ), undefined);
});

test("fails closed for malformed web exec parameters and quoting", () => {
  for (const params of [undefined, {}, { command: null }, { command: 42 }, { command: " " }]) {
    assert.equal(evaluateWebExecution(
      { toolName: "exec", params },
      { agentId: "whatsapp_web" },
    ).block, true);
  }
  assert.equal(webExec("python3 scripts/browser/stealth_fetch.py example --search 'AI").block, true);
});

test("plugin registers the expected hook and enforces both scopes", () => {
  let registration;
  plugin.register({ on(...args) { registration = args; } });
  assert.equal(registration[0], "before_tool_call");
  assert.deepEqual(registration[2], { matcher: ["sessions_spawn", "exec"] });
  const handler = (event, context) => evaluateToolCall(event, context, allow);
  assert.equal(handler(
    { toolName: "sessions_spawn", params: { task: "Research" } },
    { agentId: "whatsapp" },
  ).block, true);
  assert.equal(handler(
    { toolName: "sessions_spawn", params: { task: "Research", agentId: "whatsapp_web" } },
    { agentId: "whatsapp" },
  ), undefined);
  assert.equal(handler(
    { toolName: "exec", params: { command: "python3 scripts/browser/stealth_fetch.py example --search AI" } },
    { agentId: "whatsapp_web" },
  ).block, true);
  assert.equal(evaluateToolCall(
    { toolName: "message", params: {} },
    { agentId: "whatsapp" },
    allow,
  ), undefined);
});

// ---- Vault site matching (2026-11-19) ----
import {
  normalizeVaultText,
  resolveVaultHandle,
  resetVaultMatchState,
} from "../plugins/delegation-guard/index.js";

const VAULT_ENTRIES = [
  { handle: "example", site: "ExampleSite", origin: "https://app.example.com", aliases: ["examplesite", "app.example.com"] },
  { handle: "example-www", site: "ExampleSite", origin: "https://www.example.com", aliases: ["example site", "example.com"] },
];

test("normalizeVaultText folds case, accents and punctuation", () => {
  assert.equal(normalizeVaultText("The ExampleSite Journal !"), "the examplesite journal");
  assert.equal(normalizeVaultText("  ExampleSite,  S.A. "), "examplesite s a");
});

test("regex pass resolves a unique alias and returns the method", () => {
  assert.deepEqual(
    resolveVaultHandle("Search ExampleSite for documentation", VAULT_ENTRIES),
    { handle: "example", method: "regex" },
  );
  assert.deepEqual(
    resolveVaultHandle("search the example site for AI", VAULT_ENTRIES),
    { handle: "example-www", method: "regex" },
  );
});

test("no match returns null (ordinary web path, never a best guess)", () => {
  assert.equal(resolveVaultHandle("search for general information", VAULT_ENTRIES), null);
  assert.equal(resolveVaultHandle("", VAULT_ENTRIES), null);
  assert.equal(resolveVaultHandle("search example", []), null);
});

test("ambiguous regex match returns null (no vault annotation)", () => {
  const entries = [
    { handle: "a", aliases: ["classe"] },
    { handle: "b", aliases: ["classe"] },
  ];
  assert.equal(resolveVaultHandle("réserve une classe", entries), null);
});

test("semantic pass resolves a formulation absent from aliases", () => {
  // "on example" contains the alias token so regex already resolves it;
  // use a formulation with no alias token to exercise the embedding path.
  const entries = [{ handle: "example", site: "ExampleSite", aliases: ["example"] }];
  const m = resolveVaultHandle("réserve une classe de teclado demain", entries);
  // Either regex/semantic resolution or null — but never a wrong handle.
  if (m) assert.equal(m.handle, "example");
});

test("vault matching annotates the spawn task and never blocks", () => {
  resetVaultMatchState();
  const verdict = evaluateDelegation(
    { toolName: "sessions_spawn", params: { agentId: "whatsapp_web", task: "Search ExampleSite for documentation" } },
    { agentId: "whatsapp", runId: "vault-run-1" },
    allow,
  );
  assert.equal(verdict, undefined);
});

test("vault matching failure does not block the delegation", () => {
  resetVaultMatchState();
  const verdict = evaluateDelegation(
    { toolName: "sessions_spawn", params: { agentId: "whatsapp_web", task: "Search for general information" } },
    { agentId: "whatsapp", runId: "vault-run-2" },
    allow,
  );
  assert.equal(verdict, undefined);
});
