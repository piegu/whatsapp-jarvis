#!/usr/bin/env python3
"""Zero-token claim generator for wiki pages (local, no LLM).

Reads a canonical wiki page, extracts structured signals locally (spaCy NER +
regex + document classification via the cached bekko embedding model) and produces
`claims` entries that are written into the page frontmatter so the native
OpenClaw wiki digest (`openclaw wiki compile`) can surface them.

Design rules (from the OpenClaw memory-wiki plugin):
  - Claims are read ONLY from frontmatter `claims:` (see scanWikiPageSummary).
  - Each claim: { text, status, confidence } (compact, one line per claim).
  - Auto-generated claims are marked `status: auto` and given a conservative
    confidence so they never outrank human-written claims in the digest sort.
  - Idempotent: never overwrites existing human claims; only adds missing ones.

Language handling:
  - The page's `## Text Language` field is read (already detected at ingestion,
    no re-detection). The matching spaCy model is loaded:
      fr/pt/es/de -> 4 NER labels (LOC, MISC, ORG, PER) + regex for rich types.
      en/ja/zh    -> 18-22 NER labels (DATE, MONEY, TIME, QUANTITY, ...) + regex.
      other        -> xx_ent_wiki_sm (multilingual fallback, 4 labels) + regex.
  - Regex always runs for structured entities (phone, email, money, dates,
    times, quantities) regardless of language.

Usage:
    python3 generate_claims.py <page.md> [--json]
Output (JSON): { ok, pagePath, added, claims, error }
"""

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    import yaml
except Exception:  # pragma: no cover
    yaml = None

HERE = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# spaCy model selection (language -> model name)
# ---------------------------------------------------------------------------
MODEL_BY_LANG = {
    "fr": "fr_core_news_sm",
    "pt": "pt_core_news_sm",
    "en": "en_core_web_sm",
    "es": "es_core_news_sm",
    "de": "de_core_news_sm",
    "ja": "ja_core_news_sm",
    "zh": "zh_core_web_sm",
}
FALLBACK_MODEL = "xx_ent_wiki_sm"

# Maximum number of claims written per page (prioritized by signal quality).
MAX_CLAIMS = 3

# Last-resort claim so every concrete page ALWAYS carries a compact claims
# block (never zero claims), even when category/regex/NER yield nothing.
FALLBACK_CLAIM_TEXT = "Document category: reference_general"
FALLBACK_CLAIM_CONFIDENCE = 0.5

# Languages whose monolingual _sm model exposes the rich NER label set.
RICH_NER_LANGS = {"en", "ja", "zh"}

# ---------------------------------------------------------------------------
# Document taxonomy (personal + professional), multi-category per page.
# category -> list of multilingual reference sentences for bekko matching.
# ---------------------------------------------------------------------------
CATEGORY_REFS = {
    # ---- Personal: family ---------------------------------------------
    "family_children": ["planning de ma fille", "activité de mon enfant", "école de ma fille", "devoirs de mon enfant", "my daughter's schedule", "atividade da minha filha"],
    "family_partner": ["mon conjoint", "ma femme", "mon mari", "my partner", "meu marido", "minha esposa"],
    "family_extended": ["ma famille", "mes parents", "ma grand-mère", "my family", "minha família"],
    "family_events": ["anniversaire en famille", "fête de famille", "family event", "evento em família"],
    # ---- Personal: school ----------------------------------------------
    "school_schedule": ["emploi du temps", "planning scolaire", "horaire de cours", "school schedule", "horário escolar"],
    "school_homework": ["devoirs", "leçon à apprendre", "poésie à réciter", "homework", "lição de casa"],
    "school_calendar": ["calendrier scolaire", "vacances scolaires", "school calendar", "calendário escolar"],
    "school_contacts": ["professeur", "maîtresse", "école contact", "teacher", "professora"],
    "school_activities": ["activité périscolaire", "activité après l'école", "after school activity", "atividade extracurricular"],
    # ---- Personal: health ----------------------------------------------
    "health_appointments": ["rendez-vous médical", "consultation", "appointment", "consulta médica"],
    "health_medication": ["médicament", "ordonnance", "posologie", "medication", "medicamento"],
    "health_doctors": ["médecin", "dermatologue", "pédiatre", "doctor", "médico"],
    "health_insurance": ["assurance santé", "carte vitale", "health insurance", "plano de saúde"],
    "health_results": ["résultat d'analyse", "examen médical", "test result", "resultado de exame"],
    # ---- Personal: finance ---------------------------------------------
    "finance_bills": ["facture", "note à payer", "bill", "conta a pagar"],
    "finance_taxes": ["impôts", "déclaration fiscale", "taxes", "impostos"],
    "finance_bank": ["banque", "relevé bancaire", "bank", "banco"],
    "finance_insurance": ["assurance", "contrat d'assurance", "insurance", "seguro"],
    "finance_budget": ["budget", "dépenses", "budget", "gastos"],
    # ---- Personal: home ------------------------------------------------
    "home_maintenance": ["réparation", "plombier", "maintenance maison", "home repair", "manutenção"],
    "home_renovation": ["travaux", "rénovation", "renovation", "reforma"],
    "home_cleaning": ["ménage", "nettoyage", "cleaning", "limpeza"],
    "home_appliances": ["électroménager", "machine à laver", "appliance", "eletrodoméstico"],
    # ---- Personal: food ------------------------------------------------
    "food_recipes": ["recette", "ingrédients", "préparation", "recipe", "receita"],
    "food_groceries": ["liste de courses", "courses", "groceries", "compras"],
    "food_restaurants": ["restaurant", "menu", "carte du restaurant", "restaurant", "restaurante"],
    "food_meal_plan": ["plan de repas", "repas de la semaine", "meal plan", "cardápio"],
    # ---- Personal: travel ----------------------------------------------
    "travel_flights": ["vol", "billet d'avion", "flight", "voo"],
    "travel_hotels": ["hôtel", "réservation hôtel", "hotel", "hotel"],
    "travel_itinerary": ["itinéraire", "voyage", "itinerary", "roteiro"],
    "travel_documents": ["passeport", "visa", "passport", "passaporte"],
    # ---- Personal: contacts --------------------------------------------
    "contacts_people": ["contact", "numéro de téléphone", "contact", "contato"],
    "contacts_services": ["petsitter", "nounou", "service", "babysitter", "serviço"],
    "contacts_emergency": ["urgence", "numéro d'urgence", "emergency", "emergência"],
    # ---- Personal: pets ------------------------------------------------
    "pets_care": ["soin de l'animal", "promenade du chien", "pet care", "cuidado do animal"],
    "pets_vet": ["vétérinaire", "vaccin animal", "vet", "veterinário"],
    "pets_food": ["nourriture pour animal", "croquettes", "pet food", "ração"],
    # ---- Personal: leisure ---------------------------------------------
    "leisure_cinema": ["film", "cinéma", "movie", "filme"],
    "leisure_reading": ["livre", "lecture", "roman", "book", "livro"],
    "leisure_music": ["musique", "concert", "music", "música"],
    "leisure_games": ["jeu vidéo", "jeu de société", "game", "jogo"],
    "leisure_outings": ["sortie", "excursion", "outing", "passeio"],
    "leisure_hobbies": ["loisir", "passe-temps", "hobby", "passatempo"],
    # ---- Personal: sport -----------------------------------------------
    "sport_training": ["entraînement", "séance de sport", "training", "treino"],
    "sport_competition": ["compétition", "match", "tournoi", "competition", "competição"],
    "sport_equipment": ["équipement sportif", "chaussures de sport", "sports gear", "equipamento esportivo"],
    "sport_club": ["club de sport", "inscription sport", "sports club", "clube esportivo"],
    # ---- Professional: work --------------------------------------------
    "work_projects": ["projet", "projet en cours", "project", "projeto"],
    "work_meetings": ["réunion", "meeting", "reunião"],
    "work_tasks": ["tâche", "todo", "à faire", "task", "tarefa"],
    "work_clients": ["client", "prestation", "client", "cliente"],
    "work_team": ["équipe", "collègue", "team", "equipe"],
    # ---- Professional: admin -------------------------------------------
    "admin_documents": ["document officiel", "formulaire", "official document", "documento oficial"],
    "admin_forms": ["formulaire à remplir", "dossier", "form", "formulário"],
    "admin_procedures": ["procédure", "démarche", "procedure", "procedimento"],
    # ---- Professional: legal -------------------------------------------
    "legal_contracts": ["contrat", "clause", "contract", "contrato"],
    "legal_compliance": ["conformité", "réglementation", "compliance", "conformidade"],
    "legal_disputes": ["litige", "contentieux", "dispute", "disputa"],
    # ---- Professional: tech --------------------------------------------
    "tech_tools": ["outil", "logiciel", "application", "tool", "ferramenta"],
    "tech_config": ["configuration", "paramètre", "config", "configuração"],
    "tech_automation": ["automatisation", "script", "automation", "automação"],
    "tech_troubleshooting": ["dépannage", "erreur", "bug", "troubleshooting", "solução de problemas"],
    # ---- Reference ------------------------------------------------------
    "reference_general": ["référence", "information générale", "reference", "referência"],
    "reference_encyclopedic": ["encyclopédie", "définition", "encyclopedia", "enciclopédia"],
    "reference_howto": ["tutoriel", "guide", "mode d'emploi", "how to", "tutorial"],
    # ---- Creative -------------------------------------------------------
    "creative_content": ["contenu généré", "texte créatif", "generated content", "conteúdo criativo"],
    "creative_images": ["image", "illustration", "image", "imagem"],
    "creative_writing": ["poème", "histoire", "écriture", "poem", "poema"],
}

# ---------------------------------------------------------------------------
# Regex extractors (structured facts, language-independent)
# ---------------------------------------------------------------------------
REGEX_EXTRACTORS = {
    "phone": re.compile(
        r"(?<!\d)"
        r"(?:\+\d{1,3}[\s.-]?|0\d{1,2}[\s.-]?)?"
        r"(?:\(\d{2,3}\)[\s.-]?)?"
        r"\d{2,4}[\s.-]?\d{2,4}[\s.-]?\d{2,4}"
        r"(?![\d-])"
    ),
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "money": re.compile(r"(?:R\$\s?|€\s?|\$\s?|USD\s?|EUR\s?)?\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?\s?(?:R\$|€|\$|USD|EUR|euros?|reais|dollars?)"),
    "date": re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}\s+(?:janvier|février|mars|avril|mai|juin|juillet|août|septembre|octobre|novembre|décembre|january|february|march|april|may|june|july|august|september|october|november|december|janeiro|fevereiro|março|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)\b", re.IGNORECASE),
    "time": re.compile(r"\b\d{1,2}[hH]\d{2}\b|\b\d{1,2}:\d{2}\b|\b\d{1,2}\s?(?:h|heures?|hours?|horas?)\b"),
    "quantity": re.compile(r"\b\d+(?:[.,]\d+)?\s?(?:kg|g|L|ml|cm|m|km|%|personnes?|people|pessoas?)\b", re.IGNORECASE),
}

# Map regex extractor -> claim text template (in the page's language).
_REGEX_CLAIM_TEMPLATES = {
    "phone": "Contains a phone number: {value}",
    "email": "Contains an email address: {value}",
    "money": "Contains a monetary amount: {value}",
    "date": "Contains a date: {value}",
    "time": "Contains a time: {value}",
    "quantity": "Contains a quantity: {value}",
}

# Words that 4-label monolingual models frequently misfire on as entities.
_LOW_VALUE_WORDS = {
    "mélanger", "préchauffer", "égoutter", "répartir", "enfourner", "facultatif",
    "préparation", "ingrédients", "option", "garniture", "râpé", "verser",
    "ajouter", "mélangez", "préchauffez", "saupoudrer", "détailler", "étaler",
    "cuire", "laisser", "refroidir", "déposer", "tamiser", "fouetter",
    "incorporer", "parsemer", "badigeonner", "découper", "hacher", "émincer",
    "recette", "préparer", "mettre", "retirer", "servir", "déguster",
}

# Generic / markup words that must never become NER claims (page scaffolding,
# headings, section labels, weekday names, etc.). Case-insensitive.
_GENERIC_NER_WORDS = {
    "summary", "sources", "last", "related", "class", "monday", "tuesday",
    "wednesday", "thursday", "friday", "saturday", "sunday", "planning",
    "weekly", "document", "description", "text", "language", "notes", "content",
    "breakdown", "students", "guardians", "level", "group", "room", "teacher",
    "enrollment", "list", "photo", "image", "title", "status", "active",
    "source", "page", "index", "report", "concept", "entity", "synthesis",
    "homework", "schedule", "calendar", "activity", "activities", "school",
    "family", "child", "children", "daughter", "son", "contact", "contacts",
    "recipe", "ingredient", "ingredients", "preparation", "direction",
    "directions", "step", "steps", "time", "date", "day", "week", "month",
    "year", "hour", "hours", "minute", "minutes", "price", "cost", "total",
    "amount", "value", "note", "notes", "info", "information", "details",
    "general", "reference", "example", "section", "part", "item", "items",
    "name", "names", "first", "last", "full", "address", "city", "state",
    "country", "phone", "email", "number", "numbers", "code", "codes",
    "formule", "tarif", "plano", "piloto", "baba", "gatas",
    "calendrier", "calendar", "calendário", "août", "septembre", "octobre",
    "novembre", "décembre", "janvier", "février", "mars", "avril", "mai",
    "juin", "juillet", "january", "february", "march", "april", "june",
    "july", "august", "september", "october", "november", "december",
    "janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
    "agosto", "setembro", "outubro", "novembro", "dezembro",
}

# spaCy NER label -> claim text template (English label, multilingual text).
_NER_CLAIM_TEMPLATES = {
    "PERSON": "Mentions the person: {value}",
    "PER": "Mentions the person: {value}",
    "ORG": "Mentions the organization: {value}",
    "LOC": "Mentions the location: {value}",
    "GPE": "Mentions the place: {value}",
    "FAC": "Mentions the facility: {value}",
    "DATE": "Mentions the date: {value}",
    "TIME": "Mentions the time: {value}",
    "MONEY": "Mentions the amount: {value}",
    "QUANTITY": "Mentions the quantity: {value}",
    "CARDINAL": "Mentions the number: {value}",
    "ORDINAL": "Mentions the ordinal: {value}",
    "PERCENT": "Mentions the percentage: {value}",
    "EVENT": "Mentions the event: {value}",
    "PRODUCT": "Mentions the product: {value}",
    "WORK_OF_ART": "Mentions the work: {value}",
    "LAW": "Mentions the law: {value}",
    "LANGUAGE": "Mentions the language: {value}",
    "NORP": "Mentions the group: {value}",
    "PET_NAME": "Mentions the pet: {value}",
    "PHONE": "Mentions the phone number: {value}",
    "MOVEMENT": "Mentions the movement: {value}",
    "TITLE_AFFIX": "Mentions the title: {value}",
    "MISC": "Mentions the entity: {value}",
}

# spaCy NER labels that are noisy / not useful as claims.
_NOISY_NER = {"CARDINAL", "ORDINAL", "PERCENT", "QUANTITY", "TIME", "DATE", "MONEY"}

# ---------------------------------------------------------------------------
# spaCy model cache
# ---------------------------------------------------------------------------
_NLP_CACHE = {}


def _load_nlp(lang):
    """Load (and cache) the spaCy model for a language."""
    if lang in _NLP_CACHE:
        return _NLP_CACHE[lang]
    model = MODEL_BY_LANG.get(lang, FALLBACK_MODEL)
    try:
        import spacy
        nlp = spacy.load(model)
    except Exception:
        try:
            import spacy
            nlp = spacy.load(FALLBACK_MODEL)
        except Exception:
            nlp = None
    _NLP_CACHE[lang] = nlp
    return nlp


def _extract_text_language(md_text):
    """Read the page's `## Text Language` value (already detected at ingestion)."""
    m = re.search(r"^## Text Language\s*\n\s*([a-z]{2,3})\s*$", md_text, re.MULTILINE)
    if m:
        return m.group(1).strip().lower()
    return ""


def _extract_content(md_text):
    """Extract the meaningful text body (strip frontmatter + managed headings).

    For source pages the real document content lives in the `## Extracted Text`
    fenced block; prefer it. Otherwise fall back to the body minus headings,
    links and images. When a `## Reworked Content` block exists (LLM-refined
    pages), it is preferred over the raw extraction: it is the most usable
    form of the content for claims and semantic search.
    """
    # Strip YAML frontmatter.
    body = re.sub(r"^---\s*\n.*?\n---\s*\n", "", md_text, flags=re.DOTALL)
    # Prefer the `## Reworked Content` block when present (refined pages:
    # the LLM rewrite is the most usable form of the content).
    m = re.search(r"^## Reworked Content\s*\n(.*?)(?=\n## |\Z)", body, re.DOTALL | re.MULTILINE)
    if m and m.group(1).strip():
        return m.group(1).strip()
    # Prefer the `## Extracted Text` fenced block when present.
    m = re.search(r"^## Extracted Text\s*\n```\s*\n(.*?)\n```", body, re.DOTALL | re.MULTILINE)
    if m and m.group(1).strip():
        return m.group(1).strip()
    # Remove fenced code blocks (other fences).
    body = re.sub(r"```.*?```", " ", body, flags=re.DOTALL)
    # Remove markdown links/images.
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", body)
    body = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", body)
    # Remove headings markers.
    body = re.sub(r"^#{1,6}\s*", "", body, flags=re.MULTILINE)
    return body


def _classify_document(text):
    """Classify a document into categories using the cached bekko embedding model.

    Returns a list of (category, score) sorted by score desc, above threshold.
    """
    try:
        sys.path.insert(0, str(HERE.parent / "intake"))
        from intent_detector import _embed
        import numpy as np
    except Exception:
        return []

    # Build reference embeddings (category -> matrix), cached.
    refs = {}
    texts, index = [], []
    for cat, refs_list in CATEGORY_REFS.items():
        for r in refs_list:
            index.append(cat)
            texts.append(r)
    if not texts:
        return []
    embs = _embed(texts)
    for i, cat in enumerate(index):
        refs.setdefault(cat, []).append(embs[i])

    # Embed the document (truncate to a reasonable window).
    doc_text = text[:8000]
    doc_emb = _embed([doc_text])[0]

    results = []
    for cat, rows in refs.items():
        rows = np.vstack(rows)
        sims = doc_emb @ rows.T
        best = float(sims.max())
        if best >= 0.45:
            results.append((cat, round(best, 4)))
    results.sort(key=lambda x: x[1], reverse=True)
    return results[:5]


def _extract_ner(text, lang):
    """Run spaCy NER and return list of (label, value) tuples.

    Filters out noisy spans: multi-line values, over-long spans, and (for the
    4-label monolingual models) spans that are clearly not proper nouns. The
    rich-label models (en/ja/zh) keep their structured labels.
    """
    nlp = _load_nlp(lang)
    if nlp is None:
        return []
    doc = nlp(text[:20000])
    out = []
    for ent in doc.ents:
        label = ent.label_
        value = ent.text.strip()
        if not value:
            continue
        # Skip noisy numeric labels for monolingual models that lack rich NER.
        if label in _NOISY_NER and lang not in RICH_NER_LANGS:
            continue
        # Reject spans with newlines or that are implausibly long.
        if "\n" in value or len(value.split()) > 4:
            continue
        # Reject generic / markup words regardless of language.
        if value.lower() in _GENERIC_NER_WORDS:
            continue
        # Reject spans ending with a dash/em-dash (table/heading artifacts).
        if re.search(r"[\u2013\u2014-]$", value):
            continue
        # Reject spans that are mostly digits (calendar grids, numbers).
        digits = sum(ch.isdigit() for ch in value)
        if digits and digits >= len(value.replace(" ", "")) * 0.5:
            continue
        # For 4-label models, require a capitalized proper-noun-like span.
        if lang not in RICH_NER_LANGS and label in ("LOC", "ORG", "PER", "MISC"):
            words = value.split()
            if not words or not words[0][:1].isupper():
                continue
            # Reject single lowercase verbs/participles that models misfire on.
            if len(words) == 1 and value.lower() in _LOW_VALUE_WORDS:
                continue
        out.append((label, value))
    return out


def _extract_regex(text):
    """Run regex extractors and return list of (kind, value) tuples."""
    out = []
    for kind, pattern in REGEX_EXTRACTORS.items():
        for m in pattern.finditer(text):
            value = m.group(0).strip()
            if not value:
                continue
            # A phone match that is actually a date (e.g. 2026-09-03) is a
            # false positive; skip it.
            if kind == "phone" and REGEX_EXTRACTORS["date"].search(value):
                continue
            # A credible phone number has at least 8 digits; short digit runs
            # (e.g. calendar grids "10 11 12") are false positives.
            if kind == "phone" and sum(c.isdigit() for c in value) < 8:
                continue
            # A year range (e.g. "2026-2027") is not a phone number.
            if kind == "phone" and re.fullmatch(r"\d{4}-\d{4}", value):
                continue
            out.append((kind, value))
    return out


def _dedupe(items):
    """Dedupe (label, value) preserving order, case-insensitive on value."""
    seen = set()
    out = []
    for label, value in items:
        key = (label, value.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append((label, value))
    return out


def generate_claims(md_text, page_id=None, source_id=None):
    """Generate claims for a wiki page. Returns list of claim dicts."""
    lang = _extract_text_language(md_text)
    content = _extract_content(md_text)
    if not content.strip():
        return [{
            "text": FALLBACK_CLAIM_TEXT,
            "status": "auto",
            "confidence": FALLBACK_CLAIM_CONFIDENCE,
        }]

    # 1. Document category (bekko) -> most discriminative signal, keep top 2.
    categories = []
    for cat, score in _classify_document(content):
        categories.append({
            "text": f"Document category: {cat}",
            "status": "auto",
            "confidence": round(min(0.9, 0.5 + score * 0.4), 2),
        })

    # 2. Regex structured facts (dates, phones, emails, money) -> reliable.
    regex_items = _dedupe(_extract_regex(content))
    regex_claims = []
    for kind, value in regex_items:
        template = _REGEX_CLAIM_TEMPLATES.get(kind, "Contains: {value}")
        regex_claims.append({
            "text": template.format(value=value),
            "status": "auto",
            "confidence": 0.9,
        })

    # 3. NER entities (spaCy) -> noisiest, only real proper nouns survive.
    ner_items = _dedupe(_extract_ner(content, lang))
    ner_claims = []
    for label, value in ner_items:
        template = _NER_CLAIM_TEMPLATES.get(label, "Mentions the entity: {value}")
        ner_claims.append({
            "text": template.format(value=value),
            "status": "auto",
            "confidence": 0.7,
        })

    # Prioritized selection, capped at MAX_CLAIMS total.
    # Order: category (1) -> regex (1) -> NER (1). Keeps claims short and
    # high-signal; never more than 3 per page.
    claims = []
    claims.extend(categories[:1])
    claims.extend(regex_claims[:1])
    remaining = MAX_CLAIMS - len(claims)
    if remaining > 0:
        claims.extend(ner_claims[:remaining])

    # Guarantee non-empty claims: every concrete page must carry at least one
    # compact auto claim (the native wiki digest reads claims from frontmatter).
    if not claims:
        claims = [{
            "text": FALLBACK_CLAIM_TEXT,
            "status": "auto",
            "confidence": FALLBACK_CLAIM_CONFIDENCE,
        }]
    return claims


def _merge_claims(existing, generated):
    """Merge generated claims into existing frontmatter claims.

    Human claims (status != 'auto') are always preserved. Auto claims are
    REPLACED by the freshly generated set (so stale/erroneous auto claims from
    an older generator version are dropped). Returns the merged list.
    """
    existing = list(existing or [])
    human = [c for c in existing if c.get("status") != "auto"]
    human_texts = {c.get("text") for c in human}
    merged = list(human)
    for c in generated:
        if c["text"] not in human_texts:
            merged.append(c)
    return merged


def _dump_frontmatter(data):
    """Dump frontmatter dict to YAML, rendering `claims` as one line each.

    Keeps the claims block compact (text/status/confidence on a single line)
    instead of PyYAML's default multi-line expansion, so pages stay readable.
    """
    if not data.get("claims"):
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True).rstrip("\n")
    claims = data["claims"]
    rest = {k: v for k, v in data.items() if k != "claims"}
    lines = []
    if rest:
        lines.append(yaml.safe_dump(rest, sort_keys=False, allow_unicode=True).rstrip("\n"))
    lines.append("claims:")
    for c in claims:
        lines.append("- " + yaml.safe_dump(c, sort_keys=False, allow_unicode=True, default_flow_style=True).strip())
    return "\n".join(lines)


def _write_claims_to_page(page_path, claims):
    """Write claims into the page frontmatter, preserving other fields."""
    if yaml is None:
        return False
    text = Path(page_path).read_text(encoding="utf-8")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if not m:
        return False
    frontmatter_raw = m.group(1)
    try:
        data = yaml.safe_load(frontmatter_raw) or {}
    except Exception:
        return False
    if not isinstance(data, dict):
        return False

    existing = data.get("claims") or []
    merged = _merge_claims(existing, claims)
    if not merged:
        return False
    data["claims"] = merged
    data["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    new_fm = _dump_frontmatter(data)
    new_text = f"---\n{new_fm}\n---\n" + text[m.end():]
    Path(page_path).write_text(new_text, encoding="utf-8")
    return True


def process_page(page_path, source_id=None):
    """Process a single page: generate + write claims. Returns summary dict."""
    page_path = Path(page_path)
    if not page_path.exists():
        return {"ok": False, "error": f"File not found: {page_path}"}
    text = page_path.read_text(encoding="utf-8")
    page_id = None
    m = re.search(r"^id:\s*(.+)$", text, re.MULTILINE)
    if m:
        page_id = m.group(1).strip()
    claims = generate_claims(text, page_id=page_id, source_id=source_id)
    if not claims:
        return {"ok": True, "pagePath": str(page_path), "added": 0, "claims": []}
    written = _write_claims_to_page(page_path, claims)
    return {
        "ok": True,
        "pagePath": str(page_path),
        "added": len(claims) if written else 0,
        "claims": claims,
    }


def main():
    ap = argparse.ArgumentParser(description="Generate zero-token wiki claims")
    ap.add_argument("path", help="Wiki page .md file")
    ap.add_argument("--json", action="store_true", help="Emit JSON")
    args = ap.parse_args()
    result = process_page(args.path)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"ok={result.get('ok')} added={result.get('added')} path={result.get('pagePath')}")
    sys.exit(0 if result.get("ok") else 1)


if __name__ == "__main__":
    main()
