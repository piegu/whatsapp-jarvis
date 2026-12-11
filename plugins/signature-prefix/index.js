import { appendFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/logs/signature-prefix.log`;
const SIGNATURE = "🦸";

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

export default {
  id: "signature-prefix",
  name: "Signature Prefix",
  description: "Prefixes every outgoing message of the root agent with its signature emoji.",
  register(api) {
    api.on("message_sending", (event, ctx) => {
      // The message_sending context does not reliably expose ctx.agentId.
      // We restrict to the root agent channel (dedicated to this agent).
      // Another agent system under OpenClaw uses a different channel and is not affected.
      if (ctx.channelId !== "whatsapp") {
        return;
      }

      const content = event.content;
      if (typeof content !== "string" || content.trim() === "") {
        return;
      }
      if (content.trimStart().startsWith(SIGNATURE)) {
        return;
      }

      log(`prefixing message (${content.length} chars)`);
      return { content: `${SIGNATURE} ${content}` };
    });
  },
};
