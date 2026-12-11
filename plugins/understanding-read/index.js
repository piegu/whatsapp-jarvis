// Read-only access to one understanding registry block for Jarvis.
//
// The root whatsapp agent remains a pure orchestrator: this tool accepts only
// a positive integer block id and executes the fixed registry.py get command.
// It exposes neither paths nor arbitrary commands and is unavailable to every
// other agent, including the understanding leaf worker.
import { execFileSync } from "node:child_process";
import { homedir } from "node:os";
import { env as processEnv } from "node:process";
import { resolve } from "node:path";

const __dirname = resolve(new URL(".", import.meta.url).pathname);
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const PYTHON = process.env.AGENT_PYTHON || `${WORKSPACE}/.venv/bin/python3`;
const ROOT_AGENT = "whatsapp";
const OUTPUT_FIELDS = [
  "id",
  "source_ref",
  "language",
  "delivery",
  "status",
  "verification",
  "key_points",
  "answer_draft",
  "gaps",
];

function inheritedEnv(workspace, python) {
  const env = {
    ...processEnv,
    JARVIS_WORKSPACE: workspace,
    AGENT_PYTHON: python,
    PYTHONUNBUFFERED: "1",
  };
  if (!env.PATH) env.PATH = process.env.PATH || "/usr/local/bin:/usr/bin:/bin";
  if (!env.HOME) env.HOME = homedir();
  return env;
}

function result(payload) {
  const text = JSON.stringify(payload, null, 2);
  return { content: [{ type: "text", text }], details: payload };
}

function registryError(error) {
  for (const stream of [error?.stderr, error?.stdout]) {
    const text = stream ? String(stream).trim() : "";
    if (!text) continue;
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed.error === "string" && typeof parsed.error_code === "string") {
        return { error: parsed.error, error_code: parsed.error_code };
      }
    } catch (_) {
      // An unexpected non-JSON process failure is sanitized below.
    }
  }
  return { error: "The understanding registry could not be read", error_code: "registry_error" };
}

export function createUnderstandingReadTool(options = {}) {
  const workspace = options.workspace || WORKSPACE;
  const python = options.python || PYTHON;
  const runner = options.runner || execFileSync;
  const registryScript = resolve(workspace, "scripts", "web", "registry.py");

  return {
    name: "understanding_read",
    label: "Understanding Read",
    description:
      "Read one understanding_results block by its positive integer id. Use after whatsapp_understanding returns understanding_results[M]. Returns the draft, verification, delivery and gaps; never reads arbitrary files.",
    parameters: {
      type: "object",
      properties: {
        id: { type: "integer", minimum: 1, description: "The M in understanding_results[M]." },
      },
      required: ["id"],
      additionalProperties: false,
    },
    async execute(_toolCallId, params) {
      const id = params?.id;
      if (!Number.isInteger(id) || id < 1) {
        return result({ error: "id must be a positive integer", error_code: "invalid_input" });
      }
      try {
        const stdout = runner(
          python,
          [registryScript, "get", "--registry", "understanding", "--id", String(id)],
          {
            timeout: 30000,
            maxBuffer: 4 * 1024 * 1024,
            encoding: "utf8",
            env: inheritedEnv(workspace, python),
          },
        );
        const block = JSON.parse(String(stdout));
        const filtered = {};
        for (const field of OUTPUT_FIELDS) {
          if (Object.hasOwn(block, field)) filtered[field] = block[field];
        }
        return result(filtered);
      } catch (error) {
        if (error instanceof SyntaxError) {
          return result({ error: "The understanding registry returned invalid JSON", error_code: "registry_error" });
        }
        return result(registryError(error));
      }
    },
  };
}

export default {
  id: "understanding-read",
  name: "Understanding Read",
  description: "Read-only, id-scoped understanding registry access for Jarvis.",
  register(api) {
    api.registerTool(
      (toolContext) => {
        if (toolContext?.agentId !== ROOT_AGENT) return null;
        return createUnderstandingReadTool();
      },
      { name: "understanding_read" },
    );
  },
};
