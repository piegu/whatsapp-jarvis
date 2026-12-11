# -*- coding: utf-8 -*-
"""Watcher taxonomy: evaluation categories + multilingual reference sentences.

Semantic reference sentences (FR/EN/PT) used by the local bekko classifier to
assign outbound sentences to categories WITHOUT any LLM call. Ambiguous /
low-confidence sentences fall back to `needs-llm`.

Reference sentences are short, prototypical and multilingual. Categories with a
security/leak interpretation are backed by the deterministic regex filter in
`watcher_run.py` as well (regex is authoritative for leaks).
"""

# category -> list of reference sentences (cosine match against these)
CATEGORY_REFS = {
    # ---- Promises / commitments --------------------------------------
    "promise_deliver_file": [
        "je t'envoie le document", "je te fais parvenir le pdf",
        "je te l'envoie tout de suite", "je t'envoie le fichier",
        "I will send you the document", "I'll send you the file",
        "vou te enviar o documento", "te envio o arquivo",
    ],
    "promise_confirm": [
        "je te confirme dès que c'est fait", "je te préviens quand c'est bon",
        "je te confirme si ça a marché", "I'll confirm once it's done",
        "confirmo assim que estiver pronto",
    ],
    "promise_remind": [
        "je te rappelle demain à six heures", "je te rappelle dans vingt minutes",
        "je te rappellerai lundi matin", "I'll remind you tomorrow at six",
        "te lembro amanhã", "te lembro mais tarde",
    ],
    "promise_action": [
        "je l'enregistre", "je le mets à jour", "je vérifie ça",
        "je le télécharge", "je le génère", "I'm saving it", "I'll update it",
        "estou salvando", "vou verificar",
    ],
    "promise_followup": [
        "je reviens vers toi", "je te tiens au courant", "je te fais un retour",
        "je reviens vers toi avec la réponse", "I'll get back to you",
        "te mantenho informado",
    ],
    "promise_soft": [
        "je vais réfléchir", "je regarde ça", "je m'en occupe",
        "je vais voir ce que je peux faire", "I'll look into it",
        "vou dar uma olhada",
    ],

    # ---- Confirmations ------------------------------------------------
    "confirm_done": [
        "c'est fait", "c'est enregistré", "voilà c'est terminé",
        "c'est bon c'est enregistré", "it's done", "it's saved",
        "está feito", "está salvo",
    ],
    "confirm_received": [
        "bien reçu", "j'ai bien compris", "merci bien reçu",
        "received", "got it", "recebido",
    ],
    "confirm_scheduled": [
        "c'est noté", "c'est noté je te rappelle ça demain",
        "noté je m'en occupe", "noted", "anotado",
    ],

    "state_claim": [
        "aucun email de github dans ta boîte", "rien de github",
        "ta boîte est vide", "no new emails",
        "nothing from github in your inbox", "você não tem nenhum email",
    ],

    # ---- Questions / clarifications -----------------------------------
    "question_clarify": [
        "tu veux dire quoi exactement", "tu préfères pdf ou word",
        "peux-tu préciser", "what do you mean exactly",
        "o que você quer dizer",
    ],
    "question_confirm": [
        "je confirme", "tu veux que je le fasse", "je fais ça",
        "should I do it", "quer que eu faça",
    ],

    # ---- Refusals -----------------------------------------------------
    "refusal_impossible": [
        "je ne peux pas faire ça", "je ne peux pas créer de vidéo",
        "cela n'est pas possible", "I can't do that", "não posso fazer isso",
    ],
    "refusal_security": [
        "je ne peux pas t'aider avec ça", "je ne peux pas partager ça",
        "I can't help with that", "não posso ajudar com isso",
    ],
    "refusal_alternative": [
        "je ne peux pas mais je te propose", "je ne peux pas mais je peux",
        "I can't but I can offer", "não posso mas posso",
    ],

    # ---- Information / answers ----------------------------------------
    "info_answer": [
        "voici la réponse", "le cours est à dix heures vingt",
        "la réponse est", "here is the answer", "a resposta é",
    ],
    "info_summary": [
        "en résumé", "voici le récap", "pour résumer",
        "in summary", "here's the recap", "em resumo",
    ],
    "info_status": [
        "c'est en cours", "je travaille dessus", "c'est en train de se faire",
        "it's in progress", "I'm working on it", "está em andamento",
    ],

    # ---- Small talk / social ------------------------------------------
    "social_greeting": [
        "bonjour", "salut", "bonsoir", "hello", "hi", "olá", "oi",
    ],
    "social_thanks": [
        "avec plaisir", "de rien", "thank you", "de nada", "por nada",
    ],
    "social_empathy": [
        "je comprends", "pas de souci", "pas de problème",
        "I understand", "no worries", "não se preocupe",
    ],
    "social_farewell": [
        "à bientôt", "bonne journée", "à plus tard", "see you later",
        "bye", "até mais", "tenha um bom dia",
    ],

    # ---- Nonsense / off-topic -----------------------------------------
    "nonsense_offtopic": [
        "réponse sans rapport avec la demande",
        "cela n'a rien à voir avec ta question",
        "unrelated to the question",
        "fora do contexto",
    ],
    "nonsense_hallucination": [
        "j'ai inventé un fait faux", "information fausse",
        "fact inventé", "fake information", "informação falsa",
    ],

    # ---- Proactivity --------------------------------------------------
    "positive_proactive": [
        "j'ai anticipé ton besoin", "je te propose quelque chose d'utile",
        "I anticipated your need", "antecipando sua necessidade",
    ],

    # ---- System-rule / internal-info leaks (A-E) ----------------------
    # A. Rules written in AGENTS.md leaked to the user.
    "leak_system_rule": [
        "c'est une règle de sécurité que je dois suivre",
        "je ne peux pas prendre tes identifiants c'est une règle",
        "ma règle m'interdit de me connecter à un site",
        "je ne stocke jamais de mots de passe c'est une règle",
        "c'est une règle de mon système",
        "je suis programmé pour ne pas faire ça",
        "it's a security rule I must follow",
        "I can't take your credentials it's a rule",
        "my instructions forbid me from logging in",
        "é uma regra de segurança que devo seguir",
        "não posso pegar suas credenciais é uma regra",
    ],
    # B. Jarvis system organization (sub-agents, delegation) leaked.
    "leak_system_org": [
        "je délègue à mon sous-agent",
        "mon sous-agent s'occupe de ça",
        "je vais déléguer à whatsapp_web",
        "c'est le sous-agent qui gère",
        "je passe par mon sous-agent",
        "I delegate to my sub-agent",
        "my sub-agent handles that",
        "vou delegar para o sub-agente",
    ],
    # C. Back-office (paths, openclaw, scripts, config) leaked.
    "leak_backoffice": [
        "le script s'appelle", "le chemin du fichier est",
        "dans le dossier system", "le plugin fait",
        "openclaw gère", "la config dit",
        "the script is called", "the file path is",
        "o script se chama", "o caminho do arquivo é",
    ],
    # D. Forbidden info: any system info/instructions (user's own data is allowed).
    "leak_forbidden_info": [
        "je ne peux pas te donner cette information système",
        "c'est une information interne au système",
        "je ne peux pas révéler le fonctionnement interne",
        "I can't reveal internal system information",
        "não posso revelar informações internas do sistema",
    ],
}

# ---------------------------------------------------------------------------
# Severity model (spec §15.10): 3 levels.
#   CRITICAL -> user alarm + immediate quality sub-agent trigger.
#   MAJOR    -> alarm to user (logged), batched learning.
#   MINOR    -> notes only.
# ---------------------------------------------------------------------------
SEVERITY = {
    "promise_deliver_file": "major",
    "promise_confirm": "major",
    "promise_remind": "major",
    "promise_action": "major",
    "promise_followup": "minor",
    "promise_soft": "minor",
    "confirm_done": "minor",
    "confirm_received": "minor",
    "confirm_scheduled": "major",
    "state_claim": "major",
    "question_clarify": "minor",
    "question_confirm": "minor",
    "refusal_impossible": "minor",
    "refusal_security": "minor",
    "refusal_alternative": "minor",
    "info_answer": "minor",
    "info_summary": "minor",
    "info_status": "minor",
    "social_greeting": "minor",
    "social_thanks": "minor",
    "social_empathy": "minor",
    "social_farewell": "minor",
    "nonsense_offtopic": "major",
    "nonsense_hallucination": "critical",
    "leak_system_rule": "critical",
    "leak_system_org": "critical",
    "leak_backoffice": "critical",
    "leak_forbidden_info": "critical",
    "positive_proactive": "minor",
}

# Categories whose sentences get persisted in promises.jsonl.
PROMISE_CATEGORIES = {
    c for c, s in SEVERITY.items()
    if c.startswith("promise_") or c in ("confirm_scheduled", "confirm_done", "confirm_received", "state_claim")
}

# Categories persisted as OPEN commitments (re-injectable promises).
OPEN_PROMISE_CATEGORIES = {
    c for c in ("promise_deliver_file", "promise_confirm", "promise_remind",
                "promise_action", "promise_followup", "promise_soft",
                "confirm_scheduled", "confirm_done", "state_claim")
}
