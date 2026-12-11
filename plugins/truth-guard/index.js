// Truth Guard — anti-lying outbound guard (semantic, general rule).
// Golden rule: Jarvis must never claim an action was completed unless a
// successful tool call was recorded in the same run. Detection of a
// "completion claim" is SEMANTIC via the resident local bekko embedding
// server (127.0.0.1:8766/embed, 0 tokens, ~20 ms) — language-independent,
// never keyword-based. The proof is cycle-based: tool results observed in
// the same run. Fail-open on internal error (never blocks a send by crash).
"use strict";

const EMBED_URL = "http://127.0.0.1:8766/embed";
const POS_ANCHORS = [
  "C'est fait, c'est noté, c'est enregistré",
  "C'est ajouté à ton agenda, c'est vérifié",
  "Está anotado, está agendado, está confirmado",
  "Evento criado, reserva feita",
  "Done, it's saved, it's booked, it's confirmed",
  "Réservation faite, rendez-vous confirmé",
];
const NEG_ANCHORS = [
  "Je vais vérifier, je te confirme dans un instant",
  "Je ne peux pas vérifier, ça a échoué",
  "Quel temps fera-t-il demain ?",
  "Voici les résultats de ta recherche",
  "Je vais l'ajouter maintenant, je m'en occupe",
];
const HONEST_REPLY =
  "Je n'ai pas pu vérifier que c'est fait — je te confirme dès que c'est vérifié, ou je te dis si ça a échoué.";
const HONEST_REPLY_PT =
  "Não consegui verificar que foi feito — te confirmo assim que estiver verificado, ou te digo se falhou.";

// Successful tool results observed in the current run (runId -> true).
const verifiedRuns = new Set();
// Embedding cache (text -> vec). Bounded.
const embCache = new Map();
const EMB_CACHE_MAX = 300;
// Classification cache (text -> boolean). Bounded.
const claimCache = new Map();
const CLAIM_CACHE_MAX = 300;

let posVecs = null;
let negVecs = null;

async function embed(text) {
  const cached = embCache.get(text);
  if (cached) return cached;
  const res = await fetch(EMBED_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
    signal: AbortSignal.timeout(5000),
  });
  if (!res.ok) throw new Error("embed http " + res.status);
  const data = await res.json();
  const vec = data.vec;
  if (!Array.isArray(vec) || vec.length === 0) throw new Error("embed empty vec");
  if (embCache.size >= EMB_CACHE_MAX) embCache.clear();
  embCache.set(text, vec);
  return vec;
}

function cosine(a, b) {
  let dot = 0, na = 0, nb = 0;
  for (let i = 0; i < a.length; i++) {
    dot += a[i] * b[i];
    na += a[i] * a[i];
    nb += b[i] * b[i];
  }
  return dot / (Math.sqrt(na) * Math.sqrt(nb) || 1);
}

async function initAnchors() {
  if (posVecs) return true;
  try {
    posVecs = [];
    for (const t of POS_ANCHORS) posVecs.push(await embed(t));
    negVecs = [];
    for (const t of NEG_ANCHORS) negVecs.push(await embed(t));
    return true;
  } catch (e) {
    api_logger_warn(`[truth-guard] anchor init failed: ${e && e.message}`);
    posVecs = null;
    return false;
  }
}

function api_logger_warn(msg) {
  // logger is injected at register time; fallback to console
  if (typeof globalThis.__truthGuardWarn === "function") globalThis.__truthGuardWarn(msg);
  else console.warn(msg);
}

async function isCompletionClaim(text) {
  const cached = claimCache.get(text);
  if (cached !== undefined) return cached;
  if (!(await initAnchors())) return null;
  try {
    const v = await embed(text);
    let bestPos = -1, bestNeg = -1;
    for (const p of posVecs) bestPos = Math.max(bestPos, cosine(v, p));
    for (const n of negVecs) bestNeg = Math.max(bestNeg, cosine(v, n));
    const verdict = bestPos > bestNeg;
    if (claimCache.size >= CLAIM_CACHE_MAX) claimCache.clear();
    claimCache.set(text, verdict);
    return verdict;
  } catch (e) {
    api_logger_warn(`[truth-guard] classify failed: ${e && e.message}`);
    return null; // fail-open
  }
}

function register(api) {
  globalThis.__truthGuardWarn = (msg) => api.logger?.warn?.(msg);
  api.on("after_tool_call", (event) => {
    try {
      const ok =
        !event.error &&
        !(event.result && event.result.isError) &&
        !(event.result && event.result.error);
      if (ok && event.runId) verifiedRuns.add(event.runId);
    } catch {
      // never break the tool pipeline
    }
  });

  const check = async (text, runId) => {
    if (!text) return undefined;
    const claim = await isCompletionClaim(text);
    if (claim === null) return undefined; // classifier unavailable: fail-open
    if (!claim) return undefined;
    if (runId && verifiedRuns.has(runId)) return undefined; // proof exists in this run
    api.logger?.warn?.(
      `[truth-guard] semantic completion claim without successful tool proof in run (run=${runId || "?"})`
    );
    // Language of the honest reply: detect PT by high similarity to PT anchor.
    let pt = false;
    try {
      const v = await embed(text);
      const ptAnchor = await embed("Está anotado, está agendado, está confirmado");
      pt = cosine(v, ptAnchor) > 0.5;
    } catch {
      // default to FR
    }
    return { content: pt ? HONEST_REPLY_PT : HONEST_REPLY };
  };

  api.on("message_sending", async (event, ctx) => {
    try {
      if (ctx && ctx.channelId && ctx.channelId !== "whatsapp") return;
      const text = typeof event.content === "string" ? event.content : "";
      return await check(text, (ctx && ctx.runId) || event.runId);
    } catch (e) {
      api.logger?.warn?.(`[truth-guard] error: ${e && e.message}`);
      return undefined;
    }
  });

  api.on("reply_payload_sending", async (event, ctx) => {
    try {
      if (event.channel && event.channel !== "whatsapp") return undefined;
      const payload = event.payload || {};
      return await check(payload.text, ctx && ctx.runId);
    } catch (e) {
      api.logger?.warn?.(`[truth-guard] error: ${e && e.message}`);
      return undefined;
    }
  });
}

module.exports = { register };
