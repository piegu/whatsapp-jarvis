#!/usr/bin/env python3
"""Local personal/sensitive data detector for extracted text (0 tokens).

Deterministic regex/heuristic detection used by extract_media.py to classify
extracted media as personal/sensitive WITHOUT any LLM. This is the local
replacement for the LLM vision `sensitive` flag on images.

Detection rules (any match -> sensitive):
  - Card / document numbers: 13-19 digit runs (optionally grouped by spaces
    or hyphens), e.g. credit/debit cards, health card numbers.
  - IBAN / bank account numbers.
  - Phone numbers: 7+ digits with optional +/()/spaces/hyphens.
  - Email addresses.
  - Full names: "NAME SURNAME" / "SURNAME, NAME" patterns (2+ capitalized
    words) when combined with other personal markers (card, phone, address,
    health) — avoids flagging every document with a person's name.
  - Addresses: street/avenue/road + number, city + postal code.
  - Health data: keywords (health, medical, insurance, patient, doctor,
    prescription, hospital, blood, diagnosis, treatment, medication,
    seguro, saúde, médico, paciente, receta, hospital, sangre, diagnóstico,
    tratamiento, medicamento, assurance, santé, médecin, patient, ordonnance,
    hôpital, sang, diagnostic, traitement, médicament).
  - Financial data: keywords (card, credit, debit, account, IBAN, payment,
    invoice, balance, carte, crédit, débit, compte, paiement, facture,
    solde, tarjeta, crédito, débito, cuenta, pago, factura, saldo).

Output: {"sensitive": bool, "reason": str}
"""

import re

# --- Card / document numbers ---
# 13-19 consecutive digits, or grouped digits (4-4-4-4, 4-4-4-4-3, etc.)
_CARD_RE = re.compile(
    r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)"
)
# IBAN: 2 letters + 2 digits + 4+ alphanumeric (grouped)
_IBAN_RE = re.compile(
    r"\b[A-Z]{2}\d{2}[ ]?[A-Z0-9]{4}(?:[ ]?[A-Z0-9]{4}){2,}\b",
    re.IGNORECASE,
)
# Phone: +/00 prefix optional, 7-15 digits with separators
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?\d{1,3}[ .-]?)?(?:\(?\d{2,4}\)?[ .-]?)?\d{3,4}[ .-]?\d{3,4}(?!\d)"
)
# Email
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# --- Address markers ---
_ADDRESS_RE = re.compile(
    r"\b(?:street|avenue|avenida|road|rue|boulevard|calle|rúa|via|"
    r"place|square|drive|lane|court|way|alley|"
    r"strasse|straße|allee|weg|"
    r"rua|avenida|bulevar|calle|plaza|"
    r"rue|avenue|boulevard|place|impasse|allée|"
    r"st|ave|rd|blvd|ln|dr|ct|wy)\b",
    re.IGNORECASE,
)
_POSTAL_RE = re.compile(
    r"\b\d{5}(?:[ -]\d{4})?\b|\b\d{4,5}\b"
)

# --- Health keywords (fr/en/pt/es) ---
_HEALTH_RE = re.compile(
    r"\b(?:health|medical|insurance|patient|doctor|prescription|hospital|"
    r"blood|diagnosis|treatment|medication|clinic|surgery|vaccine|"
    r"seguro|saúde|salud|médico|medico|paciente|receta|hospital|sangre|"
    r"diagnóstico|diagnostico|tratamiento|medicamento|clínica|clinica|"
    r"cirugía|vacuna|"
    r"assurance|santé|sante|médecin|medecin|patient|ordonnance|hôpital|"
    r"hopital|sang|diagnostic|traitement|médicament|medicament|clinique|"
    r"chirurgie|vaccin)\b",
    re.IGNORECASE,
)

# --- Financial keywords (fr/en/pt/es) ---
_FINANCIAL_RE = re.compile(
    r"\b(?:card|credit|debit|account|iban|payment|invoice|balance|"
    r"carte|crédit|credit|débit|debit|compte|paiement|facture|solde|"
    r"tarjeta|crédito|credito|débito|debito|cuenta|pago|factura|saldo)\b",
    re.IGNORECASE,
)

# --- Full name: 2+ capitalized words (latin) ---
_NAME_RE = re.compile(
    r"\b(?:[A-ZÀ-Ý][a-zà-ÿ]+(?:[ -][A-ZÀ-Ý][a-zà-ÿ]+)+)\b"
)


def _has_phone(text: str) -> bool:
    # Require at least 7 digits in a row/group to avoid matching years/dates.
    for m in _PHONE_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if len(digits) >= 7:
            return True
    return False


def detect(text: str) -> dict:
    """Return {"sensitive": bool, "reason": str} for the given text."""
    if not text or not text.strip():
        return {"sensitive": False, "reason": ""}

    reasons = []

    # Card/document numbers (13-19 digits)
    for m in _CARD_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19:
            reasons.append("card/document number")
            break

    if _IBAN_RE.search(text):
        reasons.append("IBAN/bank account")

    if _has_phone(text):
        reasons.append("phone number")

    if _EMAIL_RE.search(text):
        reasons.append("email address")

    # Address: street marker + number, or postal code + city
    if _ADDRESS_RE.search(text) and re.search(r"\d", text):
        reasons.append("address")
    elif _POSTAL_RE.search(text) and _NAME_RE.search(text):
        reasons.append("address/postal code")

    if _HEALTH_RE.search(text):
        reasons.append("health/medical data")

    if _FINANCIAL_RE.search(text):
        reasons.append("financial data")

    # Full name alone is not enough (documents often contain names); require
    # at least one other personal marker to avoid false positives.
    if _NAME_RE.search(text) and reasons:
        reasons.append("full name")

    if reasons:
        # Deduplicate while keeping order
        seen = set()
        unique = []
        for r in reasons:
            if r not in seen:
                seen.add(r)
                unique.append(r)
        return {"sensitive": True, "reason": ", ".join(unique)}

    return {"sensitive": False, "reason": ""}


if __name__ == "__main__":
    import sys
    text = sys.stdin.read()
    print(__import__("json").dumps(detect(text), ensure_ascii=False))
