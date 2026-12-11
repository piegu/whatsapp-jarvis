import { appendFileSync, mkdirSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/logs/message-dedup.log`;
const STATE_FILE = `${WORKSPACE}/logs/message-dedup-state.json`;
const CHANNEL = "whatsapp";
const DEDUP_WINDOW_MS = 10000; // 10 s — identical message to same target = LLM duplicate tool-call

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    mkdirSync(dirname(LOG_FILE), { recursive: true });
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function hashText(text) {
  let h = 5381;
  for (let i = 0; i < text.length; i++) {
    h = ((h << 5) + h + text.charCodeAt(i)) | 0;
  }
  return (h >>> 0).toString(36);
}

function readState() {
  try {
    if (existsSync(STATE_FILE)) {
      return JSON.parse(readFileSync(STATE_FILE, "utf8"));
    }
  } catch (_) {}
  return { sends: [] };
}

function writeState(state) {
  try {
    mkdirSync(dirname(STATE_FILE), { recursive: true });
    writeFileSync(STATE_FILE, JSON.stringify(state, null, 2));
  } catch (e) {
    log(`state write failed: ${e.message}`);
  }
}

function isWhatsAppChannel(event, ctx) {
  const channel = ctx?.channelId || event?.channel || event?.metadata?.channel || "";
  return channel === CHANNEL;
}

function targetOf(event, ctx) {
  return (
    (typeof event?.to === "string" && event.to) ||
    (typeof event?.payload?.to === "string" && event.payload.to) ||
    (typeof ctx?.sessionKey === "string" && ctx.sessionKey) ||
    (typeof ctx?.conversationId === "string" && ctx.conversationId) ||
    ""
  );
}

export default {
  id: "message-dedup",
  name: "Message Dedup (Outbound)",
  description:
    "Blocks an outbound WhatsApp message identical to one already sent to the same target within the last few seconds (LLM duplicate tool-call guard). Native OpenClaw hook, no external machinery.",
  register(api) {
    api.on("message_sending", (event, ctx) => {
      if (!isWhatsAppChannel(event, ctx)) return;
      const content = event.content;
      if (typeof content !== "string" || content.trim() === "") return;
      const target = targetOf(event, ctx);
      const hash = hashText(content);
      const now = Date.now();

      const state = readState();
      let recent = state.sends.filter((s) => now - s.ts <= DEDUP_WINDOW_MS);
      const dup = recent.find((s) => s.hash === hash && s.target === target);
      if (dup) {
        log(`BLOCKED duplicate send to ${target} (hash ${hash}, last ${now - dup.ts} ms ago)`);
        return { cancel: true, cancelReason: `duplicate message to ${target} within ${DEDUP_WINDOW_MS}ms` };
      }

      recent.push({ ts: now, hash, target });
      if (recent.length > 200) recent = recent.slice(-200);
      state.sends = recent;
      writeState(state);
      return undefined;
    });
  },
};
