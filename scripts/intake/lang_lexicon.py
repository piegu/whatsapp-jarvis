"""lang_lexicon.py — target-language lexicon (name -> ISO 639-1) + fuzzy matching.

Shared by intent_detector.py (language extraction) and detectors.py
(one_shot markers). Names in FR/EN/PT/ES/DE/IT + native names; normalized
(NFD, lowercase).
"""
import re
import unicodedata

LANG_LEXICON = {
    "af": ['afrikaans'],
    "ak": ['akan'],
    "am": ['አማርኛ', 'amharique'],
    "ar": ['العربية', 'arabe'],
    "az": ['azərbaycanca', 'azéri', 'azerbaijani'],
    "bg": ['български', 'българския', 'bulgare'],
    "bm": ['bamanankan'],
    "bn": ['বাংলা', 'bengali', 'bengalais'],
    "bo": ['བོད་སྐད', 'tibétain'],
    "ca": ['català', 'catalan'],
    "cs": ['česky', 'češtinu', 'češtině', 'českém', 'tchèque'],
    "cy": ['cymraeg', 'gallois', 'welsh'],
    "da": ['dansk', 'danske', 'danois', 'danish'],
    "de": ['deutsch', 'deutschen', 'deutsche', 'allemand', 'german', 'alemán', 'alemão', 'aleman'],
    "dv": ['ދިވެހި'],
    "dz": ['རྫོང་ཁ'],
    "ee": ['ewegbe'],
    "el": ['ελληνικά', 'ελληνική', 'grec', 'greek'],
    "en": ['anglais', 'english', 'inglês', 'inglés', 'englisch', 'inglese', 'engels', 'английский', 'ingles'],
    "es": ['español', 'española', 'castellano', 'espagnol', 'spanish', 'espanhol'],
    "et": ['eesti', 'estonien', 'estonian'],
    "eu": ['euskara', 'basque'],
    "fa": ['فارسی', 'persan', 'persian'],
    "ff": ['fulfulde'],
    "fi": ['suomi', 'suomeksi', 'suomen', 'suomen kieli', 'finnois', 'finnish'],
    "fr": ['français', 'francaise', 'françaises', 'french', 'francês', 'francés'],
    "ga": ['gaeilge', 'irlandais', 'irish'],
    "gu": ['ગુજરાતી', 'gujarati'],
    "ha": ['hausa'],
    "he": ['עברית', 'hébreu', 'hebrew'],
    "hi": ['हिन्दी', 'हिंदी में', 'hindi'],
    "hr": ['hrvatski', 'hrvatskom', 'hrvatskome', 'croate', 'croatian'],
    "hu": ['magyar', 'magyarul', 'magyarra', 'hongrois', 'hungarian'],
    "hy": ['հայերեն', 'arménien', 'armenian'],
    "id": ['bahasa indonesia', 'indonesia', 'indonésien', 'indonesian'],
    "ig": ['igbo'],
    "is": ['íslenska', 'islandais', 'icelandic'],
    "it": ['italiano', 'italiana', 'italiani', 'italien', 'italian'],
    "ja": ['日本語', '日本語で', 'にほんご', 'japonais', 'japanese'],
    "ka": ['ქართული', 'géorgien', 'georgian'],
    "kg": ['kikongo'],
    "kk": ['қазақша', 'kazakh'],
    "km": ['ខ្មែរ', 'khmer'],
    "kn": ['ಕನ್ನಡ', 'kannada'],
    "ko": ['한국어', '한국어로', 'coréen', 'korean'],
    "lg": ['luganda'],
    "ln": ['lingála'],
    "lo": ['ລາວ', 'lao'],
    "lt": ['lietuvių', 'lituanien', 'lithuanian'],
    "lv": ['latviešu', 'letton', 'latvian'],
    "mk": ['македонски', 'macédonien', 'macedonian'],
    "ml": ['മലയാളം', 'malayalam'],
    "mn": ['монгол', 'mongol', 'mongolian'],
    "mr": ['मराठी', 'marathi'],
    "ms": ['bahasa melayu', 'malay'],
    "mt": ['malti', 'maltais', 'maltese'],
    "my": ['မြန်မာ', 'birman', 'burmese'],
    "ne": ['नेपाली', 'nepali'],
    "nl": ['nederlands', 'nederlandse', 'néerlandais', 'dutch'],
    "no": ['norsk', 'norske', 'norvégien', 'norwegian'],
    "nr": ['isindebele'],
    "ny": ['chichewa'],
    "om": ['afaan oromoo'],
    "pa": ['ਪੰਜਾਬੀ', 'punjabi'],
    "pl": ['polski', 'polsku', 'polskim', 'polonais', 'polish'],
    "ps": ['پښتو', 'pashto'],
    "pt": ['português', 'portuguesa', 'portugues', 'portugais', 'portuguese', 'portugués'],
    "rn": ['ikirundi'],
    "ro": ['română', 'românește', 'româna', 'roumain', 'romanian'],
    "ru": ['русский', 'русском', 'по-русски', 'русским', 'russe', 'russian'],
    "rw": ['ikinyarwanda'],
    "sd": ['سنڌي', 'sindhi'],
    "sg": ['sängö'],
    "si": ['සිංහල', 'sinhala'],
    "sk": ['slovensky', 'slovenský', 'slovenčine', 'slovenčinu', 'slovenskom', 'slovaque'],
    "sl": ['slovenščina', 'slovenščini', 'slovenščino', 'slovène'],
    "sn": ['shona'],
    "so": ['soomaali', 'somali'],
    "sq": ['shqip', 'albanais', 'albanian'],
    "sr": ['srpski', 'srpskom', 'српски', 'српском', 'serbe', 'serbian'],
    "ss": ['siswati'],
    "st": ['sesotho'],
    "sv": ['svenska', 'svenskan', 'suédois', 'swedish'],
    "sw": ['kiswahili', 'swahili'],
    "ta": ['தமிழ்', 'tamil'],
    "te": ['తెలుగు', 'telugu'],
    "th": ['ภาษาไทย', 'ไทย', 'thaï', 'thai'],
    "ti": ['ትግርኛ', 'tigrinya'],
    "tr": ['türkçe', 'türkçesi', 'turc', 'turkish'],
    "ts": ['xitsonga'],
    "uk": ['українська', 'українською', 'українській', 'українською мовою', 'ukrainien', 'ukrainian'],
    "ur": ['اردو', 'urdu'],
    "uz": ["o'zbek", 'uzbek'],
    "ve": ['tshivenda'],
    "vi": ['tiếng việt', 'vietnamien', 'vietnamese'],
    "wo": ['wolof'],
    "xh": ['isixhosa'],
    "yo": ['yorùbá', 'yoruba'],
    "zh": ['中文', '汉语', '普通话', 'chinois', 'chinese'],
    "zu": ['isizulu', 'zoulou'],
}
# Normalize once: NFD, strip combining marks, lowercase, collapse spaces.
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s)
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", s.lower().strip())

_NORM_LEXICON = {lang: [_norm(n) for n in names] for lang, names in LANG_LEXICON.items()}

def _edit_distance(a: str, b: str, max_d: int = 2) -> int:
    """Levenshtein distance capped at max_d (early exit)."""
    if abs(len(a) - len(b)) > max_d:
        return max_d + 1
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
        if min(prev) > max_d:
            return max_d + 1
    return prev[-1]

def lexicon_lookup(text: str, max_dist: int = 2):
    """Find the target language in a normalized text.

    Exact word-boundary match first (fast, works for any script incl. CJK/
    Cyrillic/Arabic). Then fuzzy edit-distance, but only for names >= 5 chars
    and with a length-proportional distance cap (avoids "la"->lo, "bem"->bm,
    "ruso"->ru on unrelated words).

    Returns (iso, matched_name, distance) or (None, None, None).
    """
    n = _norm(text)
    best = None
    for lang, names in _NORM_LEXICON.items():
        for name in names:
            # exact word-boundary match first (fast)
            if re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", n):
                return lang, name, 0
            # fuzzy: only names >= 5 chars, distance <= max(1, len(name)//4)
            if len(name) < 5:
                continue
            dcap = max(1, len(name) // 4)
            for word in re.findall(r"[a-zà-ÿ]{5,}", n):
                d = _edit_distance(word, name, dcap)
                if d <= dcap:
                    if best is None or d < best[2]:
                        best = (lang, name, d)
    return best if best else (None, None, None)
