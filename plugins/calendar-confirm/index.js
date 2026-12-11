import { execFile } from "node:child_process";
import { appendFileSync, mkdirSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/logs/calendar-confirm.log`;
const STATE_FILE = `${WORKSPACE}/logs/calendar-confirm-state.json`;
const PYTHON = `${WORKSPACE}/.venv/bin/python3`;
const RESOLVE_LANG = `${WORKSPACE}/scripts/lib/resolve_user_language.py`;

// ---------------------------------------------------------------------------
// calendar-confirm
//
// Problem (2026-09-25): when Jarvis creates a Google Calendar event via the
// google-workspace MCP `create-event` tool, the LLM's confirmation reply is
// sometimes SUPPRESSED by OpenClaw (turnTainted=true because the MCP result
// comes from the network + senderIsOwner=false). The user then sees no
// confirmation even though the event WAS created.
//
// Fix: this plugin listens to `after_tool_call` for a SUCCESSFUL
// `google-workspace__create-event` and sends a dedicated WhatsApp confirmation
// directly via `openclaw message send`. This is independent of the (possibly
// suppressed) LLM reply, so the user always gets a confirmation.
//
// Idempotence: a state file records the created event id so the confirmation
// is sent exactly once per event, even if the hook fires multiple times.
// ---------------------------------------------------------------------------

// The google-workspace MCP `create-event` result is a JSON object whose text
// lives in content[0].text (e.g. "Event created: <summary> (<eventId>)"). It
// used to be a plain string; the regex below now runs on the extracted text.
const CREATED_RE = /Event created:\s*(.+)\s*\(([^)]+)\)$/;

function extractResultText(result) {
  if (typeof result === "string") return result;
  if (result && typeof result === "object") {
    // content: [{ type: "text", text: "..." }]
    if (Array.isArray(result.content)) {
      const t = result.content.find((c) => c && c.type === "text" && typeof c.text === "string");
      if (t) return t.text;
    }
    // fallback: any string field
    if (typeof result.text === "string") return result.text;
  }
  return JSON.stringify(result ?? "");
}

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    mkdirSync(dirname(LOG_FILE), { recursive: true });
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function e164FromSessionKey(sessionKey) {
  if (typeof sessionKey !== "string") return "";
  const m = sessionKey.match(/(?:direct|dm|chat):([+\d][\d\s()-]*)$/i);
  return m ? m[1].replace(/[\s()-]/g, "") : "";
}

function readState() {
  try {
    if (existsSync(STATE_FILE)) {
      return JSON.parse(readFileSync(STATE_FILE, "utf8"));
    }
  } catch (_) {}
  return { sentEventIds: [] };
}

function writeState(state) {
  try {
    mkdirSync(dirname(STATE_FILE), { recursive: true });
    writeFileSync(STATE_FILE, JSON.stringify(state, null, 2));
  } catch (e) {
    log(`state write failed: ${e.message}`);
  }
}

function alreadySent(state, eventId) {
  return Array.isArray(state.sentEventIds) && state.sentEventIds.includes(eventId);
}

function markSent(state, eventId) {
  if (!Array.isArray(state.sentEventIds)) state.sentEventIds = [];
  state.sentEventIds.push(eventId);
  // Keep the list bounded (last 500) to avoid unbounded growth.
  if (state.sentEventIds.length > 500) {
    state.sentEventIds = state.sentEventIds.slice(-500);
  }
  writeState(state);
}

function resolveReplyLanguage() {
  return new Promise((resolvePromise) => {
    execFile(PYTHON, [RESOLVE_LANG], { timeout: 10000, maxBuffer: 64 * 1024 }, (err, stdout) => {
      if (err) {
        resolvePromise("en");
        return;
      }
      try {
        const parsed = JSON.parse(stdout);
        resolvePromise(parsed.reply_language || "en");
      } catch (_) {
        resolvePromise("fr");
      }
    });
  });
}

// Localized confirmation texts (2026-11-14): same 12 languages as
// resolve_user_language.py, fallback en (system default).
const CONFIRM_TEXTS = {
  fr: (s) => `C'est fait : "${s}" est maintenant dans ton agenda Google.`,
  en: (s) => `Done: "${s}" is now in your Google Calendar.`,
  pt: (s) => `Pronto: "${s}" está agora na sua agenda Google.`,
  es: (s) => `Hecho: "${s}" ya está en tu calendario de Google.`,
  de: (s) => `Erledigt: "${s}" ist jetzt in deinem Google-Kalender.`,
  it: (s) => `Fatto: "${s}" è ora nel tuo calendario Google.`,
  nl: (s) => `Klaar: "${s}" staat nu in je Google Agenda.`,
  ja: (s) => `完了：「${s}」をGoogleカレンダーに追加しました。`,
  zh: (s) => `已完成：“${s}”已添加到你的 Google 日历。`,
  ar: (s) => `تم: "${s}" أصبح الآن في تقويم Google الخاص بك.`,
  ko: (s) => `완료: "${s}"이(가) Google 캘린더에 추가되었습니다.`,
  ru: (s) => `Готово: «${s}» теперь в вашем Google Календаре.`,
};

function confirmationText(lang, summary) {
  const l = (lang || "en").toLowerCase().split("-")[0];
  const make = CONFIRM_TEXTS[l] || CONFIRM_TEXTS.en;
  return make(summary);
}

function sendConfirmation(target, message) {
  return new Promise((resolvePromise) => {
    execFile(
      "openclaw",
      ["message", "send", "--channel", "whatsapp", "--target", target, "-m", message],
      { timeout: 30000 },
      (err, stdout) => {
        if (err) {
          log(`send error to ${target}: ${err.message}`);
          resolvePromise(false);
          return;
        }
        log(`sent to ${target}: ${String(stdout).trim().slice(0, 120)}`);
        resolvePromise(true);
      }
    );
  });
}

export default {
  id: "calendar-confirm",
  name: "Calendar Confirm",
  description:
    "Sends a dedicated WhatsApp confirmation when a Google Calendar event is created (google-workspace create-event), independent of the possibly-suppressed LLM reply.",
  register(api) {
    api.on(
      "after_tool_call",
      async (event, ctx) => {
        const toolName = event.toolName;
        if (toolName !== "google-workspace__create-event") {
          return;
        }
        // Only act on success.
        if (event.error) {
          log(`create-event failed: ${event.error}`);
          return;
        }
        const resultText = extractResultText(event.result);
        const m = CREATED_RE.exec(resultText);
        if (!m) {
          log(`create-event result not recognized: ${resultText.slice(0, 200)}`);
          return;
        }
        const summary = m[1].trim();
        const eventId = m[2].trim();

        // Idempotence: send once per event id.
        const state = readState();
        if (alreadySent(state, eventId)) {
          log(`already confirmed event ${eventId}, skipping`);
          return;
        }

        const target = e164FromSessionKey(ctx?.sessionKey);
        if (!target) {
          log(`no E.164 target in sessionKey=${ctx?.sessionKey}; event ${eventId} not confirmed`);
          return;
        }

        const lang = await resolveReplyLanguage();
        const message = confirmationText(lang, summary);
        const ok = await sendConfirmation(target, message);
        if (ok) {
          markSent(readState(), eventId);
        }
      },
      { matcher: ["google-workspace__create-event"] }
    );
  },
};
