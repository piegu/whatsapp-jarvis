// Media Isolation Guard (plugin)
// Blocks OpenClaw's native media-understanding tools (view_image, pdf) for
// every agent of the Jarvis system (whatsapp + whatsapp_*). The
// intake-orchestrator plugin is the single media flow for that system, so Jarvis
// agents must never process an inbound file with OpenClaw's own tools.
//
// LIGHT read-block: the generic `read` tool is also blocked, but ONLY when its
// target path has a media extension. Jarvis reads text files (md, txt, json,
// etc.) normally; media files are never read directly because the model cannot
// see them and the intake pipeline already extracted their text into the wiki.
//
// This is a runtime safety net on top of the static `tools.deny` entries in
// openclaw.json: it covers every whatsapp_* agent by prefix, including any
// future agent that is added without an explicit tools.deny.
import { appendFileSync } from "node:fs";
import { dirname, resolve, join } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = join(WORKSPACE, "logs", "media-isolation-guard.log");

// OpenClaw native tools that understand/process a media file directly.
const MEDIA_TOOLS = new Set(["view_image", "pdf"]);

// Media file extensions that must never be read directly by a Jarvis agent.
const MEDIA_EXTENSIONS = new Set([
  ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".tif", ".tiff",
  ".heic", ".avif",
  ".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".mpg", ".mpeg", ".wmv",
  ".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".opus", ".wma",
  ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods",
  ".odp", ".rtf", ".epub",
]);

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

function hasMediaExtension(path) {
  if (typeof path !== "string") {
    return false;
  }
  const clean = path.split(/[?#]/)[0].toLowerCase();
  const ext = clean.slice(clean.lastIndexOf("."));
  return MEDIA_EXTENSIONS.has(ext);
}

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function isJarvisAgent(agentId) {
  return agentId === "whatsapp" || (typeof agentId === "string" && agentId.startsWith("whatsapp_"));
}

export default {
  id: "media-isolation-guard",
  name: "Media Isolation Guard",
  description:
    "Block OpenClaw native media tools (view_image, pdf) and read on media files for Jarvis-system agents (whatsapp + whatsapp_*).",
  register(api) {
    api.on(
      "before_tool_call",
      async (event, ctx) => {
        const toolName = event.toolName;
        const agentId = ctx.agentId || event.agentId;
        if (!isJarvisAgent(agentId)) {
          return;
        }
        if (MEDIA_TOOLS.has(toolName)) {
          log(`BLOCKED agent=${agentId} tool=${toolName}`);
          return {
            block: true,
            blockReason: `Media processing for the Jarvis system is handled exclusively by the intake-orchestrator plugin. Agent "${agentId}" is not allowed to use the native tool "${toolName}".`,
          };
        }
        // exec backstop: Jarvis must never launch an extraction script on a
        // staged inbound media path. The intake pipeline (running server-side,
        // not via the `exec` tool) already extracted the text and injected it
        // into Jarvis's context, so re-extraction would duplicate a done step.
        // The ONLY legit direct launch is keep_media.py (explicit heavy keep),
        // which runs the extraction internally with --explicit/--allow.
        if (toolName === "exec") {
          const commandText = typeof event?.params?.command === "string" ? event.params.command : "";
          const command = commandText.toLowerCase();
          const hasStagedMediaPath = command.includes("/media/inbound/openclaw-staged-");
          // Extension regex deliberately NOT used: doc scripts legitimately use
          // media-looking extensions as --format/--out (text_to_doc --format docx),
          // which the regex matched and caused a 90+ tool-call retry loop.
          if (hasStagedMediaPath) {
            const isLegitimateKeep = /keep_media\.py/.test(command);
            if (!isLegitimateKeep) {
              log(`BLOCKED agent=${agentId} tool=exec staged-media ${commandText.slice(0, 300)}`);
              return {
                block: true,
                blockReason: `The inbound media was already processed and its text injected before your turn. Do not re-extract/re-transcribe/re-read it. Drop this call. If the user asked to keep/save/archive the file, run "python3 scripts/intake/keep_media.py <path>" instead.`,
              };
            }
          }
        }
        if (toolName === "read") {
          const targets = extractTargetPaths(event.params);
          const mediaTargets = targets.filter(hasMediaExtension);
          if (mediaTargets.length === 0) {
            return;
          }
          log(
            `BLOCKED agent=${agentId} tool=read targets=${JSON.stringify(mediaTargets)}`
          );
          return {
            block: true,
            blockReason: `Jarvis agents read text files only; media files are processed by the intake pipeline, which extracts their text into the wiki. Agent "${agentId}" attempted to read ${mediaTargets.join(", ")}.`,
          };
        }
      },
      { matcher: [...MEDIA_TOOLS, "read", "exec"] }
    );
  },
};

