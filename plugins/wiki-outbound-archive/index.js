import { execFile } from "node:child_process";
import { existsSync, appendFileSync, mkdirSync } from "node:fs";
import { promisify } from "node:util";
import { homedir } from "node:os";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const execFileAsync = promisify(execFile);

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const EXTRACT_MEDIA = `${WORKSPACE}/scripts/intake/extract_media.py`;
const WIKI_ARCHIVER = `${WORKSPACE}/scripts/intake/archive-wiki.py`;
// Same interpreter as the inbound intake-orchestrator: it carries the
// docling/sherpa-onnx/PyMuPDF dependencies used by extract_media.py.
// Use the project venv (~/.venv), portable across hosts; override with
// JARVIS_PYTHON if the venv lives elsewhere.
const PYTHON = process.env.JARVIS_PYTHON || `${WORKSPACE}/.venv/bin/python3`;
const LOG_FILE = `${WORKSPACE}/logs/wiki-outbound-archive.log`;
const SEEN_DIR = `${WORKSPACE}/wiki/.archive-seen`;
// One-file-per-archive-marker so re-delivering the SAME generated file does
// not re-extract and re-ingest it (the 1:1 rule). Small, mutable, gitignored.
function markSeen(p) {
  try {
    mkdirSync(SEEN_DIR, { recursive: true });
    const h = Buffer.from(p).toString("base64url").slice(0, 120);
    const f = `${SEEN_DIR}/${h}.sent`;
    if (existsSync(f)) return true;
    appendFileSync(f, new Date().toISOString() + "\n");
    return false;
  } catch (_) {
    return false;
  }
}

// Media kinds that must NEVER be archived/ingested by default (only on
// explicit user request). Mirrors the inbound rule in archive-wiki.py:
// audio/video are transcribed/processed for the flow, but never stored in
// the wiki. Skipping them here avoids a useless and misleading router call.
const NEVER_ARCHIVE_EXTS = new Set([
  ".aac", ".aiff", ".alac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".webm", ".wma",
  ".3gp", ".avi", ".flv", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".ogv", ".webm", ".wmv",
]);

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

// Collect media paths from message tool params (mirrors OpenClaw's own collector).
function collectMediaPaths(params) {
  const urls = [];
  const seen = new Set();
  const push = (v) => {
    if (typeof v === "string" && v.trim() && !seen.has(v)) {
      seen.add(v);
      urls.push(v);
    }
  };
  const pushAttachment = (v) => {
    if (v && typeof v === "object" && !Array.isArray(v)) {
      for (const k of ["media", "mediaUrl", "path", "filePath", "fileUrl", "url"]) {
        push(v[k]);
      }
    }
  };
  for (const k of ["media", "mediaUrl", "path", "filePath", "fileUrl"]) {
    push(params[k]);
  }
  if (Array.isArray(params.mediaUrls)) {
    for (const u of params.mediaUrls) push(u);
  }
  if (Array.isArray(params.attachments)) {
    for (const a of params.attachments) pushAttachment(a);
  }
  return urls;
}

export default {
  id: "wiki-outbound-archive",
  name: "Wiki Outbound Archive",
  description: "Archive files sent by Jarvis/sub-agents (generated/edited) into the wiki via archive-wiki.py --force. Audio and video are never archived by default (same rule as inbound).",
  register(api) {
    // IMPORTANT (2026-10-09): this hook MUST be fire-and-forget. It used to
    // await extract_media.py + archive-wiki.py synchronously (up to 300s each)
    // inside before_tool_call. OpenClaw treats a slow/failing before_tool_call
    // hook as "Tool call blocked because before_tool_call hook failed", which
    // made the `message` tool retry in a loop, the run end with NO_REPLY, and
    // the native fallback "Agent couldn't generate a response" reach the user.
    // Archiving is a background concern: it must NEVER delay or block the
    // actual WhatsApp delivery.
    api.on(
      "before_tool_call",
      (event, ctx) => {
        if (event.toolName !== "message") {
          return;
        }
        if (ctx.agentId && !ctx.agentId.startsWith("whatsapp")) {
          return;
        }

        const params = event.params || {};
        const paths = collectMediaPaths(params);
        if (paths.length === 0) {
          return;
        }
        // Optional generation/editing prompt (message param `prompt`): stored
        // in the wiki page of the generated file by archive-wiki.py.
        const prompt = typeof params.prompt === "string" && params.prompt.trim() ? params.prompt.trim() : null;

        if (!existsSync(WIKI_ARCHIVER)) {
          log(`archive-wiki.py not found at ${WIKI_ARCHIVER}`);
          return;
        }

        // Fire-and-forget: never await inside the hook. The message tool call
        // returns immediately; archiving continues in the background.
        for (const p of paths) {
          if (!existsSync(p)) {
            log(`skip (not local): ${p}`);
            continue;
          }
          // 1:1 rule (2026-10-18): a generated file that has already been
          // archived must not be re-extracted/re-ingested (that created many
          // duplicate chat-image pages on 2026-10-09). Mark the path once and
          // skip it on subsequent deliveries.
          if (markSeen(p)) {
            log(`skip (already archived in this workspace): ${p}`);
            continue;
          }
          // Audio/video: never archived/ingested by default (explicit user
          // request required), same as inbound. Log once and move on.
          const ext = p.includes(".") ? "." + p.split(".").pop().toLowerCase() : "";
          if (NEVER_ARCHIVE_EXTS.has(ext)) {
            log(`skip (audio/video excluded from wiki by default): ${p}`);
            continue;
          }
          log(`processing outbound (background): ${p}${prompt ? " (with generation prompt)" : ""}`);
          (async () => {
            try {
              // Same pipeline as inbound, minus the scan/guardrail stages:
              // extract_media.py --outbound (trusted, no language-state side
              // effect) -> archive-wiki.py --force --extract-result <json>.
              const extractOut = `${WORKSPACE}/logs/tmp-outbound-extract-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.json`;
              const extractArgs = [EXTRACT_MEDIA, p, "--outbound", "--out", extractOut];
              const { stdout: extractStdout, stderr: extractStderr } = await execFileAsync(
                PYTHON, extractArgs,
                { timeout: 300000, maxBuffer: 20 * 1024 * 1024 }
              );
              if (extractStderr) {
                log(`extract stderr: ${p} -> ${extractStderr.trim().slice(0, 300)}`);
              }
              let extractResult;
              try {
                extractResult = JSON.parse(extractStdout);
              } catch (_) {
                log(`invalid JSON from extract_media.py for ${p}`);
                return;
              }
              if (!extractResult.processed) {
                log(`extract produced no text for ${p}; skipping archive`);
                return;
              }
              const routerArgs = [WIKI_ARCHIVER, p, "--force", "--extract-result", extractOut];
              if (prompt) {
                routerArgs.push("--prompt", prompt);
              }
              const { stdout, stderr } = await execFileAsync(
                PYTHON,
                routerArgs,
                { timeout: 300000, maxBuffer: 20 * 1024 * 1024 }
              );
              log(`done: ${p} -> ${stdout.trim().slice(0, 300)}`);
              if (stderr) {
                log(`stderr: ${stderr.trim().slice(0, 300)}`);
              }
            } catch (err) {
              log(`error: ${p} -> ${err.message}`);
            }
          })();
        }
      },
      { matcher: ["message"] },
    );
  },
};
