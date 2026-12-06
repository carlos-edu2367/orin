"""Universal language policy, locale normalization, and STT code resolution.

Strictly separates two independent axes:
1. ``ui_locale`` (``"en"`` canonical + ``"pt-BR"``): backend system chrome / errors / Discord labels.
2. ``effective_response_language`` (any human language or BCP-47 tag, or ``"auto"``): LLM & voice output.
"""

from __future__ import annotations

from collections.abc import Sequence
import re
import unicodedata
from typing import Literal

UiLocale = Literal["en", "pt-BR"]

SUPPORTED_UI_LOCALES: tuple[UiLocale, ...] = ("en", "pt-BR")
DEFAULT_UI_LOCALE: UiLocale = "en"
DEFAULT_RESPONSE_LANGUAGE = "auto"
MAX_RESPONSE_LANGUAGE_CHARS = 32

_XML_TAG_RE = re.compile(r"<[^>]*>")
_WHITESPACE_RE = re.compile(r"\s+")
_BCP47_PRIMARY_RE = re.compile(r"^([a-zA-Z]{2})(?:[-_][a-zA-Z0-9]+)*$")
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_PATH_TOKEN_RE = re.compile(r"(?:[a-zA-Z]:\\|(?:/[\w.-]+){2,}|\b[\w.-]+/[\w./-]+)")
_LATIN_WORD_RE = re.compile(r"[a-zA-ZÀ-ÖØ-öø-ÿ]+(?:'[a-zA-ZÀ-ÖØ-öø-ÿ]+)?")

_LATIN_STRONG_STOPWORDS: dict[str, frozenset[str]] = {
    "pt-BR": frozenset(
        {
            "não", "nao", "você", "voce", "vocês", "voces", "está", "estão", "estao",
            "estou", "também", "tambem", "então", "entao", "isso", "aqui", "agora",
            "hoje", "amanhã", "amanha", "fazer", "fazendo", "preciso", "precisa", "quero",
            "quer", "pode", "posso", "podemos", "meu", "minha", "meus", "minhas",
            "nosso", "nossa", "muito", "muita", "muitos", "obrigado", "obrigada",
            "olá", "ola", "tá", "pra", "pro", "beleza", "blz", "valeu", "vamos",
            "tenho", "temos", "foi", "são", "sao", "ainda", "depois", "antes",
            "mensagem", "mensagens", "errado", "certo", "melhor", "neste", "nesta",
            "nesse", "nessa", "pelo", "pela", "pelos", "pelas", "dos", "das",
            "uma", "uns", "umas", "com", "sem", "mais", "tudo", "nada", "sempre",
            "nunca", "quando", "onde", "quem", "qual", "quais", "porque", "porquê",
            "vc", "vcs", "tbm", "tb", "pq", "manda", "mandar", "mandou", "mandando",
            "ingles", "inglês", "portugues", "português", "proativamente", "faz",
            "roda", "rodar", "cria", "criar", "ajuda", "olhar", "olha", "arruma",
            "arrumar", "corrigir", "corrige", "ta", "ne", "né", "ja", "já", "so", "só",
        }
    ),
    "es": frozenset(
        {
            "qué", "cómo", "estoy", "estás", "estas", "están", "estan", "también",
            "tambien", "pero", "esto", "aquí", "ahora", "hoy", "mañana", "manana",
            "hacer", "necesito", "quiero", "puedo", "puedes", "hola", "gracias",
            "muy", "más", "mas", "siempre", "bueno", "buena", "tenemos", "tengo",
            "cuando", "donde", "quién", "quien", "este", "esta", "estos", "las",
            "los", "del", "unos", "unas", "desde", "hasta", "porque", "todavía",
            "después", "antes", "mensaje", "mensajes", "inglés", "español", "espanol",
            "ayuda", "arreglar", "corregir", "nuestro", "nuestra", "con", "sin",
        }
    ),
    "fr": frozenset(
        {
            "nous", "vous", "avec", "pour", "dans", "mais", "pas", "plus", "très",
            "tres", "tout", "être", "etre", "avoir", "faire", "merci", "bonjour",
            "salut", "oui", "c'est", "qu'est", "aussi", "bien", "ici", "aujourd'hui",
            "demain", "toujours", "jamais", "besoin", "veux", "peux", "chez", "donc",
            "alors", "notre", "votre", "cette", "ces", "les", "des", "une", "qui",
            "que", "quoi", "quand", "pourquoi", "comment", "anglais", "français",
        }
    ),
    "de": frozenset(
        {
            "ich", "wir", "ihr", "und", "oder", "nicht", "aber", "auch", "mit",
            "für", "fur", "auf", "aus", "bei", "nach", "von", "das", "der", "die",
            "den", "dem", "ein", "eine", "einen", "ist", "sind", "war", "haben",
            "kann", "muss", "bitte", "danke", "hallo", "heute", "morgen", "hier",
            "jetzt", "sehr", "immer", "mehr", "über", "uber", "warum", "wann",
            "wie", "was", "englisch", "deutsch", "nachricht", "falsch", "richtig",
        }
    ),
    "it": frozenset(
        {
            "ciao", "grazie", "perché", "perche", "però", "pero", "anche", "sempre",
            "adesso", "oggi", "domani", "questo", "questa", "quello", "quella",
            "sono", "siamo", "essere", "avere", "fare", "voglio", "posso", "molto",
            "tutto", "niente", "bene", "qui", "allora", "quindi", "nostro", "vostro",
            "della", "delle", "degli", "dello", "nella", "nelle", "che", "non",
            "messaggio", "inglese", "italiano", "sbagliato", "aiuto",
        }
    ),
    "en": frozenset(
        {
            "the", "and", "that", "have", "with", "this", "from", "they", "would",
            "there", "their", "what", "about", "which", "when", "should", "could",
            "your", "please", "thanks", "hello", "today", "tomorrow", "need", "want",
            "been", "were", "will", "don't", "doesn't", "didn't", "won't", "can't",
            "i'm", "you're", "we're", "it's", "because", "before", "after", "between",
            "through", "where", "here", "just", "only", "also", "very", "some",
            "other", "into", "over", "under", "again", "always", "never", "really",
            "actually", "anything", "something", "everything", "sending", "wrong",
            "english", "message", "messages", "proactively",
        }
    ),
}

_LATIN_MEDIUM_STOPWORDS: dict[str, frozenset[str]] = {
    "pt-BR": frozenset({"para", "como", "sobre", "em", "da", "do", "na", "no", "os", "as", "oi", "mas", "se", "ao", "ou"}),
    "es": frozenset({"para", "como", "sobre", "en", "la", "el", "un", "una", "su", "al", "ya", "si", "sí"}),
    "fr": frozenset({"je", "tu", "il", "elle", "le", "la", "un", "en", "du", "au", "ou", "où", "sur", "sous"}),
    "de": frozenset({"du", "er", "es", "sie", "zu", "im", "am", "um", "ob", "wo", "ja", "nein"}),
    "it": frozenset({"il", "lo", "la", "gli", "un", "una", "di", "da", "su", "per", "con", "ma", "se", "sì"}),
    "en": frozenset({"you", "are", "was", "for", "not", "but", "all", "can", "had", "her", "one", "our", "out", "has", "now", "how", "why", "who", "did", "does"}),
}

_LANGUAGE_NAME_TO_ISO639_1: dict[str, str] = {
    "english": "en",
    "ingles": "en",
    "portuguese": "pt",
    "portugues": "pt",
    "brazilian portuguese": "pt",
    "portugues brasileiro": "pt",
    "portugues do brasil": "pt",
    "spanish": "es",
    "espanol": "es",
    "espanhol": "es",
    "castilian": "es",
    "castellano": "es",
    "japanese": "ja",
    "japones": "ja",
    "nihongo": "ja",
    "日本語": "ja",
    "french": "fr",
    "frances": "fr",
    "francais": "fr",
    "german": "de",
    "alemao": "de",
    "deutsch": "de",
    "italian": "it",
    "italiano": "it",
    "korean": "ko",
    "coreano": "ko",
    "한국어": "ko",
    "chinese": "zh",
    "chines": "zh",
    "mandarin": "zh",
    "mandarim": "zh",
    "中文": "zh",
    "简体中文": "zh",
    "繁體中文": "zh",
    "arabic": "ar",
    "arabe": "ar",
    "العربية": "ar",
    "hindi": "hi",
    "हिन्दी": "hi",
    "russian": "ru",
    "russo": "ru",
    "русский": "ru",
    "dutch": "nl",
    "holandes": "nl",
    "nederlands": "nl",
    "polish": "pl",
    "polones": "pl",
    "polski": "pl",
    "turkish": "tr",
    "turco": "tr",
    "turkce": "tr",
    "swedish": "sv",
    "sueco": "sv",
    "svenska": "sv",
    "ukrainian": "uk",
    "ucraniano": "uk",
    "українська": "uk",
    "vietnamese": "vi",
    "vietnamita": "vi",
    "tieng viet": "vi",
    "thai": "th",
    "tailandes": "th",
    "ไทย": "th",
    "indonesian": "id",
    "indonesio": "id",
    "bahasa indonesia": "id",
    "hebrew": "he",
    "hebraico": "he",
    "עברית": "he",
    "greek": "el",
    "grego": "el",
    "ελληνικά": "el",
    "czech": "cs",
    "tcheco": "cs",
    "cestina": "cs",
    "romanian": "ro",
    "romeno": "ro",
    "romana": "ro",
    "hungarian": "hu",
    "hungaro": "hu",
    "magyar": "hu",
    "finnish": "fi",
    "finlandes": "fi",
    "suomi": "fi",
    "norwegian": "no",
    "noruegues": "no",
    "norsk": "no",
    "danish": "da",
    "dinamarques": "da",
    "dansk": "da",
}

_CHANNEL_RULES: dict[str, str] = {
    "chat": "Keep tone natural and idiomatic in the target language.",
    "code": (
        "Write explanations, plans, and summaries in the target language, while keeping code identifiers, "
        "file paths, CLI commands, and exact error messages unchanged."
    ),
    "pulse": "Write proactive updates, summaries, objective titles, and explanations in the target language.",
    "voice": (
        "Write for natural spoken delivery in the target language. Avoid raw markdown symbols, code fences, "
        "or long URLs unless explicitly requested."
    ),
    "reflection": "Write all synthesized notes, persona updates, and proactive digests in the target language.",
    "goal": "Write all goal evaluation justifications and progress summaries in the target language.",
    "discord": "Keep replies concise and readable for Discord in the target language.",
}


def normalize_ui_locale(value: str | None) -> UiLocale:
    """Normalize a UI locale strictly to ``'en'`` or ``'pt-BR'``."""
    raw = str(value or "").strip().lower().replace("_", "-")
    if raw == "pt" or raw.startswith("pt-"):
        return "pt-BR"
    return "en"


def normalize_response_language(value: str | None) -> str:
    """Sanitize a free-form human language or BCP-47 tag (``<= 32`` chars).

    Removes newlines, control characters, XML/HTML angle tags, and collapses
    whitespace to protect ``<LanguagePolicy>`` against prompt injection.
    """
    if value is None:
        return DEFAULT_RESPONSE_LANGUAGE
    raw = str(value)
    # Strip complete angle-bracket tags first, then any leftover `<` / `>`.
    cleaned = _XML_TAG_RE.sub(" ", raw).replace("<", " ").replace(">", " ")
    # Replace ASCII whitespace controls with space and strip all other control characters.
    chars: list[str] = []
    for ch in cleaned:
        if ch in ("\r", "\n", "\t"):
            chars.append(" ")
        elif unicodedata.category(ch).startswith("C"):
            continue
        else:
            chars.append(ch)
    collapsed = _WHITESPACE_RE.sub(" ", "".join(chars)).strip()
    collapsed = collapsed[:MAX_RESPONSE_LANGUAGE_CHARS].strip()
    if not collapsed:
        return DEFAULT_RESPONSE_LANGUAGE
    if collapsed.lower() == "auto":
        return DEFAULT_RESPONSE_LANGUAGE
    return collapsed


def detect_text_language_hint(texts: Sequence[str] | str | None) -> str | None:
    """Infer a coarse human language tag (e.g. ``'pt-BR'``, ``'es'``, ``'en'``, ``'ja'``) from user text.

    Pure, deterministic, zero-dependency heuristic used only as a fallback when both
    ``pulse.response_language`` and ``user.preferred_language`` are ``'auto'`` in background
    cycles (so proactive messages match the user's real conversation language instead of
    blindly forcing English). Returns ``None`` when the signal is too short or ambiguous.
    """
    if texts is None:
        return None
    items = [texts] if isinstance(texts, str) else list(texts)
    cleaned_chunks: list[str] = []
    for raw in items:
        s = str(raw or "").strip()
        if not s:
            continue
        s = _FENCED_CODE_RE.sub(" ", s)
        s = _INLINE_CODE_RE.sub(" ", s)
        s = _URL_RE.sub(" ", s)
        s = _PATH_TOKEN_RE.sub(" ", s)
        s = _XML_TAG_RE.sub(" ", s)
        s = _WHITESPACE_RE.sub(" ", s).strip()
        if s:
            cleaned_chunks.append(s)

    if not cleaned_chunks:
        return None

    combined = "\n".join(cleaned_chunks)[:8000]

    # 1) Non-Latin script detection (unambiguous signal).
    ja_kana = 0
    ko_hangul = 0
    han_cjk = 0
    cyrillic = 0
    arabic = 0
    hebrew = 0
    devanagari = 0
    greek = 0
    thai = 0
    for ch in combined:
        cp = ord(ch)
        if 0x3040 <= cp <= 0x30FF:
            ja_kana += 1
        elif 0xAC00 <= cp <= 0xD7AF or 0x1100 <= cp <= 0x11FF:
            ko_hangul += 1
        elif 0x4E00 <= cp <= 0x9FFF:
            han_cjk += 1
        elif 0x0400 <= cp <= 0x04FF:
            cyrillic += 1
        elif 0x0600 <= cp <= 0x06FF:
            arabic += 1
        elif 0x0590 <= cp <= 0x05FF:
            hebrew += 1
        elif 0x0900 <= cp <= 0x097F:
            devanagari += 1
        elif 0x0370 <= cp <= 0x03FF:
            greek += 1
        elif 0x0E00 <= cp <= 0x0E7F:
            thai += 1

    if ja_kana >= 2:
        return "ja"
    if ko_hangul >= 2:
        return "ko"
    if han_cjk >= 3:
        return "zh"
    non_latin_counts = (
        ("ru", cyrillic),
        ("ar", arabic),
        ("he", hebrew),
        ("hi", devanagari),
        ("el", greek),
        ("th", thai),
    )
    top_nl_lang, top_nl_count = max(non_latin_counts, key=lambda item: item[1])
    if top_nl_count >= 4:
        return top_nl_lang

    # 2) Latin-script scoring via diacritics and discriminative stopwords.
    scores: dict[str, float] = {lang: 0.0 for lang in _LATIN_STRONG_STOPWORDS}

    # Punctuation/diacritic markers with very high specificity.
    if "¿" in combined or "¡" in combined:
        scores["es"] += 3.0
    lowered_text = combined.lower()
    if "ñ" in lowered_text:
        scores["es"] += 2.5
    if "ß" in lowered_text:
        scores["de"] += 3.0
    if "œ" in lowered_text:
        scores["fr"] += 2.5

    tokens = _LATIN_WORD_RE.findall(lowered_text)
    if not tokens:
        return None

    for tok in tokens:
        if "ã" in tok or "õ" in tok:
            scores["pt-BR"] += 2.5
        if "ç" in tok:
            if tok.endswith(("ção", "ções", "ções", "ço", "ça", "ças", "ços")):
                scores["pt-BR"] += 2.0
            else:
                scores["pt-BR"] += 0.8
                scores["fr"] += 0.8
        if any(c in tok for c in ("ä", "ö", "ü")):
            scores["de"] += 1.5

        for lang, strong_words in _LATIN_STRONG_STOPWORDS.items():
            if tok in strong_words:
                scores[lang] += 2.0
        for lang, med_words in _LATIN_MEDIUM_STOPWORDS.items():
            if tok in med_words:
                scores[lang] += 0.7

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    top_lang, top_score = ranked[0]
    second_score = ranked[1][1] if len(ranked) > 1 else 0.0

    if top_score < 2.0:
        return None
    if second_score > 0.0 and top_score < second_score * 1.35 and (top_score - second_score) < 2.0:
        return None
    return top_lang


def resolve_effective_response_language(
    *,
    pulse_language: str | None = None,
    user_preferred_language: str | None = None,
    message_language_hint: str | None = None,
    ui_locale: str | None = None,
    background: bool = False,
) -> tuple[str, bool]:
    """Resolve ``(effective_language, auto_match)`` using the Pulse -> User -> Auto hierarchy."""
    if pulse_language is not None:
        norm_pulse = normalize_response_language(pulse_language)
        if norm_pulse != DEFAULT_RESPONSE_LANGUAGE:
            return norm_pulse, False

    if user_preferred_language is not None:
        norm_user = normalize_response_language(user_preferred_language)
        if norm_user != DEFAULT_RESPONSE_LANGUAGE:
            return norm_user, False

    hint = (
        normalize_response_language(message_language_hint)
        if message_language_hint is not None
        else DEFAULT_RESPONSE_LANGUAGE
    )
    if background:
        if hint != DEFAULT_RESPONSE_LANGUAGE:
            return hint, False
        if ui_locale is not None:
            norm_ui = normalize_ui_locale(ui_locale)
            if norm_ui != DEFAULT_UI_LOCALE:
                return norm_ui, False
        return "en", False
    return (hint if hint != DEFAULT_RESPONSE_LANGUAGE else DEFAULT_RESPONSE_LANGUAGE), True


def build_language_policy_block(
    effective_language: str,
    *,
    auto_match: bool = False,
    channel: str = "chat",
) -> str:
    """Build a deterministic, injection-safe ``<LanguagePolicy>`` prompt block in neutral English."""
    lang = normalize_response_language(effective_language)
    channel_key = str(channel or "chat").strip().lower()
    channel_rule = _CHANNEL_RULES.get(channel_key, _CHANNEL_RULES["chat"])

    if auto_match or lang == DEFAULT_RESPONSE_LANGUAGE:
        if lang != DEFAULT_RESPONSE_LANGUAGE:
            primary_rule = (
                f"Respond in the same language as the user's most recent message (detected hint: {lang}). "
                "Switch immediately if the user writes or speaks in another language."
            )
        else:
            primary_rule = (
                "Respond in the same language as the user's most recent message. "
                "Switch immediately if the user writes or speaks in another language."
            )
    else:
        primary_rule = (
            f"Respond in {lang}, regardless of the language of internal system prompts or tool outputs, "
            "unless the user explicitly asks for another language or a translation in that turn."
        )

    return (
        "<LanguagePolicy>\n"
        f"- Channel: {channel_key}\n"
        f"- {primary_rule}\n"
        f"- {channel_rule}\n"
        "</LanguagePolicy>"
    )


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def resolve_stt_language_code(
    effective_language: str,
    *,
    auto_match: bool = False,
) -> str | None:
    """Return an ISO-639-1 code for explicit STT hinting, or ``None`` for multilingual auto-detection."""
    if auto_match:
        return None
    lang = normalize_response_language(effective_language)
    if lang == DEFAULT_RESPONSE_LANGUAGE:
        return None

    lowered = lang.lower()
    if lowered in _LANGUAGE_NAME_TO_ISO639_1:
        return _LANGUAGE_NAME_TO_ISO639_1[lowered]

    ascii_fold = _strip_accents(lowered)
    if ascii_fold in _LANGUAGE_NAME_TO_ISO639_1:
        return _LANGUAGE_NAME_TO_ISO639_1[ascii_fold]

    match = _BCP47_PRIMARY_RE.fullmatch(lang)
    if match:
        return match.group(1).lower()

    return None


__all__ = [
    "DEFAULT_RESPONSE_LANGUAGE",
    "DEFAULT_UI_LOCALE",
    "MAX_RESPONSE_LANGUAGE_CHARS",
    "SUPPORTED_UI_LOCALES",
    "UiLocale",
    "build_language_policy_block",
    "detect_text_language_hint",
    "normalize_response_language",
    "normalize_ui_locale",
    "resolve_effective_response_language",
    "resolve_stt_language_code",
]
