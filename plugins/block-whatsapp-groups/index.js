import { appendFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/logs/block-whatsapp-groups.log`;

// ---------------------------------------------------------------------------
// block-whatsapp-groups
//
// Blocks ALL outbound WhatsApp messages whose target is a GROUP or NEWSLETTER
// (@g.us / @newsletter JID). This closes the outbound hole left by
// channels.whatsapp.groupPolicy="disabled", which only filters INBOUND group
// messages but still lets Jarvis SEND to groups (the "Aguardando mensagem..."
// symptom: images sent to groups never arrive because the group is not a
// valid outbound target for the account).
//
// Generic by design (no phone number / accountId in this file): the folder can
// be cloned for another WhatsApp number and will work unchanged.
//
// Hooks:
//   - message_sending      (tool sends, incl. images via metadata.mediaUrls)
//   - reply_payload_sending (final assistant reply)
// ---------------------------------------------------------------------------

const GROUP_TARGET_RE = /(?:@g\.us|@newsletter)$/i;
const GROUP_SESSION_RE = /(?:^|:)group:/i;
const CHANNEL = "whatsapp";

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    mkdirSync(dirname(LOG_FILE), { recursive: true });
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function looksLikeGroupTarget(value) {
  return typeof value === "string" && GROUP_TARGET_RE.test(value);
}

function isGroupSession(sessionKey) {
  return typeof sessionKey === "string" && GROUP_SESSION_RE.test(sessionKey);
}

function classifiesAsGroup(event, ctx) {
  const to =
    (typeof event?.to === "string" && event.to) ||
    (typeof event?.payload?.to === "string" && event.payload.to) ||
    "";
  const sessionKey =
    (typeof ctx?.sessionKey === "string" && ctx.sessionKey) ||
    (typeof event?.sessionKey === "string" && event.sessionKey) ||
    "";
  const conversationId = typeof ctx?.conversationId === "string" ? ctx.conversationId : "";
  return (
    looksLikeGroupTarget(to) ||
    looksLikeGroupTarget(conversationId) ||
    isGroupSession(sessionKey)
  );
}

function isWhatsAppChannel(event, ctx) {
  const channel =
    ctx?.channelId ||
    event?.channel ||
    event?.metadata?.channel ||
    "";
  return channel === CHANNEL;
}

function cancelMessage(event, hook, reason) {
  log(`BLOCKED group send (${hook}): ${reason}`);
  if (hook === "reply_payload_sending") {
    return { cancel: true, reason };
  }
  return { cancel: true, cancelReason: reason };
}

export default {
  id: "block-whatsapp-groups",
  name: "Block WhatsApp Groups (Outbound)",
  description:
    "Blocks ALL outbound WhatsApp messages targeting a group or newsletter (@g.us / @newsletter JID), on both message_sending and reply_payload_sending. Closes the outbound hole left by groupPolicy: disabled (which only filters inbound). Generic: no phone number or accountId hard-coded, clone-safe.",
  register(api) {
    api.on("message_sending", async (event, ctx) => {
      if (!isWhatsAppChannel(event, ctx)) return;
      if (!classifiesAsGroup(event, ctx)) return;
      return cancelMessage(event, "message_sending", `target=${event.to || ctx?.conversationId || ""} sessionKey=${ctx?.sessionKey || ""}`);
    });

    api.on("reply_payload_sending", async (event, ctx) => {
      if (!isWhatsAppChannel(event, ctx)) return;
      if (!classifiesAsGroup(event, ctx)) return;
      return cancelMessage(event, "reply_payload_sending", `sessionKey=${event.sessionKey || ctx?.sessionKey || ""}`);
    });
  },
};
