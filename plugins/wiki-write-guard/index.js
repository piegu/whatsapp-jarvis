// Wiki Write Guard (plugin)
// Blocks any write/edit/apply_patch that targets the wiki vault directory
// unless the calling agent is the dedicated "whatsapp_wiki" agent.
//
// This enforces the rule: ONLY the wiki agent may update the wiki. All other
// agents (including Jarvis) may only read it.
import { appendFileSync } from "node:fs";
import { resolve, normalize, join } from "node:path";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const WIKI_DIR = normalize(join(WORKSPACE, "wiki"));
const WIKI_AGENT = "whatsapp_wiki";
const LOG_FILE = join(WORKSPACE, "logs", "wiki-write-guard.log");

// Tools that can write files to the filesystem.
const WRITE_TOOLS = new Set(["write", "edit", "apply_patch", "write_file", "edit_file"]);

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

// Best-effort extraction of the target path(s) from a tool call's params.
// Different tools use different param names; we check the common ones.
function extractTargetPaths(params) {
  const paths = [];
  if (!params || typeof params !== "object") {
    return paths;
  }
  const candidates = [
    params.path,
    params.filePath,
    params.file_path,
    params.target,
    params.dest,
    params.destination,
    params.filename,
    params.file,
  ];
  for (const c of candidates) {
    if (typeof c === "string" && c.trim()) {
      paths.push(c);
    }
  }
  if (Array.isArray(params.paths)) {
    for (const p of params.paths) {
      if (typeof p === "string" && p.trim()) {
        paths.push(p);
      }
    }
  }
  if (Array.isArray(params.files)) {
    for (const p of params.files) {
      if (typeof p === "string" && p.trim()) {
        paths.push(p);
      }
    }
  }
  return paths;
}

function isInsideWiki(p) {
  try {
    // Resolve relative paths against the workspace first, then against cwd.
    let abs = resolve(p);
    if (!p.startsWith("/")) {
      const wsAbs = resolve(WORKSPACE, p);
      if (wsAbs.startsWith(WORKSPACE + "/") || wsAbs === WORKSPACE) {
        abs = wsAbs;
      }
    }
    return abs === WIKI_DIR || abs.startsWith(WIKI_DIR + "/");
  } catch (_) {
    return false;
  }
}

export default {
  id: "wiki-write-guard",
  name: "Wiki Write Guard",
  description:
    "Block write/edit/apply_patch calls that target the wiki vault unless the calling agent is the dedicated wiki agent.",
  register(api) {
    api.on(
      "before_tool_call",
      async (event, ctx) => {
        const toolName = event.toolName;
        if (!WRITE_TOOLS.has(toolName)) {
          return;
        }
        const agentId = ctx.agentId || event.agentId;
        if (agentId === WIKI_AGENT) {
          return;
        }

        const params = event.params || {};
        const targets = extractTargetPaths(params);
        // Also consider host-derived path hints (e.g. apply_patch).
        if (Array.isArray(event.derivedPaths)) {
          targets.push(...event.derivedPaths);
        }

        const wikiTargets = targets.filter(isInsideWiki);
        if (wikiTargets.length === 0) {
          return;
        }

        log(
          `BLOCKED agent=${agentId} tool=${toolName} targets=${JSON.stringify(wikiTargets)}`
        );
        return {
          block: true,
          blockReason: `Only the wiki agent may write to the wiki vault. Agent "${agentId}" attempted ${toolName} on ${wikiTargets.join(", ")}.`,
        };
      },
      { matcher: [...WRITE_TOOLS] }
    );
  },
};
