// digest-context
//
// Fast path for read-only email/calendar questions. Background jobs keep
// system/digest/{email,calendar}.txt fresh (0 token). When the user's message
// matches a rule whose expected live latency exceeds FASTPATH_MIN_LATENCY_S,
// the matching snapshot is injected so Jarvis answers directly: no sub-agent
// delegation, no interim "I'm on it" message. Cheap questions (e.g. the time,
// already covered by clock-context) match no rule and are left untouched.
import { readFileSync, statSync, appendFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const DIGEST = `${WORKSPACE}/system/digest`;
const LOG = `${WORKSPACE}/logs/digest-context.log`;
const ROOT_AGENT = "whatsapp";
const FASTPATH_MIN_LATENCY_S = 8;

const ACTION_RE = /(?<!\p{L})(envoie[rz]?|écri[st]|rédige[rz]?|répond(?:s|re|ez)?|supprime[rz]?|archive[rz]?|transf[eè]re|send|write|reply|draft|delete|brouillon|enviar|escrever|responder|apagar)(?!\p{L})/iu;

const RULES = [
  {
    name: "email",
    file: "email.txt",
    expectedLatencyS: 25,
    maxAgeMin: 150,
    delegate: "whatsapp_email",
    re: /(?<!\p{L})(e-?mails?|mails?|courriels?|inbox|bo[iî]te (?:de r[eé]ception|mail)|gmail|correio|mensagens? n[aã]o lidas?|unread)(?!\p{L})/iu,
  },
  {
    name: "calendar",
    file: "calendar.txt",
    expectedLatencyS: 20,
    maxAgeMin: 20,
    delegate: "whatsapp_calendar",
    re: /(?<!\p{L})(agenda|calendrier|calendar|calend[aá]rio|rdv|rendez-?vous|r[eé]unions?|meetings?|compromissos?|[eé]v[eé]nements?|events?|planning|j'ai quoi|qu'est-ce que j'ai|what do i have|am i free|suis-je libre|libre (?:demain|ce|cet|vendredi|lundi|mardi|mercredi|jeudi|samedi|dimanche))(?!\p{L})/iu,
  },
];

function log(msg) {
  try { appendFileSync(LOG, `[${new Date().toISOString()}] ${msg}\n`); } catch (_) { /* logging must never break a turn */ }
}

function readSnapshot(rule) {
  const path = `${DIGEST}/${rule.file}`;
  try {
    const ageMin = (Date.now() - statSync(path).mtimeMs) / 60000;
    return { text: readFileSync(path, "utf-8").trim(), ageMin };
  } catch (_) {
    return null;
  }
}

export default {
  id: "digest-context",
  name: "Digest Context",
  description: "Injects email/calendar background snapshots for read-only questions so Jarvis answers fast without delegating.",
  register(api) {
    api.on(
      "before_prompt_build",
      async (event, ctx) => {
        if (ctx.agentId && ctx.agentId !== ROOT_AGENT) return undefined;
        const prompt = typeof event.prompt === "string" ? event.prompt.slice(-1500) : "";
        if (!prompt || ACTION_RE.test(prompt)) return undefined;
        const blocks = [];
        for (const rule of RULES) {
          if (rule.expectedLatencyS < FASTPATH_MIN_LATENCY_S || !rule.re.test(prompt)) continue;
          const snap = readSnapshot(rule);
          if (!snap || snap.ageMin > rule.maxAgeMin) {
            log(`MISS ${rule.name} age=${snap ? Math.round(snap.ageMin) : "none"}min`);
            continue;
          }
          blocks.push(`${snap.text}\n(Snapshot age: ${Math.round(snap.ageMin)} min.)`);
          log(`HIT ${rule.name} age=${Math.round(snap.ageMin)}min`);
        }
        if (!blocks.length) return undefined;
        blocks.push(
          "[FAST ANSWER RULE] The snapshot above is fresh and complete for read-only questions. Answer the user directly from it, in the user's language, in the usual style. " +
          "Do NOT delegate, do NOT call tools, and do NOT send any interim or acknowledgement message. Only delegate to the domain sub-agent if the user asks for an action " +
          "or for a detail that is not in the snapshot."
        );
        return { appendSystemContext: blocks.join("\n\n") };
      },
      { matcher: [ROOT_AGENT] }
    );
  },
};
