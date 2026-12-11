import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";

import plugin, { createUnderstandingReadTool } from "../plugins/understanding-read/index.js";

const ROOT = resolve(new URL("..", import.meta.url).pathname);
const PYTHON = "/usr/bin/python3";

function fixture(t) {
  const workspace = mkdtempSync(join(tmpdir(), "understanding-read-"));
  t.after(() => execFileSync("/usr/bin/rm", ["-rf", workspace]));
  const scriptDir = join(workspace, "scripts", "web");
  mkdirSync(scriptDir, { recursive: true });
  writeFileSync(join(scriptDir, "registry.py"), readFileSync(join(ROOT, "scripts", "web", "registry.py")));
  return {
    workspace,
    tool: createUnderstandingReadTool({ workspace, python: PYTHON }),
  };
}

function block(id, extra = {}) {
  return {
    id,
    created_at: "2026-11-16T12:00:00Z",
    source_ref: 3,
    language: "fr",
    objective: "Internal objective that Jarvis does not need to read again",
    delivery: { channels: ["whatsapp"], format: null },
    status: "ok",
    verification: { items_in_source: 1, items_processed: 1, skipped: [] },
    key_points: ["Point clé"],
    answer_draft: "Réponse prête à personnaliser.",
    gaps: [],
    internal_field: "must not be returned",
    ...extra,
  };
}

function writeBlock(workspace, id, archived = false) {
  const directory = join(workspace, "system", "understanding", ...(archived ? ["archive"] : []));
  mkdirSync(directory, { recursive: true });
  const filename = archived ? "understanding_results-2026-10.jsonl" : "understanding_results.jsonl";
  writeFileSync(join(directory, filename), `${JSON.stringify(block(id))}\n`);
}

async function execute(tool, id) {
  const response = await tool.execute("call", { id });
  return JSON.parse(response.content[0].text);
}

test("plugin factory fails closed outside the root whatsapp agent", () => {
  let factory;
  plugin.register({ registerTool(value) { factory = value; } });
  assert.equal(factory({ agentId: "whatsapp_understanding" }), null);
  assert.equal(factory({ agentId: "whatsapp_web" }), null);
  assert.equal(factory({}), null);
  assert.equal(factory(), null);
  assert.equal(factory({ agentId: "whatsapp" }).name, "understanding_read");
});

test("tool rejects missing, non-integer and non-positive ids without running a process", async (t) => {
  let calls = 0;
  const tool = createUnderstandingReadTool({
    workspace: "/unused",
    runner() { calls += 1; throw new Error("must not run"); },
  });
  for (const id of [undefined, null, true, "1", 0, -1, 1.5]) {
    assert.deepEqual(await execute(tool, id), {
      error: "id must be a positive integer",
      error_code: "invalid_input",
    });
  }
  assert.equal(calls, 0);
});

test("tool reads an active block and returns only the delivery fields", async (t) => {
  const { workspace, tool } = fixture(t);
  writeBlock(workspace, 7);
  const output = await execute(tool, 7);
  assert.deepEqual(Object.keys(output), [
    "id", "source_ref", "language", "delivery", "status", "verification",
    "key_points", "answer_draft", "gaps",
  ]);
  assert.equal(output.id, 7);
  assert.equal(output.answer_draft, "Réponse prête à personnaliser.");
  assert.equal("objective" in output, false);
  assert.equal("created_at" in output, false);
  assert.equal("internal_field" in output, false);
});

test("tool reads a block from a monthly archive", async (t) => {
  const { workspace, tool } = fixture(t);
  writeBlock(workspace, 4, true);
  const output = await execute(tool, 4);
  assert.equal(output.id, 4);
  assert.equal(output.source_ref, 3);
});

test("tool returns the registry not_found error as structured JSON", async (t) => {
  const { tool } = fixture(t);
  const output = await execute(tool, 99);
  assert.equal(output.error_code, "not_found");
  assert.equal(typeof output.error, "string");
});

test("tool sanitizes an unexpected process failure", async () => {
  const tool = createUnderstandingReadTool({
    workspace: "/unused",
    runner() { throw new Error("sensitive process detail"); },
  });
  assert.deepEqual(await execute(tool, 1), {
    error: "The understanding registry could not be read",
    error_code: "registry_error",
  });
});
