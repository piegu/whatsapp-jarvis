import assert from "node:assert/strict";
import test from "node:test";
import { hasPendingExtraction } from "../plugins/intake-orchestrator/index.js";

test("a fresh unresolved extraction suppresses the placeholder turn", () => {
  assert.equal(hasPendingExtraction([{ startedAt: 1_000, resolved: false }], 2_000), true);
});

test("a completed extraction is drained instead of suppressing another turn", () => {
  assert.equal(hasPendingExtraction([{ startedAt: 1_000, resolved: true }], 2_000), false);
});

test("stale and empty queues do not suppress the turn", () => {
  assert.equal(hasPendingExtraction([{ startedAt: 1_000 }], 200_000), false);
  assert.equal(hasPendingExtraction([], 2_000), false);
  assert.equal(hasPendingExtraction(undefined, 2_000), false);
});
