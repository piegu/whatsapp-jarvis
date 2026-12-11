import assert from "node:assert/strict";
import test from "node:test";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const WORKSPACE = resolve(dirname(fileURLToPath(import.meta.url)), "..");

import plugin, {
  evaluateToolCall,
  validateRegistryCommand,
} from "../plugins/understanding-exec-guard/index.js";

const GET = `${WORKSPACE}/.venv/bin/python3 ${WORKSPACE}/scripts/web/registry.py get --registry web --id 12`;
const APPEND_PREFIX = `${WORKSPACE}/.venv/bin/python3 ${WORKSPACE}/scripts/web/registry.py append-understanding`;

function appendCommand(payload = { source_ref: 12, language: "fr" }) {
  return `${APPEND_PREFIX} <<'JSON'\n${JSON.stringify(payload, null, 2)}\nJSON`;
}

function execCall(command, agentId = "whatsapp_understanding") {
  return evaluateToolCall(
    { toolName: "exec", params: { command } },
    { agentId },
  );
}

test("allows the exact web-registry read with canonical or resolved workspace paths", () => {
  assert.deepEqual(validateRegistryCommand(GET), { allowed: true, operation: "get_web" });
  assert.deepEqual(execCall(GET), {
    params: { command: GET, workdir: WORKSPACE },
  });
  const resolved = GET;
  assert.deepEqual(execCall(resolved), {
    params: { command: resolved, workdir: WORKSPACE },
  });
});

test("allows append-understanding with one JSON object in a quoted heredoc", () => {
  const command = appendCommand({
    source_ref: 12,
    language: "fr",
    answer_draft: "Literal $(command) and `command` text remains inert in a quoted heredoc.",
  });
  assert.deepEqual(validateRegistryCommand(command), {
    allowed: true,
    operation: "append_understanding",
  });
  assert.deepEqual(execCall(command), {
    params: { command, workdir: WORKSPACE },
  });
});

test("canonicalizes the exact observed relative get command and its workdir", () => {
  const relativeGet = "python3 scripts/web/registry.py get --registry web --id 12";
  const canonicalGet = GET;
  assert.deepEqual(execCall(relativeGet), {
    params: { command: canonicalGet, workdir: WORKSPACE },
  });
});

test("canonicalizes the bare script-name variants the leaf emits", () => {
  const canonicalGet = GET;
  for (const prefix of [
    "registry.py",
    "./registry.py",
    "python3 registry.py",
    `${WORKSPACE}/registry.py`,
    `python3 ${WORKSPACE}/registry.py`,
  ]) {
    const relativeGet = `${prefix} get --registry web --id 12`;
    assert.deepEqual(execCall(relativeGet), {
      params: { command: canonicalGet, workdir: WORKSPACE },
    });
  }
  // Chained or multi-line variants stay blocked even after prefix rewriting.
  for (const bad of [
    "python3 registry.py get --registry web --id 18 && python3 registry.py get --registry web --id 19",
    "python3 registry.py get --registry web --id 18\npython3 registry.py get --registry web --id 19",
    `find ${WORKSPACE} -name registry.py | head`,
    "python3 registry.py get --registry understanding --id 1",
    "python3 registry.py get --registry web --id 0",
  ]) {
    assert.ok(execCall(bad).block, `expected block: ${bad}`);
  }
});

test("canonicalizes the exact relative append command without changing its heredoc", () => {
  const command = appendCommand();
  const relativeAppend = command.replace(
    `${WORKSPACE}/.venv/bin/python3 ${WORKSPACE}/scripts/web/registry.py`,
    "python3 scripts/web/registry.py",
  );
  const canonicalAppend = command;
  assert.deepEqual(execCall(relativeAppend), {
    params: { command: canonicalAppend, workdir: WORKSPACE },
  });
});

test("normalizes an incorrect model-supplied workdir after strict command validation", () => {
  const verdict = evaluateToolCall(
    {
      toolName: "exec",
      params: {
        command: GET,
        workdir: `${WORKSPACE}/system/system/web`,
        yield_time_ms: 1000,
      },
    },
    { agentId: "whatsapp_understanding" },
  );
  assert.deepEqual(verdict, {
    params: {
      command: GET,
      workdir: WORKSPACE,
      yield_time_ms: 1000,
    },
  });
});

test("does not affect Jarvis, the web agent, or an unrelated agent", () => {
  for (const agentId of ["whatsapp", "whatsapp_web", "other"]) {
    assert.equal(execCall("ls -la", agentId), undefined);
    assert.equal(evaluateToolCall({ toolName: "read" }, { agentId }), undefined);
  }
});

test("blocks exploration and direct registry-file access", () => {
  for (const command of [
    `ls ${WORKSPACE}/system`,
    `grep web_results ${WORKSPACE}/system/web/web_results.jsonl`,
    `cat ${WORKSPACE}/system/web/web_results.jsonl`,
    `find ${WORKSPACE} -name registry.py`,
  ]) {
    assert.equal(execCall(command).block, true);
  }
});

test("blocks alternate interpreters, scripts, registries, ids, and options", () => {
  for (const command of [
    GET.replace(`${WORKSPACE}/.venv/bin/python3`, "python3"),
    GET.replace("scripts/web/registry.py", "scripts/web/other.py"),
    "python3 scripts/web/other.py get --registry web --id 12",
    "python3 scripts/web/registry.py get --registry understanding --id 12",
    "python3 scripts/web/registry.py get --registry web --id 12 && echo done",
    GET.replace("--registry web", "--registry understanding"),
    GET.replace("--id 12", "--id 0"),
    GET.replace("--id 12", "--id 12 --verbose"),
  ]) {
    assert.equal(execCall(command).block, true);
  }
});

test("blocks shell chaining, redirection, fallback commands, and temporary files", () => {
  for (const command of [
    `cd ${WORKSPACE} && ${GET}`,
    `${GET} && echo done`,
    `${GET}; echo done`,
    `${GET} | head`,
    `${GET} 2>&1`,
    `${GET} || ${GET}`,
    `${APPEND_PREFIX} < /tmp/block.json`,
    `cat > /tmp/block.json <<'JSON'\n{}\nJSON\n${APPEND_PREFIX} < /tmp/block.json`,
  ]) {
    assert.equal(execCall(command).block, true);
  }
});

test("blocks unquoted heredocs, malformed JSON, non-objects, and generated fields", () => {
  for (const command of [
    `${APPEND_PREFIX} <<JSON\n{}\nJSON`,
    appendCommand().replace("\nJSON", "\nJSON\necho done"),
    `${APPEND_PREFIX} <<'JSON'\nnot-json\nJSON`,
    `${APPEND_PREFIX} <<'JSON'\n[]\nJSON`,
    appendCommand({ id: 4, source_ref: 12 }),
    appendCommand({ created_at: "2026-11-16T12:00:00Z", source_ref: 12 }),
  ]) {
    assert.equal(execCall(command).block, true);
  }
});

test("blocks every non-exec tool for the understanding leaf", () => {
  for (const toolName of ["read", "write", "edit", "apply_patch", "process", "sessions_spawn", "message", "browser"]) {
    const verdict = evaluateToolCall({ toolName, params: {} }, { agentId: "whatsapp_understanding" });
    assert.equal(verdict.block, true, toolName);
    assert.match(verdict.blockReason, /registry-only contract/);
  }
});

test("fails closed for missing or malformed exec parameters", () => {
  for (const params of [undefined, {}, { command: null }, { command: 42 }, { command: " " }]) {
    assert.equal(evaluateToolCall(
      { toolName: "exec", params },
      { agentId: "whatsapp_understanding" },
    ).block, true);
  }
});

test("plugin registers a global before_tool_call hook and enforces its scope", () => {
  let registration;
  plugin.register({ on(...args) { registration = args; } });
  assert.equal(registration[0], "before_tool_call");
  const handler = registration[1];
  assert.deepEqual(handler({ toolName: "exec", params: { command: GET } }, { agentId: "whatsapp_understanding" }), {
    params: { command: GET, workdir: WORKSPACE },
  });
  assert.equal(handler({ toolName: "exec", params: { command: "ls" } }, { agentId: "whatsapp_understanding" }).block, true);
  assert.equal(handler({ toolName: "exec", params: { command: "ls" } }, { agentId: "whatsapp_web" }), undefined);
});
