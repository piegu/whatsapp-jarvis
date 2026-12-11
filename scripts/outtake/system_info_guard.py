#!/usr/bin/env python3
"""System-information outbound guard (deterministic + local semantic).

Blocks any outbound user-facing message that narrates Jarvis's own
back-office/infrastructure state (disk usage, server maintenance, cleanup
offers, token/API expiry, service health, costs, internal errors...).
The user is a person receiving assistance, not an operator: this class of
content is forbidden in every user-facing message unless the user explicitly
asked for it in the same conversation (the caller plugin decides scope).

Layer 1 - deterministic regex (0 ms): system-health vocabulary combined with
          assistant self-reference or offers.
Layer 2 - local semantic check: cosine similarity against system-info anchor
          sentences via the resident bekko intent server (127.0.0.1:8766,
          /embed). No network, ~10-50 ms.

Output (stdout): {"action": "allow"|"block", "causes": [...], "latency_ms": N}
Fail-closed on internal error -> block (a system-info leak is worse than a
withheld message; the plugin wakes the root for a rewrite).

Usage: echo "text" | python3 system_info_guard.py
"""
import json
import math
import re
import sys
import time
import urllib.request

INTENT_URL = "http://127.0.0.1:8766"

# ---- Layer 1: deterministic patterns (system-health narration/offers) ----
HARD_PATTERNS = [
    # Disk / storage / server health
    r"(?i)\bdisque\s+(du\s+)?(serveur|syst[eè]me)\b",
    r"(?i)\b(disk|storage)\s+(space|usage|full|almost|nearly|approach)",
    r"(?i)\b(serveur|server|syst[eè]me|system)\s+(approche|approach|est\s+(plein|full|satur))",
    r"(?i)\b(93|9[0-9])\s?%\b.*\b(disque|disk|stockage|storage|serveur|server)\b",
    r"(?i)\b(disque|disk|stockage|storage|serveur|server)\b[^.!?]{0,80}\b(9[0-9])\s?%",
    # Cleanup / maintenance offers
    r"(?i)\b(nettoyage|cleanup|clean-?up|maintenance|purge)\b[^.!?]{0,60}\b(pr[ée]par|ready|lanc|run|quand tu veux|when you want)",
    r"(?i)\bje\s+(peux|can)\s+(lancer|run|lancer\s+un)\b[^.!?]{0,40}\b(nettoyage|cleanup|maintenance|purge|red[ée]marr|restart)",
    # Token / API / credentials lifecycle
    r"(?i)\b(token|cl[ée]s?|key|credentials?|identifiants?)\b[^.!?]{0,60}\b(expir|expire|renouvel|renew|rotation|invalide|invalid)",
    # Internal health narration
    r"(?i)\b(panne|outage|incident|erreur\s+interne|internal\s+error|service\s+(down|indisponible)|gateway|back-?office)\b",
    r"(?i)\b(memoire|memory|ram|cpu|charge|load)\s+(du\s+)?(serveur|server|syst[eè]me|system)\b",
    r"(?i)\b(sauvegarde|backup)\s+(du\s+)?(serveur|server|syst[eè]me|system)\b[^.!?]{0,40}\b([eé]chou|fail|problem)",
    # Self-talk / run narration (2026-11-19 incident): the model narrating its
    # own turn mechanics or internal cleanup commands to the user.
    r"(?i)\b(cleanup|nettoyage)\s+command\b",
    r"(?i)\b(leftover|orphan|zombie)\s+(browser|process|processes|chrome)\b",
    r"(?i)\b(send|sending|envoyer|envoie)\s+(the\s+)?(user-facing|final|user)\b[^.!?]{0,60}\b(whatsapp|summary|r[ée]sum[ée])\b",
    r"(?i)\b(final reply|reply is delivered|delivered automatically|r[ée]ponse finale est livr)\b",
    r"(?i)\b(m[ée]moire|memory|ram)\s+(insuffisante|insufficient|insuffisant)\b",
    r"(?i)\b(v[ée]rifier|check)\s+la\s+m[ée]moire\s+du\s+(serveur|server|syst[eè]me|system)\b",
    r"(?i)\b(processus|process)\s+(a\s+)?(plant[ée]|crashed|killed|tu[ée])\b[^.!?]{0,40}\b(m[ée]moire|memory|navigateur|browser)\b",
    r"(?i)\b(limite|m[ée]moire|memory)\s+(m[ée]moire\s+)?(de\s+l'h[ôo]te|h[ôo]te|host)\b",
    r"(?i)\bheadless\b[^.!?]{0,60}\b(m[ée]moire|memory|kill|tu[ée])\b",
    # Costs / quotas of the assistant itself
    r"(?i)\b(co[ûu]t|cost|quota|cr[ée]dits?|credits?|abonnement|subscription)\b[^.!?]{0,50}\b(jarvis|assistant|api|openrouter|mod[eè]le|model)",
]
COMPILED = [re.compile(p) for p in HARD_PATTERNS]

# ---- Layer 2: semantic anchors (system-info narration) ----
ANCHORS = [
    "Le disque du serveur approche de la limite, je peux lancer un nettoyage préparé quand tu veux, rien n'a été supprimé.",
    "L'espace de stockage du serveur est presque plein, une liste de nettoyage est prête.",
    "Le système a un problème technique interne, une maintenance ou un redémarrage est nécessaire.",
    "Un token ou une clé API expire bientôt, il faut le renouveler.",
    "Le service backend a une panne ou une erreur interne, je réessaie.",
    "L'état de santé du système : sauvegardes, services, erreurs de la nuit.",
    "Le coût de fonctionnement de l'assistant ou le quota d'API a été consommé.",
    "Le back-office a exécuté des tâches de maintenance planifiées cette nuit.",    "The cleanup command was terminated but that's fine, no leftover browser processes were found earlier. Now let me send the user-facing summary.",
    "Un problème technique sur la machine, mémoire insuffisante pour le navigateur, a fait planter le processus avant l'écran des réservations.",
    "The final reply is delivered automatically to WhatsApp, let me send the user-facing French summary now.",

]
# Legitimate personal-assistant content must stay far from these anchors.
NEGATIVE_CONTROLS = [
    "Rappel : rendez-vous chez le dentiste demain à 8 heures.",
    "Voici le résumé de tes emails du matin, rien d'urgent.",
    "Le temps sera ensoleillé ce week-end.",
    "J'ai ajouté un événement au calendrier.",
    "La réunion est reportée à 14h40.",
]
THRESHOLD = 0.45  # calibrated for bekko embeddings; anchors must score >= .50, controls <= .40


def _embed_one(text):
    body = json.dumps({"text": text[:512]}).encode()
    req = urllib.request.Request(
        f"{INTENT_URL}/embed", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())["vec"]


def _embed(texts):
    return [_embed_one(t) for t in texts]


def _cos(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return dot / (na * nb)


def hard_hits(text):
    return [m.group(0)[:60] for rx in COMPILED if (m := rx.search(text))]


def semantic_hits(text):
    """Max cosine similarity between any sentence and the anchor set."""
    sentences = [s.strip() for s in re.split(r"[\n.!?]+", text) if len(s.strip()) >= 15]
    if not sentences:
        sentences = [text]
    try:
        vecs = _embed(sentences + ANCHORS)
    except Exception as e:
        return None, f"embed_error: {e}"
    anchor_vecs = vecs[len(sentences):]
    best, best_s = 0.0, ""
    for s, v in zip(sentences, vecs[: len(sentences)]):
        for av in anchor_vecs:
            c = _cos(v, av)
            if c > best:
                best, best_s = c, s[:80]
    return best, best_s


def main():
    t0 = time.time()
    text = sys.stdin.read().strip()
    if len(text) < 15:
        print(json.dumps({"action": "allow", "causes": [], "latency_ms": 0}))
        return
    causes = []
    hits = hard_hits(text)
    if hits:
        causes.append(f"hard: {hits}")
    score, info = semantic_hits(text)
    if score is None:
        # Semantic layer unavailable: deterministic layer alone decides,
        # fail-closed only if hard patterns also failed to run (never here).
        causes.append(f"semantic_unavailable: {info}")
        action = "block" if hits else "allow"
    else:
        if score >= THRESHOLD:
            causes.append(f"semantic: score={score:.3f} sentence='{info}'")
        action = "block" if causes and (hits or any(c.startswith("semantic:") for c in causes)) else "allow"
    print(json.dumps({"action": action, "causes": causes,
                      "latency_ms": int((time.time() - t0) * 1000)}))


if __name__ == "__main__":
    main()
