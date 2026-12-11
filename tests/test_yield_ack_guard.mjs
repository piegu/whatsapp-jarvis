import assert from "node:assert/strict";
import test from "node:test";
import plugin, { evaluateYieldAcknowledgment } from "../plugins/yield-ack-guard/index.js";

const yieldWith = (acknowledgment, agentId = "whatsapp") => evaluateYieldAcknowledgment(
  { toolName: "sessions_yield", params: { acknowledgment } },
  { agentId },
);

test("quick tasks may yield silently without an acknowledgment", () => {
  assert.equal(yieldWith(undefined), undefined);
  assert.equal(yieldWith(""), undefined);
  assert.equal(yieldWith("   "), undefined);
});

test("long-task yield acknowledgments are blocked with the required message sequence", () => {
  const verdict = yieldWith("Je lance la recherche sur ExampleSite, environ 2 à 4 minutes.");
  assert.equal(verdict.block, true);
  assert.match(verdict.blockReason, /message\(action="send"\)/);
  assert.match(verdict.blockReason, /personalized/);
  assert.match(verdict.blockReason, /duration range/);
  assert.match(verdict.blockReason, /estimate/);
  assert.match(verdict.blockReason, /same turn/);
  assert.match(verdict.blockReason, /without an acknowledgment/);
});

test("only root sessions_yield calls are affected", () => {
  assert.equal(yieldWith("Working", "whatsapp_web"), undefined);
  assert.equal(evaluateYieldAcknowledgment(
    { toolName: "message", params: { acknowledgment: "Working" } },
    { agentId: "whatsapp" },
  ), undefined);
});

test("plugin registers both the mechanical yield guard and legacy payload filter", () => {
  const registrations = [];
  plugin.register({ on(...args) { registrations.push(args); } });
  assert.equal(registrations[0][0], "before_tool_call");
  assert.equal(registrations[0][1], evaluateYieldAcknowledgment);
  assert.deepEqual(registrations[0][2], { matcher: ["sessions_yield"] });
  assert.equal(registrations[1][0], "reply_payload_sending");
});
