import { appendFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/system/actions/actions_log.jsonl`;
const CHANNEL = "whatsapp";

function log(msg) {
  try {
    const line = `[${new Date().toISOString()}] ${msg}\n`;
    appendFileSync(`${WORKSPACE}/logs/action-log.log`, line);
  } catch (_) {}
}

function hashText(text) {
  let h = 5381;
  for (let i = 0; i < text.length; i++) {
    h = ((h << 5) + h + text.charCodeAt(i)) | 0;
  }
  return (h >>> 0).toString(36);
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
  id: "action-log",
  name: "Action Log (Outbound)",
  description:
    "Append-only registry of every WhatsApp message actually delivered (message_sending hook). Gives the assistant a verifiable source for any claim about its own past actions. Zero tokens, zero latency beyond a file append.",
  register(api) {
    api.on("message_sending", (event, ctx) => {
      if (!isWhatsAppChannel(event, ctx)) return;
      const content = event.content;
      if (typeof content !== "string" || content.trim() === "") return;
      const entry = {
        ts: new Date().toISOString(),
        target: targetOf(event, ctx),
        hash: hashText(content),
        chars: content.length,
        preview: content.slice(0, 160),
      };
      try {
        mkdirSync(dirname(LOG_FILE), { recursive: true });
        appendFileSync(LOG_FILE, JSON.stringify(entry) + "\n");
      } catch (e) {
        log(`append failed: ${e.message}`);
      }
      return undefined;
    });
  },
};
