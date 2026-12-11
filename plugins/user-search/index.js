// User Search (plugin)
// Provides the `user_search` tool: a lightweight, zero-token keyword search over
// the user profile store so Jarvis can recall durable facts about the human on
// demand (mirrors memory_search/wiki_search but scoped to the profile files).
//
// Files searched (in priority order):
//   - USER.md                          (short durable profile, injected in system prompt)
//   - system/user_profile/user-knowledge.md   (long-form detail store)
//   - system/user_profile/user-update-draft.md (pending consolidation draft)
//   - system/user_profile/runs.log     (per-run activity log, if present)
//
// This is a deterministic keyword/weighted search (no LLM, no network, no
// embeddings) so it costs 0 tokens and works offline. It returns ranked excerpts
// with the source path and line numbers so Jarvis can cite precisely.
import { readFileSync, existsSync } from "node:fs";
import { dirname, resolve, join } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");

const SOURCES = [
  { path: "USER.md", weight: 1.0 },
  { path: "system/user_profile/user-knowledge.md", weight: 0.9 },
  { path: "system/user_profile/user-update-draft.md", weight: 0.6 },
  { path: "system/user_profile/runs.log", weight: 0.4 }
];

const DEFAULT_MAX_RESULTS = 6;
const DEFAULT_MIN_SCORE = 0.15;

function readSource(rel) {
  const abs = resolve(WORKSPACE, rel);
  if (!existsSync(abs)) return null;
  try {
    return { rel, abs, text: readFileSync(abs, "utf8") };
  } catch (_) {
    return null;
  }
}

// Split a query into normalized tokens (lowercase, strip accents, keep words).
function tokenize(text) {
  return text
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .split(/[^a-z0-9]+/)
    .filter((t) => t.length > 1);
}

function scoreLine(line, queryTokens) {
  const tokens = tokenize(line);
  if (tokens.length === 0) return 0;
  let score = 0;
  for (const qt of queryTokens) {
    for (const t of tokens) {
      if (t === qt) score += 2;
      else if (t.startsWith(qt) || qt.startsWith(t)) score += 1;
    }
  }
  // Normalize by line length so short dense lines rank above long ones.
  return score / Math.sqrt(tokens.length);
}

function search(query, maxResults, minScore) {
  const queryTokens = tokenize(query);
  if (queryTokens.length === 0) return [];
  const hits = [];
  for (const src of SOURCES) {
    const file = readSource(src.path);
    if (!file) continue;
    const lines = file.text.split("\n");
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line) continue;
      const raw = scoreLine(line, queryTokens);
      if (raw <= 0) continue;
      const score = raw * src.weight;
      if (score < minScore) continue;
      hits.push({
        score: Math.round(score * 100) / 100,
        source: src.path,
        line: i + 1,
        text: line.slice(0, 400)
      });
    }
  }
  hits.sort((a, b) => b.score - a.score);
  return hits.slice(0, maxResults);
}

export default {
  id: "user-search",
  name: "User Search",
  description:
    "Zero-token keyword search over the user profile store (USER.md, user-knowledge.md, user-update-draft.md, runs.log) so Jarvis can recall durable facts about the human on demand.",
  register(api) {
    api.registerTool(
      (toolContext) => ({
        name: "user_search",
        label: "User Search",
        description:
          "Search the user profile store for durable facts about the human (identity, family, school, interests, preferences, habits, interaction style). Use this before answering anything about who the user is, his family, his preferences, or his personal data. Returns ranked excerpts with source path and line numbers.",
        parameters: {
          type: "object",
          properties: {
            query: { type: "string", description: "What to look up about the user (e.g. 'daughter school', 'cat', 'cooking', 'interaction style')." },
            maxResults: { type: "integer", minimum: 1, description: "Max excerpts to return (default 6)." },
            minScore: { type: "number", description: "Minimum relevance score (default 0.15)." }
          },
          required: ["query"],
          additionalProperties: false
        },
        async execute(_toolCallId, params) {
          const raw = params || {};
          const query = typeof raw.query === "string" ? raw.query : "";
          const maxResults = Number.isInteger(raw.maxResults) ? raw.maxResults : DEFAULT_MAX_RESULTS;
          const minScore = typeof raw.minScore === "number" ? raw.minScore : DEFAULT_MIN_SCORE;
          if (!query.trim()) {
            return {
              content: [{ type: "text", text: JSON.stringify({ error: "query is required" }, null, 2) }],
              details: { error: "query is required" }
            };
          }
          const results = search(query, maxResults, minScore);
          const payload = {
            query,
            count: results.length,
            results
          };
          return {
            content: [{ type: "text", text: JSON.stringify(payload, null, 2) }],
            details: payload
          };
        }
      }),
      { names: ["user_search"] }
    );
  }
};
