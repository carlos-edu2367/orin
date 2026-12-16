"""Deterministic TTS Normalization Gate and Libra-TTS inline vocal tag mapper.

Pure Python, zero heavy external dependencies, deterministic and fast (< 2 ms per
typical sentence). Shields local TTS models (Libra-TTS, Kokoro, Chatterbox) from
number/date/currency/time/unit/acronym failures while preserving native expressive
inline tags (`<laugh>`, `<sigh>`, `<short pause>`, etc.) untouched.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Literal

NormalizationProfile = Literal["strict_spoken", "light"]

STRICT_SPOKEN_PROVIDERS: frozenset[str] = frozenset(
    {
        "libra_local",
        "libra",
        "kokoro",
        "chatterbox",
        "local_sidecar",
    }
)

# Native expressive inline tags supported by Libra-TTS (24 canonical forms).
LIBRA_INLINE_TAGS: frozenset[str] = frozenset(
    {
        "<laugh>",
        "<chuckle>",
        "<giggle>",
        "<snicker>",
        "<sigh>",
        "<gasp>",
        "<breath>",
        "<exhales>",
        "<inhales>",
        "<cough>",
        "<throat-clearing>",
        "<short pause>",
        "<long pause>",
        "<pause>",
        "<yawn>",
        "<sniff>",
        "<snort>",
        "<groan>",
        "<grunt>",
        "<pant>",
        "<sob>",
        "<cry>",
        "<whimper>",
        "<scream>",
    }
)

# Mapping from Orin bracket vocal markers (lowercased inner name) to Libra-TTS native tags.
VOCAL_MARKER_TO_LIBRA_TAG: dict[str, str] = {
    "riso": "<laugh>",
    "risos": "<laugh>",
    "laugh": "<laugh>",
    "riso leve": "<chuckle>",
    "chuckle": "<chuckle>",
    "suspiro": "<sigh>",
    "sigh": "<sigh>",
    "pausa": "<short pause>",
    "pausa curta": "<short pause>",
    "pause": "<short pause>",
    "pausa longa": "<long pause>",
    "gasp": "<gasp>",
    "breath": "<breath>",
    "inspira": "<breath>",
    "expira": "<exhales>",
    "tosse": "<cough>",
    "clear_throat": "<throat-clearing>",
    "pigam": "<throat-clearing>",
}

def _build_libra_tag_pattern(tag: str) -> str:
    """Build a whitespace-tolerant regex for a canonical Libra inline tag (L8)."""
    inner_parts = tag[1:-1].strip().split()
    return r"<\s*" + r"\s+".join(re.escape(p) for p in inner_parts) + r"\s*>"


_LIBRA_TAG_PATTERN = "|".join(
    _build_libra_tag_pattern(tag) for tag in sorted(LIBRA_INLINE_TAGS, key=len, reverse=True)
)
_LIBRA_TAG_RE = re.compile(f"({_LIBRA_TAG_PATTERN})", re.IGNORECASE)
_LIBRA_TAG_CANONICAL: dict[str, str] = {tag.lower(): tag for tag in LIBRA_INLINE_TAGS}


def _canonicalize_libra_tag(raw_tag: str) -> str:
    """Normalize internal/edge whitespace inside a Libra tag (e.g. `<short  pause>` -> `<short pause>`)."""
    inner = re.sub(r"\s+", " ", raw_tag[1:-1].strip().lower())
    return _LIBRA_TAG_CANONICAL.get(f"<{inner}>", raw_tag)


_VOCAL_MARKER_PATTERN = "|".join(
    re.escape(marker)
    for marker in sorted(VOCAL_MARKER_TO_LIBRA_TAG, key=len, reverse=True)
)
_VOCAL_MARKER_RE = re.compile(
    rf"\[\s*({_VOCAL_MARKER_PATTERN})\s*\](?!\()",
    re.IGNORECASE,
)


def resolve_normalization_profile(tts_provider: str) -> NormalizationProfile:
    """Return 'strict_spoken' for local TTS engines and 'light' for cloud providers."""
    normalized = (tts_provider or "").strip().lower()
    if normalized in STRICT_SPOKEN_PROVIDERS:
        return "strict_spoken"
    return "light"


def map_vocal_markers_to_inline_tags(text: str, *, supports_inline_tags: bool) -> str:
    """Map Orin bracket vocal markers to Libra native tags or strip them.

    - When ``supports_inline_tags=True``: maps known ``[marker]`` forms to canonical
      Libra tags (e.g. ``[riso]`` -> ``<laugh>``) and preserves existing
      ``LIBRA_INLINE_TAGS`` (lowercased and whitespace-normalized to canonical form).
    - When ``supports_inline_tags=False``: strips both known ``[marker]`` forms and
      existing ``LIBRA_INLINE_TAGS``.
    """
    if not text:
        return ""

    out = text
    if "[" in out:
        if supports_inline_tags:
            out = _VOCAL_MARKER_RE.sub(
                lambda m: VOCAL_MARKER_TO_LIBRA_TAG[
                    re.sub(r"\s+", " ", m.group(1).strip().lower())
                ],
                out,
            )
        else:
            out = _VOCAL_MARKER_RE.sub(" ", out)

    if "<" in out:
        if supports_inline_tags:
            out = _LIBRA_TAG_RE.sub(
                lambda m: _canonicalize_libra_tag(m.group(1)),
                out,
            )
        else:
            out = _LIBRA_TAG_RE.sub(" ", out)

    return out


def outside_tags(text: str, fn: Callable[[str], str]) -> str:
    """Apply ``fn`` only to segments outside known ``LIBRA_INLINE_TAGS``."""
    if not text:
        return ""
    if "<" not in text:
        return fn(text)

    parts = _LIBRA_TAG_RE.split(text)
    if len(parts) == 1:
        return fn(text)

    rebuilt: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            rebuilt.append(_canonicalize_libra_tag(part))
        elif part:
            rebuilt.append(fn(part))
    return "".join(rebuilt)


# ---------------------------------------------------------------------------
# Pure-Python number-to-words converters (PT-BR, EN, ES)
# ---------------------------------------------------------------------------

_PT_UNITS_M = (
    "",
    "um",
    "dois",
    "três",
    "quatro",
    "cinco",
    "seis",
    "sete",
    "oito",
    "nove",
)
_PT_UNITS_F = (
    "",
    "uma",
    "duas",
    "três",
    "quatro",
    "cinco",
    "seis",
    "sete",
    "oito",
    "nove",
)
_PT_TEENS = (
    "dez",
    "onze",
    "doze",
    "treze",
    "catorze",
    "quinze",
    "dezesseis",
    "dezessete",
    "dezoito",
    "dezenove",
)
_PT_TENS = (
    "",
    "",
    "vinte",
    "trinta",
    "quarenta",
    "cinquenta",
    "sessenta",
    "setenta",
    "oitenta",
    "noventa",
)
_PT_HUNDREDS_M = (
    "",
    "cento",
    "duzentos",
    "trezentos",
    "quatrocentos",
    "quinhentos",
    "seiscentos",
    "setecentos",
    "oitocentos",
    "novecentos",
)
_PT_HUNDREDS_F = (
    "",
    "cento",
    "duzentas",
    "trezentas",
    "quatrocentas",
    "quinhentas",
    "seiscentas",
    "setecentas",
    "oitocentas",
    "novecentas",
)
_PT_SCALES = (
    ("", ""),
    ("mil", "mil"),
    ("milhão", "milhões"),
    ("bilhão", "bilhões"),
    ("trilhão", "trilhões"),
    ("quatrilhão", "quatrilhões"),
)
_PT_DIGITS = (
    "zero",
    "um",
    "dois",
    "três",
    "quatro",
    "cinco",
    "seis",
    "sete",
    "oito",
    "nove",
)


def _pt_under_1000(n: int, *, feminine: bool = False) -> str:
    if n == 0:
        return ""
    if n == 100:
        return "cem"
    units = _PT_UNITS_F if feminine else _PT_UNITS_M
    hundreds = _PT_HUNDREDS_F if feminine else _PT_HUNDREDS_M
    parts: list[str] = []
    h = n // 100
    rem = n % 100
    if h:
        parts.append(hundreds[h])
    if 10 <= rem <= 19:
        parts.append(_PT_TEENS[rem - 10])
    else:
        t = rem // 10
        u = rem % 10
        if t:
            parts.append(_PT_TENS[t])
        if u:
            parts.append(units[u])
    return " e ".join(parts)


def number_to_words_pt(n: int, *, feminine: bool = False) -> str:
    """Convert an integer (up to quadrillions) into natural PT-BR words."""
    if n < 0:
        return f"menos {number_to_words_pt(-n, feminine=feminine)}"
    if n == 0:
        return "zero"

    groups: list[int] = []
    rem = n
    while rem > 0:
        groups.append(rem % 1000)
        rem //= 1000

    if len(groups) > len(_PT_SCALES):
        return " ".join(_PT_DIGITS[int(ch)] for ch in str(n))

    non_zero_parts: list[tuple[int, int, str]] = []
    for scale_idx in range(len(groups) - 1, -1, -1):
        g = groups[scale_idx]
        if g == 0:
            continue
        if scale_idx == 0:
            words = _pt_under_1000(g, feminine=feminine)
        elif scale_idx == 1:
            if g == 1:
                words = "mil"
            else:
                words = f"{_pt_under_1000(g, feminine=feminine)} mil"
        else:
            singular, plural = _PT_SCALES[scale_idx]
            scale_word = singular if g == 1 else plural
            words = f"{_pt_under_1000(g, feminine=False)} {scale_word}"
        non_zero_parts.append((scale_idx, g, words))

    result = non_zero_parts[0][2]
    for idx in range(1, len(non_zero_parts)):
        _scale_idx, g, words = non_zero_parts[idx]
        is_last = idx == len(non_zero_parts) - 1
        if is_last and (g < 100 or g % 100 == 0):
            result = f"{result} e {words}"
        else:
            result = f"{result} {words}"
    return result


_PT_ORD_UNITS = (
    "",
    "primeiro",
    "segundo",
    "terceiro",
    "quarto",
    "quinto",
    "sexto",
    "sétimo",
    "oitavo",
    "nono",
)
_PT_ORD_TENS = (
    "",
    "décimo",
    "vigésimo",
    "trigésimo",
    "quadragésimo",
    "quinquagésimo",
    "sexagésimo",
    "septuagésimo",
    "octogésimo",
    "nonagésimo",
)
_PT_ORD_HUNDREDS = (
    "",
    "centésimo",
    "ducentésimo",
    "trecentésimo",
    "quadringentésimo",
    "quingentésimo",
    "sexcentésimo",
    "septingentésimo",
    "octingentésimo",
    "nongentésimo",
)


def ordinal_to_words_pt(n: int, *, feminine: bool = False) -> str:
    """Convert an ordinal integer (1..1999) into PT-BR words."""
    if n <= 0 or n > 1999:
        return number_to_words_pt(n, feminine=feminine)
    parts: list[str] = []
    if n >= 1000:
        parts.append("milésimo")
        n -= 1000
    h = n // 100
    t = (n % 100) // 10
    u = n % 10
    if h:
        parts.append(_PT_ORD_HUNDREDS[h])
    if t:
        parts.append(_PT_ORD_TENS[t])
    if u:
        parts.append(_PT_ORD_UNITS[u])
    if feminine:
        parts = [p[:-1] + "a" if p.endswith("o") else p for p in parts]
    return " ".join(parts)


# English number converter
_EN_ONES = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)
_EN_TENS = (
    "",
    "",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
)
_EN_SCALES = ("", "thousand", "million", "billion", "trillion")
_EN_DIGITS = _EN_ONES[:10]


def _en_under_1000(n: int) -> str:
    parts: list[str] = []
    h = n // 100
    rem = n % 100
    if h:
        parts.append(f"{_EN_ONES[h]} hundred")
    if rem:
        if rem < 20:
            parts.append(_EN_ONES[rem])
        else:
            t = rem // 10
            u = rem % 10
            parts.append(f"{_EN_TENS[t]}-{_EN_ONES[u]}" if u else _EN_TENS[t])
    return " ".join(parts)


def number_to_words_en(n: int) -> str:
    """Convert an integer (up to trillions) into English words."""
    if n < 0:
        return f"minus {number_to_words_en(-n)}"
    if n == 0:
        return "zero"

    groups: list[int] = []
    rem = n
    while rem > 0:
        groups.append(rem % 1000)
        rem //= 1000

    if len(groups) > len(_EN_SCALES):
        return " ".join(_EN_DIGITS[int(ch)] for ch in str(n))

    parts: list[str] = []
    for scale_idx in range(len(groups) - 1, -1, -1):
        g = groups[scale_idx]
        if g == 0:
            continue
        words = _en_under_1000(g)
        scale = _EN_SCALES[scale_idx]
        parts.append(f"{words} {scale}".strip())
    return " ".join(parts)


_EN_ORD_IRREGULAR = {
    "one": "first",
    "two": "second",
    "three": "third",
    "five": "fifth",
    "eight": "eighth",
    "nine": "ninth",
    "twelve": "twelfth",
}


def ordinal_to_words_en(n: int) -> str:
    if n <= 0:
        return number_to_words_en(n)
    card = number_to_words_en(n)
    sep = "-" if "-" in card.split()[-1] else " "
    if sep == "-":
        head, tail = card.rsplit("-", 1)
    elif " " in card:
        head, tail = card.rsplit(" ", 1)
    else:
        head, tail = "", card
    if tail in _EN_ORD_IRREGULAR:
        ord_tail = _EN_ORD_IRREGULAR[tail]
    elif tail.endswith("y"):
        ord_tail = tail[:-1] + "ieth"
    else:
        ord_tail = tail + "th"
    return f"{head}{sep}{ord_tail}" if head else ord_tail


# Spanish number converter
_ES_UNITS_M = (
    "",
    "uno",
    "dos",
    "tres",
    "cuatro",
    "cinco",
    "seis",
    "siete",
    "ocho",
    "nueve",
)
_ES_UNITS_F = (
    "",
    "una",
    "dos",
    "tres",
    "cuatro",
    "cinco",
    "seis",
    "siete",
    "ocho",
    "nueve",
)
_ES_TEENS = (
    "diez",
    "once",
    "doce",
    "trece",
    "catorce",
    "quince",
    "dieciséis",
    "diecisiete",
    "dieciocho",
    "diecinueve",
)
_ES_TWENTIES_M = (
    "veinte",
    "veintiuno",
    "veintidós",
    "veintitrés",
    "veinticuatro",
    "veinticinco",
    "veintiséis",
    "veintisiete",
    "veintiocho",
    "veintinueve",
)
_ES_TWENTIES_F = (
    "veinte",
    "veintiuna",
    "veintidós",
    "veintitrés",
    "veinticuatro",
    "veinticinco",
    "veintiséis",
    "veintisiete",
    "veintiocho",
    "veintinueve",
)
_ES_TENS = (
    "",
    "",
    "veinte",
    "treinta",
    "cuarenta",
    "cincuenta",
    "sesenta",
    "setenta",
    "ochenta",
    "noventa",
)
_ES_HUNDREDS_M = (
    "",
    "ciento",
    "doscientos",
    "trescientos",
    "cuatrocientos",
    "quinientos",
    "seiscientos",
    "setecientos",
    "ochocientos",
    "novecientos",
)
_ES_HUNDREDS_F = (
    "",
    "ciento",
    "doscientas",
    "trescientas",
    "cuatrocientas",
    "quinientas",
    "seiscientas",
    "setecientas",
    "ochocientas",
    "novecientas",
)
_ES_DIGITS = (
    "cero",
    "uno",
    "dos",
    "tres",
    "cuatro",
    "cinco",
    "seis",
    "siete",
    "ocho",
    "nueve",
)


def _es_under_1000(n: int, *, feminine: bool = False, apocopate: bool = False) -> str:
    if n == 0:
        return ""
    if n == 100:
        return "cien"
    units = _ES_UNITS_F if feminine else _ES_UNITS_M
    hundreds = _ES_HUNDREDS_F if feminine else _ES_HUNDREDS_M
    twenties = _ES_TWENTIES_F if feminine else _ES_TWENTIES_M
    parts: list[str] = []
    h = n // 100
    rem = n % 100
    if h:
        parts.append(hundreds[h])
    if 1 <= rem <= 9:
        if apocopate and rem == 1 and not feminine:
            parts.append("un")
        else:
            parts.append(units[rem])
    elif 10 <= rem <= 19:
        parts.append(_ES_TEENS[rem - 10])
    elif 20 <= rem <= 29:
        if apocopate and rem == 21 and not feminine:
            parts.append("veintiún")
        else:
            parts.append(twenties[rem - 20])
    elif rem >= 30:
        t = rem // 10
        u = rem % 10
        if u == 0:
            parts.append(_ES_TENS[t])
        else:
            u_word = "un" if (apocopate and u == 1 and not feminine) else units[u]
            parts.append(f"{_ES_TENS[t]} y {u_word}")
    return " ".join(parts)


def number_to_words_es(n: int, *, feminine: bool = False) -> str:
    """Convert an integer (up to billions) into Spanish words."""
    if n < 0:
        return f"menos {number_to_words_es(-n, feminine=feminine)}"
    if n == 0:
        return "cero"
    if n >= 10**12:
        return " ".join(_ES_DIGITS[int(ch)] for ch in str(n))

    parts: list[str] = []
    millions = n // 1_000_000
    rem_after_millions = n % 1_000_000
    if millions:
        if millions == 1:
            parts.append("un millón")
        elif millions < 1000:
            parts.append(f"{_es_under_1000(millions, apocopate=True)} millones")
        else:
            m_thousands = millions // 1000
            m_rest = millions % 1000
            sub: list[str] = []
            if m_thousands == 1:
                sub.append("mil")
            else:
                sub.append(f"{_es_under_1000(m_thousands, apocopate=True)} mil")
            if m_rest:
                sub.append(_es_under_1000(m_rest, apocopate=True))
            parts.append(f"{' '.join(sub)} millones")

    thousands = rem_after_millions // 1000
    rest = rem_after_millions % 1000
    if thousands:
        if thousands == 1:
            parts.append("mil")
        else:
            parts.append(f"{_es_under_1000(thousands, feminine=feminine, apocopate=True)} mil")
    if rest:
        parts.append(_es_under_1000(rest, feminine=feminine))
    return " ".join(parts)


_ES_ORD_UNITS = (
    "",
    "primero",
    "segundo",
    "tercero",
    "cuarto",
    "quinto",
    "sexto",
    "séptimo",
    "octavo",
    "noveno",
)
_ES_ORD_TENS = (
    "",
    "décimo",
    "vigésimo",
    "trigésimo",
    "cuadragésimo",
    "quincuagésimo",
    "sexagésimo",
    "septuagésimo",
    "octogésimo",
    "nonagésimo",
)


def ordinal_to_words_es(n: int, *, feminine: bool = False) -> str:
    if n <= 0 or n >= 100:
        return number_to_words_es(n, feminine=feminine)
    parts: list[str] = []
    t = n // 10
    u = n % 10
    if t:
        parts.append(_ES_ORD_TENS[t])
    if u:
        parts.append(_ES_ORD_UNITS[u])
    if feminine:
        parts = [p[:-1] + "a" if p.endswith("o") else p for p in parts]
    return " ".join(parts)


def _number_to_words(n: int, lang: str, *, feminine: bool = False) -> str:
    if lang == "en":
        return number_to_words_en(n)
    if lang == "es":
        return number_to_words_es(n, feminine=feminine)
    return number_to_words_pt(n, feminine=feminine)


_MAX_SAFE_INT_DIGITS = 18
_MAX_DIGIT_BY_DIGIT_LEN = 24
_MAX_SINGLE_PASS_CHARS = 8192


def _safe_int(raw: str, *, max_digits: int = _MAX_SAFE_INT_DIGITS) -> int | None:
    """Parse an ASCII non-negative integer bounded by ``max_digits`` without raising ValueError."""
    s = raw.strip()
    if not s or len(s) > max_digits or not s.isascii() or not s.isdigit():
        return None
    return int(s)


def _long_number_spoken(lang: str) -> str:
    if lang == "en":
        return "long number"
    if lang == "es":
        return "número largo"
    return "número longo"


def _digits_to_words(digits: str, lang: str) -> str:
    table = _EN_DIGITS if lang == "en" else (_ES_DIGITS if lang == "es" else _PT_DIGITS)
    return " ".join(table[int(ch)] for ch in digits if ch.isdigit())


def _decimal_to_words(
    int_val: int,
    frac_str: str,
    lang: str,
    *,
    negative: bool = False,
) -> str:
    minus_word = "minus" if lang == "en" else "menos"
    prefix = f"{minus_word} " if negative else ""
    int_words = _number_to_words(abs(int_val), lang)

    # Cap pathological fractional strings to avoid DoS output explosion (M9/M10).
    bounded_frac = frac_str[:12]

    if lang == "en":
        frac_words = _digits_to_words(bounded_frac, "en")
        return f"{prefix}{int_words} point {frac_words}"

    sep = "coma" if lang == "es" else "vírgula"
    zero_word = "cero" if lang == "es" else "zero"
    # Preserve leading zeros in fractional part (e.g. 3,05 -> "três vírgula zero cinco").
    leading_zeros = len(bounded_frac) - len(bounded_frac.lstrip("0"))
    rest = bounded_frac[leading_zeros:]
    if not rest:
        frac_words = " ".join([zero_word] * len(bounded_frac))
    elif len(bounded_frac) >= 4:
        frac_words = _digits_to_words(bounded_frac, lang)
    elif leading_zeros > 0:
        z_prefix = " ".join([zero_word] * leading_zeros)
        rest_val = _safe_int(rest)
        frac_words = (
            f"{z_prefix} {_number_to_words(rest_val, lang)}"
            if rest_val is not None
            else _digits_to_words(bounded_frac, lang)
        )
    else:
        rest_val = _safe_int(rest)
        frac_words = (
            _number_to_words(rest_val, lang)
            if rest_val is not None
            else _digits_to_words(bounded_frac, lang)
        )
    return f"{prefix}{int_words} {sep} {frac_words}"


def _parse_quantity_raw(raw: str, lang: str) -> tuple[int | None, str | None]:
    """Parse a numeric quantity string into ``(int_val, dec_str)`` respecting PT/ES vs EN thousands (M1).

    - Leading zero before a dot (``0.500``, ``0.001``) is ALWAYS decimal, never thousands.
    - In PT/ES, ``1.500`` / ``1.024`` (integer part >= 1 without leading zero and 3-digit
      dot groups) is thousands, while ``2.4`` / ``2.45`` is decimal.
    - In EN, ``1,500`` / ``1,024`` (3-digit comma groups, integer part >= 1) is thousands,
      while ``1.500`` / ``2.4`` is decimal.
    """
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            int_s, dec_s = raw.rsplit(",", 1)
            int_s = int_s.replace(".", "")
        else:
            int_s, dec_s = raw.rsplit(".", 1)
            int_s = int_s.replace(",", "")
        return _safe_int(int_s), dec_s

    if "." in raw:
        parts = raw.split(".")
        if (
            lang != "en"
            and len(parts[0]) <= 3
            and not parts[0].startswith("0")
            and all(len(p) == 3 for p in parts[1:])
        ):
            return _safe_int("".join(parts)), None
        return _safe_int(parts[0]), parts[1]

    if "," in raw:
        parts = raw.split(",")
        if (
            lang == "en"
            and len(parts[0]) <= 3
            and not parts[0].startswith("0")
            and all(len(p) == 3 for p in parts[1:])
        ):
            return _safe_int("".join(parts)), None
        return _safe_int(parts[0]), parts[1]

    return _safe_int(raw), None


# ---------------------------------------------------------------------------
# Compiled regexes for markdown, URLs, paths, and strict_spoken rules
# ---------------------------------------------------------------------------

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_UNCLOSED_FENCED_CODE_RE = re.compile(r"```[\s\S]*$", re.MULTILINE)
_MD_IMAGE_RE = re.compile(r"!\[[^\[\]\n]{0,500}\]\([^()\n]{0,2000}\)")
_MD_LINK_RE = re.compile(
    r"\[([^\[\]\n]{1,500})\]\((?:https?://|www\.|/|#|mailto:)[^()\s]{0,2000}\)"
)
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>)\]]{1,2000}", re.IGNORECASE)
_MD_HEADING_RE = re.compile(r"(?m)^\s*#{1,6}\s+")
_MD_BLOCKQUOTE_RE = re.compile(r"(?m)^\s*>\s+")
_MD_BULLET_RE = re.compile(r"(?m)^\s*[-*•]\s+")
_MD_HR_RE = re.compile(r"(?m)^\s*[-*_]{3,}\s*$")
_MD_BOLD_STAR_RE = re.compile(r"\*\*([^*\n]{1,1000})\*\*")
_MD_BOLD_UNDER_RE = re.compile(r"__([^_\n]{1,1000})__")
_MD_STRIKE_RE = re.compile(r"~~([^~\n]{1,1000})~~")
_MD_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*([^*\n]{1,1000})\*(?!\*)")
_MD_ITALIC_UNDER_RE = re.compile(r"(?<!\w)_([^_\n]{1,1000})_(?!\w)")
_MD_INLINE_CODE_RE = re.compile(r"`([^`\n]{1,1000})`")

# Restrict residual HTML/XML tag stripping to real HTML / Orin XML tag names with optional
# well-formed attributes so math like `a<b e c>d` and generics like `List<String>` are never eaten (M5).
_KNOWN_HTML_TAG_NAMES = (
    "a|abbr|article|aside|audio|b|blockquote|body|br|button|canvas|caption|cite|code|"
    "col|colgroup|data|dd|del|details|dfn|dialog|div|dl|dt|em|embed|fieldset|figcaption|"
    "figure|footer|form|h[1-6]|head|header|hr|html|i|iframe|img|input|ins|kbd|label|"
    "legend|li|link|main|mark|menu|meta|nav|noscript|object|ol|optgroup|option|output|"
    "p|param|picture|pre|progress|q|rp|rt|ruby|s|samp|script|section|select|small|"
    "source|span|strong|style|sub|summary|sup|svg|table|tbody|td|template|textarea|"
    "tfoot|th|thead|time|title|tr|track|u|ul|var|video|wbr|"
    "speak|thinking|tool_call|tool_result|system-reminder"
)
_HTML_ATTR_RE_PART = (
    r"(?:\s+(?:[a-zA-Z_:][\w:.-]{0,40}\s*=\s*(?:\"[^\"]{0,300}\"|'[^']{0,300}'|[^\s\"'=<>`]{1,200})"
    r"|(?:disabled|checked|readonly|hidden|selected|controls|autoplay|loop|muted|async|defer|open|required|multiple)\b)){0,12}"
)
_RESIDUAL_HTML_TAG_RE = re.compile(
    rf"(?<!\w)<(?:(?:{_KNOWN_HTML_TAG_NAMES}){_HTML_ATTR_RE_PART}\s*/?)>"
    rf"|</\s*(?:{_KNOWN_HTML_TAG_NAMES})\s*>"
    rf"|<(?:\s*(?:br|hr)\s*/?)>",
    re.IGNORECASE,
)

# Spaced comparisons `<` and `>` converted before HTML tag stripping (M5)
_SPACED_LT_RE = re.compile(r"(?:^|(?<=\s))<(?=\s)")
_SPACED_GT_RE = re.compile(r"(?<=\s)>(?=\s|$)")
# Generic type syntax such as `List<String>` or `Map<String, Int>` (M5)
_GENERIC_TYPE_RE = re.compile(
    r"(?<=[A-Za-z_]\w)<([A-Za-z_]\w{0,40}(?:\s*,\s*[A-Za-z_]\w{0,40}){0,4})>"
)

# Known file extensions for strong file path detection (H2)
_KNOWN_FILE_EXTENSIONS: frozenset[str] = frozenset(
    {
        "py",
        "pyi",
        "ts",
        "tsx",
        "js",
        "jsx",
        "mjs",
        "cjs",
        "json",
        "jsonl",
        "md",
        "mdx",
        "yaml",
        "yml",
        "toml",
        "ini",
        "cfg",
        "conf",
        "env",
        "css",
        "scss",
        "less",
        "html",
        "htm",
        "xml",
        "svg",
        "txt",
        "log",
        "csv",
        "tsv",
        "sql",
        "sqlite",
        "db",
        "sh",
        "bash",
        "zsh",
        "ps1",
        "bat",
        "cmd",
        "pdf",
        "doc",
        "docx",
        "xls",
        "xlsx",
        "ppt",
        "pptx",
        "wav",
        "mp3",
        "ogg",
        "flac",
        "m4a",
        "mp4",
        "mkv",
        "webm",
        "avi",
        "png",
        "jpg",
        "jpeg",
        "gif",
        "webp",
        "ico",
        "bmp",
        "onnx",
        "pt",
        "pth",
        "bin",
        "safetensors",
        "gguf",
        "whl",
        "exe",
        "dll",
        "so",
        "dylib",
        "app",
        "dmg",
        "zip",
        "tar",
        "gz",
        "7z",
        "c",
        "h",
        "cpp",
        "hpp",
        "rs",
        "go",
        "java",
        "kt",
        "rb",
        "php",
        "swift",
        "lock",
        "spec",
    }
)

# Bounded file path candidate matcher (H2 + M10 ReDoS-safe; exclude `<` before `/` so `</b>` is never matched)
_FILE_PATH_RE = re.compile(
    r"(?<![\w:/\\<])(?:"
    r"(?:[A-Za-z]:|\.\.?|~)?(?:[/\\][A-Za-z0-9_.-]{1,80}){1,20}"
    r"|(?:[A-Za-z0-9_.-]{1,80}[/\\]){1,20}[A-Za-z0-9_.-]{1,80}"
    r")(?![\w/\\])"
)
_WINDOWS_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:[/\\]")
_WORD_SLASH_RE = re.compile(r"(?<=[A-Za-zÀ-ÿ])/(?=[A-Za-zÀ-ÿ])")

# Currency with large scale words (must run before compact & plain currency).
# Notice `(?:(?P<sign>[-−+])\s*)?` so whitespace before symbol is ONLY consumed when a sign is present (C1).
_CURRENCY_SCALED_PT_RE = re.compile(
    r"(?<!\w)(?:(?P<sign>[-−+])\s*)?(?P<sym>R\$|US\$|\$|€|£)\s*"
    r"(?P<num>\d{1,3}(?:\.\d{3}){1,5}|\d{1,15})(?:(?P<sep>[,.])(?P<dec>\d{1,6}))?\s+"
    r"(?P<scale>milhões|milhão|bilhões|bilhão|trilhões|trilhão|mil)\b",
    re.IGNORECASE,
)
_CURRENCY_SCALED_EN_RE = re.compile(
    r"(?<!\w)(?:(?P<sign>[-−+])\s*)?(?P<sym>R\$|US\$|\$|€|£)\s*"
    r"(?P<num>\d{1,3}(?:,\d{3}){1,5}|\d{1,15})(?:\.(?P<dec>\d{1,6}))?\s+"
    r"(?P<scale>thousand|million|billion|trillion)\b",
    re.IGNORECASE,
)
_CURRENCY_SCALED_ES_RE = re.compile(
    r"(?<!\w)(?:(?P<sign>[-−+])\s*)?(?P<sym>R\$|US\$|\$|€|£)\s*"
    r"(?P<num>\d{1,3}(?:\.\d{3}){1,5}|\d{1,15})(?:(?P<sep>[,.])(?P<dec>\d{1,6}))?\s+"
    r"(?P<scale>millones|millón|mil millones|mil)\b",
    re.IGNORECASE,
)

# Currency with compact scale suffix: R$ 10k | R$ 1.5M | $10K | R$ 2B (H3 + C1)
_CURRENCY_COMPACT_RE = re.compile(
    r"(?<!\w)(?:(?P<sign>[-−+])\s*)?(?P<sym>R\$|US\$|\$|€|£)\s*"
    r"(?P<num>\d{1,15})(?:(?P<sep>[,.])(?P<dec>\d{1,6}))?(?P<scale>[kKMB])\b"
)

# Plain currency: R$ 1.250,50 | US$ 49,90 | $49.90 | € 100 | £ 50 (C1 + M9)
_CURRENCY_PLAIN_RE = re.compile(
    r"(?<!\w)(?:(?P<sign>[-−+])\s*)?(?P<sym>R\$|US\$|\$|€|£)\s*"
    r"(?P<raw>\d{1,3}(?:[.,]\d{3}){1,5}(?:[.,]\d{1,2})?|\d{1,15}(?:[.,]\d{1,2})?)\b"
)

# Dates & quarters
_QUARTER_RE = re.compile(r"\bQ([1-4])\s*[/\-]\s*(\d{4})\b", re.IGNORECASE)
_DATE_RANGE_PT_RE = re.compile(
    r"\b(\d{1,2})\s+a\s+(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b",
    re.IGNORECASE,
)
_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_DMY_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_DATE_DM_RE = re.compile(
    r"(?P<ctx>(?:\b(?:dia|em|até|desde|de|a|para|no|na)\s+))?(?<!\d/)\b(?P<day>\d{1,2})/(?P<month>\d{1,2})\b(?!/\d)",
    re.IGNORECASE,
)

# Phones, CPFs, CNPJs, CEPs, and numeric ranges (H1)
_CPF_RE = re.compile(r"\b(\d{3})\.(\d{3})\.(\d{3})-(\d{2})\b")
_CNPJ_RE = re.compile(r"\b(\d{2})\.(\d{3})\.(\d{3})/(\d{4})-(\d{2})\b")
_PHONE_PARENS_RE = re.compile(
    r"(?:(?P<cc>\+\d{1,3})\s*)?\((?P<ddd>\d{2,3})\)\s*(?P<p1>\d{4,5})[-\s](?P<p2>\d{4})\b"
)
# Only 5+4 mobile phones without DDD unconditionally; 4+4 requires explicit phone context (H1).
_PHONE_DASH_RE = re.compile(r"\b(?P<p1>\d{5})-(?P<p2>\d{4})\b")
_PHONE_CONTEXT_4_4_RE = re.compile(
    r"(?P<ctx>\b(?:telefone|tel\.?|fone|celular|cel\.?|whatsapp|ramal|ligue|ligar|contato|phone|call|teléfono|llamar)\s*:?\s*)"
    r"(?P<p1>\d{4})-(?P<p2>\d{4})\b",
    re.IGNORECASE,
)
_CEP_RE = re.compile(r"\b(?P<p1>\d{5})-(?P<p2>\d{3})\b")
_NUMERIC_RANGE_RE = re.compile(
    r"(?<![\w.,:/-])(?P<a>\d{1,6})[-–](?P<b>\d{1,6})(?![\d.,:/-])"
)

# Hosts/ports, IPv4, versions (M10 bounded)
_HOST_PORT_RE = re.compile(
    r"\b(?P<host>localhost|(?:\d{1,3}\.){3}\d{1,3}|[a-zA-Z0-9-]{1,63}(?:\.[a-zA-Z0-9-]{1,63}){1,10}):(?P<port>\d{2,5})\b"
)
_IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
_VERSION_V_RE = re.compile(r"\bv(\d{1,6}(?:\.\d{1,6}){1,5})\b", re.IGNORECASE)
_SEMVER_RE = re.compile(r"(?<!\d\.)\b(\d{1,6})\.(\d{1,6})\.(\d{1,6})(?:\.(\d{1,6}))?\b(?!\.\d)")

# Times & durations (M1 + M9)
_TIME_HMS_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d):([0-5]\d)\b")
_TIME_HM_COLON_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_TIME_H_RE = re.compile(r"\b([01]?\d|2[0-4])h(?:([0-5]\d)(?:min)?)?\b", re.IGNORECASE)
_QUANTITY_NUM_PART = (
    r"\d{1,3}(?:\.\d{3}){1,5}(?:,\d{1,6})?"
    r"|\d{1,3}(?:,\d{3}){1,5}(?:\.\d{1,6})?"
    r"|\d{1,15}(?:[.,]\d{1,6})?"
)
_DURATION_RE = re.compile(
    rf"(?<!\w)(?P<sign>[-−+])?(?P<raw>{_QUANTITY_NUM_PART})\s*(?P<unit>ms|min|seg|s)\b"
)

# Percentages (C1 whitespace-safe + M1 + M9)
_PERCENT_RE = re.compile(
    rf"(?<!\w)(?:(?P<sign>[-−+])\s*)?(?P<raw>{_QUANTITY_NUM_PART})\s*%"
)

# Technical units & compact scales (M1 + M9)
_TEMP_RE = re.compile(
    rf"(?<!\w)(?P<sign>[-−+])?(?P<raw>{_QUANTITY_NUM_PART})\s*°\s*(?P<scale>[CF])\b"
)
_TECH_UNIT_RE = re.compile(
    rf"(?<!\w)(?P<sign>[-−+])?(?P<raw>{_QUANTITY_NUM_PART})\s*"
    r"(?P<unit>GHz|MHz|kHz|Hz|Gbps|Mbps|kbps|TB|GB|MB|KB|km|cm|mm|kg|ml)\b"
)
_COMPACT_SCALE_RE = re.compile(
    r"(?<!\w)(?P<sign>[-−+])?(?P<int>\d{1,15})(?:[.,](?P<dec>\d{1,6}))?(?P<scale>[MBK]|k)\b"
)

# Ordinals, degrees, fractions, multipliers, contextual Roman numerals (M4 + M6 + M9)
_ORDINAL_PT_ES_RE = re.compile(r"\b(\d{1,4})([ºª])")
_DEGREE_BARE_RE = re.compile(r"(?<!\w)(?P<sign>[-−+])?(?P<num>\d{1,4})°")
_DEGREE_CONTEXT_WORDS: frozenset[str] = frozenset(
    {
        "ângulo",
        "angulo",
        "ângulos",
        "angulos",
        "inclinação",
        "inclinacao",
        "rotação",
        "rotacao",
        "curva",
        "latitude",
        "longitude",
        "norte",
        "sul",
        "leste",
        "oeste",
        "temperatura",
        "calor",
        "frio",
        "máxima",
        "maxima",
        "mínima",
        "minima",
        "termômetro",
        "termometro",
        "febre",
        "sensação",
        "sensacao",
        "clima",
        "previsão",
        "previsao",
        "faz",
        "fazendo",
        "abaixo",
        "acima",
        "grau",
        "graus",
        "celsius",
        "fahrenheit",
        "kelvin",
        "inclinación",
        "rotación",
        "ángulo",
        "grados",
        "grado",
    }
)
_ORDINAL_EN_RE = re.compile(r"\b(\d{1,6})(?:st|nd|rd|th)\b", re.IGNORECASE)
_FRACTION_RE = re.compile(r"(?<!\d/)\b(\d{1,2})/(\d{1,2})\b(?!/\d)")
_MULTIPLIER_RE = re.compile(
    r"(?<!\w)(?P<int>\d{1,15})(?:[.,](?P<dec>\d{1,6}))?\s*[x×]\b",
    re.IGNORECASE,
)
# Single-letter Romans restricted to I, V, X; L, C, D, M require 2+ letters (M4).
_ROMAN_CONTEXT_RE = re.compile(
    r"\b(?P<ctx>século|seculo|capítulo|capitulo|fase|parte|volume|tomo|ato|"
    r"nível|nivel|etapa|versão|versao|papa|dom|rei|rainha|trimestre|"
    r"century|chapter|phase|part|volume|act|level|stage|"
    r"siglo|capítulo|fase|parte|volumen|nivel|etapa)\s+"
    r"(?P<roman>[IVX]|[IVXLCDM]{2,7})\b",
    re.IGNORECASE,
)

# Standalone numbers: thousands+decimal, thousands, decimal, integer (M1: leading group [1-9], M9/M10 bounded)
_PT_THOUSANDS_DEC_RE = re.compile(
    r"(?<!\w)(?P<sign>[-−])?(?P<int>[1-9]\d{0,2}(?:\.\d{3}){1,5}),(?P<dec>\d{1,12})\b"
)
_PT_THOUSANDS_RE = re.compile(
    r"(?<!\w)(?P<sign>[-−])?(?P<int>[1-9]\d{0,2}(?:\.\d{3}){1,5})\b(?!\.\d)"
)
_EN_THOUSANDS_DEC_RE = re.compile(
    r"(?<!\w)(?P<sign>[-−])?(?P<int>[1-9]\d{0,2}(?:,\d{3}){1,5})\.(?P<dec>\d{1,12})\b"
)
_EN_THOUSANDS_RE = re.compile(
    r"(?<!\w)(?P<sign>[-−])?(?P<int>[1-9]\d{0,2}(?:,\d{3}){1,5})\b(?!,\d)"
)
_DECIMAL_RE = re.compile(r"(?<!\w)(?P<sign>[-−])?(?P<int>\d{1,18})[,.](?P<dec>\d{1,12})\b")
_INTEGER_RE = re.compile(r"(?<!\w)(?P<sign>[-−])?(?P<num>\d+)\b")
_EMBEDDED_DIGITS_RE = re.compile(r"\d+")
_FOLLOWING_TWO_WORDS_RE = re.compile(r"\s+([A-Za-zÀ-ÿ]+)(?:\s+([A-Za-zÀ-ÿ]+))?")

# Feminine nouns in PT-BR that trigger feminine agreement for preceding cardinal numbers (M2)
_PT_FEMININE_NOUNS: frozenset[str] = frozenset(
    {
        "aba",
        "abas",
        "aula",
        "aulas",
        "chamada",
        "chamadas",
        "chave",
        "chaves",
        "compra",
        "compras",
        "conexão",
        "conexões",
        "conta",
        "contas",
        "conversa",
        "conversas",
        "década",
        "décadas",
        "demanda",
        "demandas",
        "estrela",
        "estrelas",
        "etapa",
        "etapas",
        "fase",
        "fases",
        "fatura",
        "faturas",
        "frase",
        "frases",
        "hora",
        "horas",
        "integração",
        "integrações",
        "libra",
        "libras",
        "linha",
        "linhas",
        "mensagem",
        "mensagens",
        "meta",
        "metas",
        "nota",
        "notas",
        "opção",
        "opções",
        "página",
        "páginas",
        "palavra",
        "palavras",
        "parcela",
        "parcelas",
        "parte",
        "partes",
        "pasta",
        "pastas",
        "pergunta",
        "perguntas",
        "pessoa",
        "pessoas",
        "regra",
        "regras",
        "resposta",
        "respostas",
        "rota",
        "rotas",
        "semana",
        "semanas",
        "sessão",
        "sessões",
        "tabela",
        "tabelas",
        "taxa",
        "taxas",
        "tela",
        "telas",
        "venda",
        "vendas",
        "vez",
        "vezes",
        "voz",
        "vozes",
    }
)

_MONTHS_PT = (
    "",
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)
_MONTHS_EN = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_MONTHS_ES = (
    "",
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)

# Abbreviations per language (compiled into one regex per language for < 2ms speed)
_ABBREVIATIONS_PT: dict[str, str] = {
    "p. ex.": "por exemplo",
    "p.ex.": "por exemplo",
    "e.u.a.": "Estados Unidos",
    "aprox.": "aproximadamente",
    "profa.": "professora",
    "srta.": "senhorita",
    "prof.": "professor",
    "págs.": "páginas",
    "pags.": "páginas",
    "ltda.": "limitada",
    "máx.": "máximo",
    "mín.": "mínimo",
    "pág.": "página",
    "pag.": "página",
    "sra.": "senhora",
    "dra.": "doutora",
    "eng.": "engenheiro",
    "etc.": "etcétera",
    "obs.": "observação",
    "tel.": "telefone",
    "cel.": "celular",
    "n.º": "número",
    "sr.": "senhor",
    "dr.": "doutor",
    "av.": "avenida",
    "ex.": "exemplo",
    "vs.": "versus",
    "nº": "número",
    "n°": "número",
}

_ABBREVIATIONS_EN: dict[str, str] = {
    "approx.": "approximately",
    "prof.": "professor",
    "mrs.": "missus",
    "etc.": "et cetera",
    "ave.": "avenue",
    "e.g.": "for example",
    "i.e.": "that is",
    "mr.": "mister",
    "dr.": "doctor",
    "vs.": "versus",
}

_ABBREVIATIONS_ES: dict[str, str] = {
    "p. ej.": "por ejemplo",
    "p.ej.": "por ejemplo",
    "aprox.": "aproximadamente",
    "profa.": "profesora",
    "srta.": "señorita",
    "prof.": "profesor",
    "máx.": "máximo",
    "mín.": "mínimo",
    "sra.": "señora",
    "dra.": "doctora",
    "etc.": "etcétera",
    "obs.": "observación",
    "tel.": "teléfono",
    "n.º": "número",
    "sr.": "señor",
    "dr.": "doctor",
    "av.": "avenida",
    "ej.": "ejemplo",
    "vs.": "versus",
    "nº": "número",
    "n°": "número",
}

# Contextual / case-sensitive abbreviations (M3):
# - `max.`/`min.` expanded when lowercase, OR capitalized only when followed by a number/currency.
# - `No.` in EN expanded ONLY when followed by a digit (`No. 5`).
_CTX_MAX_MIN_DIGIT_RE = re.compile(
    r"(?<!\w)(max|min)\.(?=\s*(?:[+\-−]|R\$|US\$|\$|€|£)?\d)",
    re.IGNORECASE,
)
_LOWER_MAX_MIN_RE = re.compile(r"(?<!\w)(max|min)\.(?!\w)")
_CTX_EN_NO_DIGIT_RE = re.compile(r"(?<!\w)no\.(?=\s*\d)", re.IGNORECASE)


def _compile_abbrev_re(mapping: dict[str, str]) -> re.Pattern[str]:
    ordered = sorted(mapping, key=len, reverse=True)
    return re.compile(
        r"(?<!\w)(" + "|".join(re.escape(k) for k in ordered) + r")(?!\w)",
        re.IGNORECASE,
    )


_ABBREV_RE_PT = _compile_abbrev_re(_ABBREVIATIONS_PT)
_ABBREV_RE_EN = _compile_abbrev_re(_ABBREVIATIONS_EN)
_ABBREV_RE_ES = _compile_abbrev_re(_ABBREVIATIONS_ES)

# Technical acronyms (case-sensitive word-bounded)
_TECH_ACRONYMS_PT: dict[str, str] = {
    "HTTPS": "agá tê tê pê ésse",
    "HTTP": "agá tê tê pê",
    "CNPJs": "cê êne pê jotas",
    "CNPJ": "cê êne pê jota",
    "VRAM": "vê rã",
    "ONNX": "ônix",
    "CUDA": "cuda",
    "JSON": "jeison",
    "HTML": "agá tê ême éle",
    "APIs": "á pê is",
    "API": "á pê i",
    "URLs": "u érre éles",
    "URL": "u érre éle",
    "CPFs": "cê pê éfes",
    "CPF": "cê pê éfe",
    "PDFs": "pê dê éfes",
    "PDF": "pê dê éfe",
    "MCPs": "ême cê pês",
    "MCP": "ême cê pê",
    "LLMs": "éle éle êmes",
    "LLM": "éle éle ême",
    "GPUs": "gê pê us",
    "GPU": "gê pê u",
    "CPUs": "cê pê us",
    "CPU": "cê pê u",
    "SQL": "ésse quê éle",
    "STT": "ésse tê tê",
    "TTS": "tê tê ésse",
    "VAD": "vê á dê",
    "RAM": "rã",
    "CSS": "cê ésse ésse",
    "CLI": "cê éle i",
    "SDK": "ésse dê cá",
    "SSH": "ésse ésse agá",
    "DNS": "dê êne ésse",
    "PCM": "pê cê ême",
    "EOU": "ê ó u",
}

_TECH_ACRONYMS_ES: dict[str, str] = {
    "HTTPS": "hache te te pe ese",
    "HTTP": "hache te te pe",
    "SQL": "ese cu ele",
    "API": "a pe i",
    "URL": "u erre ele",
    "GPU": "ge pe u",
    "CPU": "ce pe u",
    "LLM": "ele ele eme",
    "STT": "ese te te",
    "TTS": "te te ese",
    "VAD": "uve a de",
    "PDF": "pe de efe",
    "MCP": "eme ce pe",
    "VRAM": "uve ram",
    "JSON": "yeison",
    "ONNX": "ónix",
    "CUDA": "cuda",
}

_ACRONYM_RE_PT = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_TECH_ACRONYMS_PT, key=len, reverse=True)) + r")\b"
)
_ACRONYM_RE_ES = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_TECH_ACRONYMS_ES, key=len, reverse=True)) + r")\b"
)

_SYMBOLS_PT: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r">=|≥"), " maior ou igual a "),
    (re.compile(r"<=|≤"), " menor ou igual a "),
    (re.compile(r"!=|≠"), " diferente de "),
    (re.compile(r"≈"), " aproximadamente "),
    (re.compile(r"→|->"), " para "),
    (re.compile(r"←"), " de "),
    (re.compile(r"<"), " menor que "),
    (re.compile(r">"), " maior que "),
    (re.compile(r"&"), " e "),
    (re.compile(r"="), " igual a "),
    (re.compile(r"(?<=\s)\+(?=\s|\w)"), " mais "),
)
_SYMBOLS_EN: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r">=|≥"), " greater than or equal to "),
    (re.compile(r"<=|≤"), " less than or equal to "),
    (re.compile(r"!=|≠"), " not equal to "),
    (re.compile(r"≈"), " approximately "),
    (re.compile(r"→|->"), " to "),
    (re.compile(r"←"), " from "),
    (re.compile(r"<"), " less than "),
    (re.compile(r">"), " greater than "),
    (re.compile(r"&"), " and "),
    (re.compile(r"="), " equals "),
    (re.compile(r"(?<=\s)\+(?=\s|\w)"), " plus "),
)
_SYMBOLS_ES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r">=|≥"), " mayor o igual que "),
    (re.compile(r"<=|≤"), " menor o igual que "),
    (re.compile(r"!=|≠"), " distinto de "),
    (re.compile(r"≈"), " aproximadamente "),
    (re.compile(r"→|->"), " a "),
    (re.compile(r"←"), " de "),
    (re.compile(r"<"), " menor que "),
    (re.compile(r">"), " mayor que "),
    (re.compile(r"&"), " y "),
    (re.compile(r"="), " igual a "),
    (re.compile(r"(?<=\s)\+(?=\s|\w)"), " más "),
)

_MULTI_SPACE_RE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,!?;:])")
_EMPTY_PARENS_RE = re.compile(r"\(\s*\)")


# ---------------------------------------------------------------------------
# Rule helpers
# ---------------------------------------------------------------------------


_DETECT_PT_DIACRITIC_RE = re.compile(r"[ãõçâêôà]", re.IGNORECASE)
_DETECT_ES_DIACRITIC_RE = re.compile(r"[ñ¿¡]", re.IGNORECASE)
_DETECT_PT_WORD_RE = re.compile(
    r"\b(?:você|vocês|não|olá|oi|estou|estão|também|isso|aqui|então|obrigado|obrigada|tudo|agora|hoje|muito|mais|com|são|pelo|pela|dos|das|uma|um|depois|ainda|sempre|nosso|nossa|bem)\b",
    re.IGNORECASE,
)
_DETECT_ES_WORD_RE = re.compile(
    r"\b(?:hola|cómo|estás|también|gracias|pero|aquí|buenos|buenas|mañana|usted|ustedes|nosotros|esto|estos|estas|muy|más|ahora|hoy|estoy|tengo|tiene|quiero|necesito|dónde|cuándo|quién|aunque|además)\b",
    re.IGNORECASE,
)
_DETECT_EN_WORD_RE = re.compile(
    r"\b(?:the|and|you|your|are|how|that|this|with|from|have|has|was|were|will|would|could|should|hello|please|thank|thanks|today|what|where|when|why|who|not|but|for|can|about|there|their|they|our|good|morning|sorry|yes)\b",
    re.IGNORECASE,
)


def detect_text_language(
    text: str,
    *,
    fallback: str = "pt",
) -> Literal["pt", "en", "es"]:
    """Lightweight deterministic language detector for TTS normalization (`pt`, `en`, `es`)."""
    fb = _resolve_lang(fallback)
    sample = str(text or "").strip()
    if not sample:
        return fb

    pt_score = 3 * len(_DETECT_PT_DIACRITIC_RE.findall(sample)) + 2 * len(_DETECT_PT_WORD_RE.findall(sample))
    es_score = 3 * len(_DETECT_ES_DIACRITIC_RE.findall(sample)) + 2 * len(_DETECT_ES_WORD_RE.findall(sample))
    en_score = 2 * len(_DETECT_EN_WORD_RE.findall(sample))

    best = max(pt_score, es_score, en_score)
    if best == 0:
        return fb
    if en_score == best and en_score > pt_score and en_score > es_score:
        return "en"
    if es_score == best and es_score > pt_score and es_score >= en_score:
        return "es"
    if pt_score == best and pt_score >= es_score and pt_score >= en_score:
        return "pt"
    return fb


def _resolve_lang(lang: str) -> Literal["pt", "en", "es"]:
    clean = (lang or "pt").strip().lower().replace("_", "-")
    if clean.startswith("en"):
        return "en"
    if clean.startswith("es"):
        return "es"
    return "pt"


def _strip_url_preserving_punct(match: re.Match[str]) -> str:
    raw = match.group(0)
    trailing = ""
    while raw and raw[-1] in ".,!?;:":
        trailing = raw[-1] + trailing
        raw = raw[:-1]
    return trailing


def _is_strong_file_path(raw: str) -> bool:
    """Return True only when ``raw`` has strong filesystem-path signals (H2).

    Prevents slash-separated enumerations like ``CI/CD/DevOps``, ``Sim/Não/Talvez``,
    ``TCP/IP/UDP``, and ``Read/Write/Execute`` from being truncated to their last token.
    """
    if not any(ch.isalpha() for ch in raw):
        return False
    segments = [s for s in re.split(r"[/\\]+", raw) if s and s not in (".", "..", "~")]
    if not segments:
        return False
    leaf = segments[-1]
    has_known_ext = (
        "." in leaf
        and not leaf.startswith(".")
        and leaf.rsplit(".", 1)[1].lower() in _KNOWN_FILE_EXTENSIONS
    )
    if raw.startswith(("./", "../", "~/")) or "\\" in raw or _WINDOWS_DRIVE_PREFIX_RE.match(raw):
        return True
    if raw.startswith("/"):
        return len(segments) >= 2 or has_known_ext
    if len(segments) < 2:
        return False
    if has_known_ext:
        return True
    if (
        len(segments) >= 3
        and all(s == s.lower() for s in segments)
        and any(("_" in s or "-" in s) for s in segments)
    ):
        return True
    return False


def _format_file_path(match: re.Match[str], lang: str) -> str:
    raw = match.group(0)
    trailing = ""
    while raw and raw[-1] in ".,;:":
        trailing = raw[-1] + trailing
        raw = raw[:-1]
    if not _is_strong_file_path(raw):
        return raw + trailing
    segments = [s for s in re.split(r"[/\\]+", raw) if s]
    if not segments:
        return raw + trailing
    leaf = segments[-1]
    dot_word = "dot" if lang == "en" else ("punto" if lang == "es" else "ponto")
    if "." in leaf and not leaf.startswith("."):
        stem, ext = leaf.rsplit(".", 1)
        clean_stem = re.sub(r"[_-]+", " ", stem).strip()
        if clean_stem and ext.isalnum():
            return f"{clean_stem} {dot_word} {ext}{trailing}"
    return f"{re.sub(r'[_-]+', ' ', leaf).strip()}{trailing}"


def _clean_markdown_and_links(text: str, lang: str, *, strict: bool = True) -> str:
    out = _MD_HEADING_RE.sub("", text)
    out = _MD_BLOCKQUOTE_RE.sub("", out)
    out = _MD_HR_RE.sub(" ", out)
    out = _MD_BULLET_RE.sub("", out)
    out = _MD_BOLD_STAR_RE.sub(r"\1", out)
    out = _MD_BOLD_UNDER_RE.sub(r"\1", out)
    out = _MD_STRIKE_RE.sub(r"\1", out)
    out = _MD_ITALIC_STAR_RE.sub(r"\1", out)
    out = _MD_ITALIC_UNDER_RE.sub(r"\1", out)
    out = _MD_INLINE_CODE_RE.sub(r"\1", out)
    out = _URL_RE.sub(_strip_url_preserving_punct, out)
    out = _FILE_PATH_RE.sub(lambda m: _format_file_path(m, lang), out)
    # Convert spaced `<` and `>` BEFORE HTML tag stripping so `a < b` / `c > d` are never eaten (M5).
    if strict and ("<" in out or ">" in out):
        lt_word = "less than" if lang == "en" else "menor que"
        gt_word = "greater than" if lang == "en" else ("mayor que" if lang == "es" else "maior que")
        out = _SPACED_LT_RE.sub(lt_word, out)
        out = _SPACED_GT_RE.sub(gt_word, out)
    out = _RESIDUAL_HTML_TAG_RE.sub(" ", out)
    if strict and "<" in out and ">" in out:
        out = _GENERIC_TYPE_RE.sub(r" \1", out)
    return out


def _apply_custom_pronunciations(
    text: str,
    custom_pronunciations: Mapping[str, str] | None,
) -> str:
    if not custom_pronunciations:
        return text
    out = text
    for term, spoken in sorted(
        custom_pronunciations.items(),
        key=lambda kv: len(kv[0]),
        reverse=True,
    ):
        clean_term = term.strip()
        if not clean_term:
            continue
        left = r"(?<!\w)" if clean_term[0].isalnum() else ""
        right = r"(?!\w)" if clean_term[-1].isalnum() else ""
        flags = 0 if (clean_term.isupper() and len(clean_term) <= 3) else re.IGNORECASE
        out = re.sub(left + re.escape(clean_term) + right, lambda _m, s=spoken: s, out, flags=flags)
    return out


def _currency_names(sym: str, lang: str) -> tuple[str, str, str, str, bool]:
    """Return (singular, plural, cent_singular, cent_plural, is_feminine)."""
    if lang == "en":
        if sym == "R$":
            return ("real", "reais", "centavo", "centavos", False)
        if sym == "€":
            return ("euro", "euros", "cent", "cents", False)
        if sym == "£":
            return ("pound", "pounds", "penny", "pence", False)
        return ("dollar", "dollars", "cent", "cents", False)
    if lang == "es":
        if sym == "R$":
            return ("real", "reales", "centavo", "centavos", False)
        if sym == "€":
            return ("euro", "euros", "céntimo", "céntimos", False)
        if sym == "£":
            return ("libra", "libras", "penique", "peniques", True)
        return ("dólar", "dólares", "centavo", "centavos", False)
    # PT-BR
    if sym == "R$":
        return ("real", "reais", "centavo", "centavos", False)
    if sym == "€":
        return ("euro", "euros", "centavo", "centavos", False)
    if sym == "£":
        return ("libra", "libras", "centavo", "centavos", True)
    return ("dólar", "dólares", "centavo", "centavos", False)


def _parse_currency_amount(raw: str, sym: str, lang: str) -> tuple[int, int] | None:
    """Parse integer and 2-digit cents from both PT/ES and EN currency formats safely."""
    _ = sym, lang
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            int_s, dec_s = raw.rsplit(",", 1)
            int_s = int_s.replace(".", "")
        else:
            int_s, dec_s = raw.rsplit(".", 1)
            int_s = int_s.replace(",", "")
        iv = _safe_int(int_s)
        cv = _safe_int(dec_s.ljust(2, "0")[:2])
        return (iv, cv) if (iv is not None and cv is not None) else None

    if "," in raw:
        parts = raw.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            iv = _safe_int(parts[0])
            cv = _safe_int(parts[1].ljust(2, "0")[:2])
            return (iv, cv) if (iv is not None and cv is not None) else None
        if not parts[0].startswith("0") and all(len(p) == 3 for p in parts[1:]):
            iv = _safe_int("".join(parts))
            return (iv, 0) if iv is not None else None
        iv = _safe_int(parts[0])
        cv = _safe_int(parts[1].ljust(2, "0")[:2])
        return (iv, cv) if (iv is not None and cv is not None) else None

    if "." in raw:
        parts = raw.split(".")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            iv = _safe_int(parts[0])
            cv = _safe_int(parts[1].ljust(2, "0")[:2])
            return (iv, cv) if (iv is not None and cv is not None) else None
        if not parts[0].startswith("0") and all(len(p) == 3 for p in parts[1:]):
            iv = _safe_int("".join(parts))
            return (iv, 0) if iv is not None else None
        iv = _safe_int(parts[0])
        cv = _safe_int(parts[1].ljust(2, "0")[:2])
        return (iv, cv) if (iv is not None and cv is not None) else None

    iv = _safe_int(raw)
    return (iv, 0) if iv is not None else None


def _replace_currencies(text: str, lang: str) -> str:
    if not any(ch in text for ch in ("$", "€", "£")):
        return text

    def _sign_prefix(sign: str | None) -> str:
        if sign in ("-", "−"):
            return "minus " if lang == "en" else "menos "
        if sign == "+":
            return "plus " if lang == "en" else ("más " if lang == "es" else "mais ")
        return ""

    # 1. Word-scaled currencies (e.g. R$ 2,5 milhões, $2.5 million)
    if lang == "pt":
        def _repl_scaled_pt(m: re.Match[str]) -> str:
            sym = m.group("sym")
            _sing, plural, _, _, is_fem = _currency_names(sym, "pt")
            int_val = _safe_int(m.group("num").replace(".", ""))
            if int_val is None:
                return m.group(0)
            dec = m.group("dec")
            scale = m.group("scale").lower()
            num_words = (
                _decimal_to_words(int_val, dec, "pt")
                if dec
                else number_to_words_pt(int_val, feminine=(is_fem and scale == "mil"))
            )
            prep = " " if scale == "mil" else " de "
            return f"{_sign_prefix(m.group('sign'))}{num_words} {scale}{prep}{plural}"

        out = _CURRENCY_SCALED_PT_RE.sub(_repl_scaled_pt, text)
    elif lang == "en":
        def _repl_scaled_en(m: re.Match[str]) -> str:
            sym = m.group("sym")
            _sing, plural, _, _, _fem = _currency_names(sym, "en")
            int_val = _safe_int(m.group("num").replace(",", ""))
            if int_val is None:
                return m.group(0)
            dec = m.group("dec")
            scale = m.group("scale").lower()
            num_words = (
                _decimal_to_words(int_val, dec, "en")
                if dec
                else number_to_words_en(int_val)
            )
            return f"{_sign_prefix(m.group('sign'))}{num_words} {scale} {plural}"

        out = _CURRENCY_SCALED_EN_RE.sub(_repl_scaled_en, text)
    else:
        def _repl_scaled_es(m: re.Match[str]) -> str:
            sym = m.group("sym")
            _sing, plural, _, _, is_fem = _currency_names(sym, "es")
            int_val = _safe_int(m.group("num").replace(".", ""))
            if int_val is None:
                return m.group(0)
            dec = m.group("dec")
            scale = m.group("scale").lower()
            num_words = (
                _decimal_to_words(int_val, dec, "es")
                if dec
                else number_to_words_es(int_val, feminine=(is_fem and scale == "mil"))
            )
            prep = " " if scale == "mil" else " de "
            return f"{_sign_prefix(m.group('sign'))}{num_words} {scale}{prep}{plural}"

        out = _CURRENCY_SCALED_ES_RE.sub(_repl_scaled_es, text)

    # 2. Compact-scaled currencies (H3: e.g. R$ 10k, R$ 1.5M, $10K, R$ 2B)
    def _repl_compact_currency(m: re.Match[str]) -> str:
        sym = m.group("sym")
        int_val = _safe_int(m.group("num"))
        if int_val is None:
            return m.group(0)
        dec = m.group("dec")
        scale_ch = m.group("scale")
        _sing, plural, _, _, is_fem = _currency_names(sym, lang)
        sign_p = _sign_prefix(m.group("sign"))
        is_singular = not dec and int_val == 1

        if lang == "en":
            scale_word = {"k": "thousand", "K": "thousand", "M": "million", "B": "billion"}[scale_ch]
            num_words = _decimal_to_words(int_val, dec, "en") if dec else number_to_words_en(int_val)
            return f"{sign_p}{num_words} {scale_word} {plural}"

        if lang == "es":
            if scale_ch in ("k", "K"):
                if is_singular:
                    return f"{sign_p}mil {plural}"
                num_words = (
                    _decimal_to_words(int_val, dec, "es")
                    if dec
                    else number_to_words_es(int_val, feminine=is_fem)
                )
                return f"{sign_p}{num_words} mil {plural}"
            if scale_ch == "M":
                if is_singular:
                    return f"{sign_p}un millón de {plural}"
                num_words = _decimal_to_words(int_val, dec, "es") if dec else number_to_words_es(int_val)
                return f"{sign_p}{num_words} millones de {plural}"
            num_words = _decimal_to_words(int_val, dec, "es") if dec else number_to_words_es(int_val)
            return f"{sign_p}{num_words} mil millones de {plural}"

        # PT-BR
        if scale_ch in ("k", "K"):
            if is_singular:
                return f"{sign_p}mil {plural}"
            num_words = (
                _decimal_to_words(int_val, dec, "pt")
                if dec
                else number_to_words_pt(int_val, feminine=is_fem)
            )
            return f"{sign_p}{num_words} mil {plural}"
        if scale_ch == "M":
            scale_word = "milhão" if is_singular else "milhões"
        else:
            scale_word = "bilhão" if is_singular else "bilhões"
        num_words = _decimal_to_words(int_val, dec, "pt") if dec else number_to_words_pt(int_val)
        return f"{sign_p}{num_words} {scale_word} de {plural}"

    out = _CURRENCY_COMPACT_RE.sub(_repl_compact_currency, out)

    # 3. Plain currencies (e.g. R$ 1.250,50 | $49.90 | € 100 | £ 50)
    def _repl_plain(m: re.Match[str]) -> str:
        sym = m.group("sym")
        raw = m.group("raw")
        parsed = _parse_currency_amount(raw, sym, lang)
        if parsed is None:
            return m.group(0)
        val, cents = parsed
        sing, plural, c_sing, c_plural, is_fem = _currency_names(sym, lang)
        conj = " and " if lang == "en" else (" con " if lang == "es" else " e ")
        parts: list[str] = []
        if val > 0 or cents == 0:
            unit = sing if val == 1 else plural
            val_words = _number_to_words(val, lang, feminine=is_fem)
            if lang == "es" and val == 1 and not is_fem:
                val_words = "un"
            prep = (
                " de "
                if lang in ("pt", "es") and val >= 1_000_000 and val % 1_000_000 == 0
                else " "
            )
            parts.append(f"{val_words}{prep}{unit}")
        if cents > 0:
            c_unit = c_sing if cents == 1 else c_plural
            c_words = _number_to_words(cents, lang)
            if lang == "es" and cents == 1:
                c_words = "un"
            parts.append(f"{c_words} {c_unit}")
        return f"{_sign_prefix(m.group('sign'))}{conj.join(parts)}"

    return _CURRENCY_PLAIN_RE.sub(_repl_plain, out)


def _format_day(day: int, lang: str) -> str:
    if lang == "en":
        return ordinal_to_words_en(day)
    if lang == "es":
        return "primero" if day == 1 else number_to_words_es(day)
    return "primeiro" if day == 1 else number_to_words_pt(day)


def _format_date_parts(day: int, month: int, year: int | None, lang: str) -> str:
    if lang == "en":
        m_name = _MONTHS_EN[month]
        d_word = _format_day(day, "en")
        if year is not None:
            return f"{m_name} {d_word}, {number_to_words_en(year)}"
        return f"{m_name} {d_word}"
    if lang == "es":
        m_name = _MONTHS_ES[month]
        d_word = _format_day(day, "es")
        if year is not None:
            return f"{d_word} de {m_name} de {number_to_words_es(year)}"
        return f"{d_word} de {m_name}"
    m_name = _MONTHS_PT[month]
    d_word = _format_day(day, "pt")
    if year is not None:
        return f"{d_word} de {m_name} de {number_to_words_pt(year)}"
    return f"{d_word} de {m_name}"


def _replace_dates(text: str, lang: str) -> str:
    out = text

    # 1. Quarters: Q1/2026..Q4/2026
    def _repl_quarter(m: re.Match[str]) -> str:
        q = int(m.group(1))
        y = int(m.group(2))
        if lang == "en":
            return f"{ordinal_to_words_en(q)} quarter of {number_to_words_en(y)}"
        if lang == "es":
            return f"{ordinal_to_words_es(q)} trimestre de {number_to_words_es(y)}"
        return f"{ordinal_to_words_pt(q)} trimestre de {number_to_words_pt(y)}"

    out = _QUARTER_RE.sub(_repl_quarter, out)

    # 2. Date ranges PT-BR/ES: 01 a 15/10 (optional /2026)
    if lang in ("pt", "es"):
        def _repl_range(m: re.Match[str]) -> str:
            d1, d2, mo = int(m.group(1)), int(m.group(2)), int(m.group(3))
            yr = int(m.group(4)) if m.group(4) else None
            if not (1 <= d1 <= 31 and 1 <= d2 <= 31 and 1 <= mo <= 12):
                return m.group(0)
            months = _MONTHS_ES if lang == "es" else _MONTHS_PT
            d1_w = _format_day(d1, lang)
            d2_w = _format_day(d2, lang)
            base = f"{d1_w} a {d2_w} de {months[mo]}"
            if yr is not None:
                return f"{base} de {_number_to_words(yr, lang)}"
            return base

        out = _DATE_RANGE_PT_RE.sub(_repl_range, out)

    # 3. ISO YYYY-MM-DD
    def _repl_iso(m: re.Match[str]) -> str:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not (1000 <= y <= 2999 and 1 <= mo <= 12 and 1 <= d <= 31):
            return m.group(0)
        return _format_date_parts(d, mo, y, lang)

    out = _DATE_ISO_RE.sub(_repl_iso, out)

    # 4. DD/MM/YYYY
    def _repl_dmy(m: re.Match[str]) -> str:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not (1 <= d <= 31 and 1 <= mo <= 12):
            return m.group(0)
        return _format_date_parts(d, mo, y, lang)

    out = _DATE_DMY_RE.sub(_repl_dmy, out)

    # 5. Short date DD/MM (disambiguated from fractions & ratings like 1/2, 3/4, 7/10, 10/10 — M8)
    _date_ctx_words = frozenset({"dia", "em", "até", "desde", "de", "no", "na"})

    def _repl_dm(m: re.Match[str]) -> str:
        ctx = m.group("ctx") or ""
        ctx_word = ctx.strip().lower()
        d_raw = m.group("day")
        mo_raw = m.group("month")
        d, mo = int(d_raw), int(mo_raw)
        if not (1 <= d <= 31 and 1 <= mo <= 12):
            return m.group(0)
        has_leading_zero = (len(d_raw) == 2 and d_raw.startswith("0")) or (
            len(mo_raw) == 2 and mo_raw.startswith("0")
        )
        has_date_ctx = ctx_word in _date_ctx_words
        # M8: `x/10` (`7/10`, `10/10`) without leading zero or date context is a rating/score, not October.
        if mo == 10 and 1 <= d <= 10 and not has_leading_zero and not has_date_ctx:
            return m.group(0)
        is_clear_date = (
            has_leading_zero
            or d >= 11
            or (mo >= 11 and (d >= 10 or has_date_ctx))
            or ctx_word == "dia"
            or (mo == 10 and has_date_ctx)
        )
        if not is_clear_date:
            return m.group(0)
        return f"{ctx}{_format_date_parts(d, mo, None, lang)}"

    out = _DATE_DM_RE.sub(_repl_dm, out)
    return out


def _replace_ids_and_phones(text: str, lang: str) -> str:
    # CPF: 123.456.789-01 -> digit groups
    out = _CPF_RE.sub(
        lambda m: ", ".join(_digits_to_words(g, lang) for g in m.groups()),
        text,
    )
    # CNPJ: 12.345.678/0001-90 -> digit groups
    out = _CNPJ_RE.sub(
        lambda m: ", ".join(_digits_to_words(g, lang) for g in m.groups()),
        out,
    )
    # Phone with DDD: (11) 98765-4321 or (11) 3456-7890
    def _repl_phone_parens(m: re.Match[str]) -> str:
        groups: list[str] = []
        if m.group("cc"):
            cc_digits = m.group("cc").lstrip("+")
            plus_w = "plus" if lang == "en" else ("más" if lang == "es" else "mais")
            groups.append(f"{plus_w} {_digits_to_words(cc_digits, lang)}")
        groups.append(_digits_to_words(m.group("ddd"), lang))
        groups.append(_digits_to_words(m.group("p1"), lang))
        groups.append(_digits_to_words(m.group("p2"), lang))
        return ", ".join(groups)

    out = _PHONE_PARENS_RE.sub(_repl_phone_parens, out)
    # Mobile phone without DDD (5+4 digits): 98765-4321
    out = _PHONE_DASH_RE.sub(
        lambda m: f"{_digits_to_words(m.group('p1'), lang)}, {_digits_to_words(m.group('p2'), lang)}",
        out,
    )
    # Landline 4+4 ONLY when preceded by explicit phone context and not a plausible year range (H1)
    def _repl_phone_ctx_4_4(m: re.Match[str]) -> str:
        p1, p2 = m.group("p1"), m.group("p2")
        v1, v2 = int(p1), int(p2)
        if 1900 <= v1 <= 2100 and 1900 <= v2 <= 2100:
            return m.group(0)
        return f"{m.group('ctx')}{_digits_to_words(p1, lang)}, {_digits_to_words(p2, lang)}"

    out = _PHONE_CONTEXT_4_4_RE.sub(_repl_phone_ctx_4_4, out)
    # CEP: 01310-100
    out = _CEP_RE.sub(
        lambda m: f"{_digits_to_words(m.group('p1'), lang)}, {_digits_to_words(m.group('p2'), lang)}",
        out,
    )
    # Numeric / year ranges (H1: 2026-2027, 1939-1945, 15-20 minutos, 1000-2000 reais)
    range_word = "to" if lang == "en" else "a"

    def _repl_numeric_range(m: re.Match[str]) -> str:
        a_raw, b_raw = m.group("a"), m.group("b")
        if (len(a_raw) > 1 and a_raw.startswith("0")) or (len(b_raw) > 1 and b_raw.startswith("0")):
            return m.group(0)
        a_val, b_val = int(a_raw), int(b_raw)
        if a_val <= b_val:
            return f"{a_raw} {range_word} {b_raw}"
        return m.group(0)

    out = _NUMERIC_RANGE_RE.sub(_repl_numeric_range, out)
    return out


def _replace_versions_and_ports(text: str, lang: str) -> str:
    dot_word = "point" if lang == "en" else ("punto" if lang == "es" else "ponto")
    port_word = "port" if lang == "en" else ("puerto" if lang == "es" else "porta")
    ver_word = "version" if lang == "en" else ("versión" if lang == "es" else "versão")

    def _dotted_nums(raw: str) -> str:
        parts_spoken: list[str] = []
        for p in raw.split("."):
            v = _safe_int(p)
            parts_spoken.append(_number_to_words(v, lang) if v is not None else _digits_to_words(p, lang))
        return f" {dot_word} ".join(parts_spoken)

    def _repl_host_port(m: re.Match[str]) -> str:
        host = m.group("host")
        port = _safe_int(m.group("port"))
        if port is None:
            return m.group(0)
        if _IPV4_RE.fullmatch(host):
            host_spoken = _dotted_nums(host)
        else:
            host_spoken = host.replace(".", f" {dot_word} ")
        return f"{host_spoken} {port_word} {_number_to_words(port, lang)}"

    out = _HOST_PORT_RE.sub(_repl_host_port, text)
    out = _IPV4_RE.sub(lambda m: _dotted_nums(m.group(0)), out)
    out = _VERSION_V_RE.sub(lambda m: f"{ver_word} {_dotted_nums(m.group(1))}", out)

    def _repl_semver(m: re.Match[str]) -> str:
        parts = [p for p in m.groups() if p is not None]
        # Avoid matching PT-BR thousands like 1.000.000 (all trailing groups have 3 digits)
        if all(len(p) == 3 for p in parts[1:]):
            return m.group(0)
        return _dotted_nums(".".join(parts))

    out = _SEMVER_RE.sub(_repl_semver, out)
    return out


def _format_time(hour: int, minute: int, second: int | None, lang: str) -> str:
    if lang == "en":
        h_unit = "hour" if hour == 1 else "hours"
        h_part = f"{number_to_words_en(hour)} {h_unit}"
        if second is not None:
            m_unit = "minute" if minute == 1 else "minutes"
            s_unit = "second" if second == 1 else "seconds"
            return (
                f"{h_part}, {number_to_words_en(minute)} {m_unit} "
                f"and {number_to_words_en(second)} {s_unit}"
            )
        if minute == 0:
            return h_part
        m_unit = "minute" if minute == 1 else "minutes"
        return f"{h_part} and {number_to_words_en(minute)} {m_unit}"

    if lang == "es":
        h_unit = "hora" if hour == 1 else "horas"
        h_part = f"{number_to_words_es(hour, feminine=True)} {h_unit}"
        if second is not None:
            m_unit = "minuto" if minute == 1 else "minutos"
            s_unit = "segundo" if second == 1 else "segundos"
            return (
                f"{h_part}, {number_to_words_es(minute)} {m_unit} "
                f"y {number_to_words_es(second)} {s_unit}"
            )
        if minute == 0:
            return h_part
        m_unit = "minuto" if minute == 1 else "minutos"
        return f"{h_part} y {number_to_words_es(minute)} {m_unit}"

    # PT-BR
    h_unit = "hora" if hour == 1 else "horas"
    h_part = f"{number_to_words_pt(hour, feminine=True)} {h_unit}"
    if second is not None:
        m_unit = "minuto" if minute == 1 else "minutos"
        s_unit = "segundo" if second == 1 else "segundos"
        return (
            f"{h_part}, {number_to_words_pt(minute)} {m_unit} "
            f"e {number_to_words_pt(second)} {s_unit}"
        )
    if minute == 0:
        return h_part
    m_unit = "minuto" if minute == 1 else "minutos"
    return f"{h_part} e {number_to_words_pt(minute)} {m_unit}"


def _replace_times_and_durations(text: str, lang: str) -> str:
    out = _TIME_HMS_RE.sub(
        lambda m: _format_time(int(m.group(1)), int(m.group(2)), int(m.group(3)), lang),
        text,
    )
    out = _TIME_HM_COLON_RE.sub(
        lambda m: _format_time(int(m.group(1)), int(m.group(2)), None, lang),
        out,
    )
    out = _TIME_H_RE.sub(
        lambda m: _format_time(
            int(m.group(1)),
            int(m.group(2)) if m.group(2) else 0,
            None,
            lang,
        ),
        out,
    )

    unit_map = {
        "pt": {
            "ms": ("milissegundo", "milissegundos"),
            "s": ("segundo", "segundos"),
            "seg": ("segundo", "segundos"),
            "min": ("minuto", "minutos"),
        },
        "en": {
            "ms": ("millisecond", "milliseconds"),
            "s": ("second", "seconds"),
            "seg": ("second", "seconds"),
            "min": ("minute", "minutes"),
        },
        "es": {
            "ms": ("milisegundo", "milisegundos"),
            "s": ("segundo", "segundos"),
            "seg": ("segundo", "segundos"),
            "min": ("minuto", "minutos"),
        },
    }[lang]

    def _repl_duration(m: re.Match[str]) -> str:
        sign = m.group("sign")
        int_val, dec = _parse_quantity_raw(m.group("raw"), lang)
        if int_val is None:
            return m.group(0)
        unit_key = m.group("unit")
        sing, plural = unit_map[unit_key]
        neg = sign in ("-", "−")
        plus_prefix = (
            ("plus " if lang == "en" else ("más " if lang == "es" else "mais "))
            if sign == "+"
            else ""
        )
        if dec:
            num_words = _decimal_to_words(int_val, dec, lang, negative=neg)
            unit_w = plural
        else:
            num_words = _number_to_words(-int_val if neg else int_val, lang)
            if lang == "es" and int_val == 1 and not neg:
                num_words = "un"
            unit_w = sing if int_val == 1 and not neg else plural
        return f"{plus_prefix}{num_words} {unit_w}"

    return _DURATION_RE.sub(_repl_duration, out)


def _replace_percentages(text: str, lang: str) -> str:
    if "%" not in text:
        return text

    pct_word = "percent" if lang == "en" else ("por ciento" if lang == "es" else "por cento")

    def _repl(m: re.Match[str]) -> str:
        sign = m.group("sign")
        raw = m.group("raw")
        neg = sign in ("-", "−")
        plus_prefix = (
            ("plus " if lang == "en" else ("más " if lang == "es" else "mais "))
            if sign == "+"
            else ""
        )
        int_val, dec_s = _parse_quantity_raw(raw, lang)
        if int_val is None:
            return m.group(0)
        if dec_s is not None:
            num_w = _decimal_to_words(int_val, dec_s, lang, negative=neg)
        else:
            num_w = _number_to_words(-int_val if neg else int_val, lang)
        return f"{plus_prefix}{num_w} {pct_word}"

    return _PERCENT_RE.sub(_repl, text)


_TECH_UNITS_MAP: dict[str, dict[str, tuple[str, str]]] = {
    "pt": {
        "Hz": ("hertz", "hertz"),
        "kHz": ("quilohertz", "quilohertz"),
        "MHz": ("megahertz", "megahertz"),
        "GHz": ("gigahertz", "gigahertz"),
        "KB": ("quilobyte", "quilobytes"),
        "MB": ("megabyte", "megabytes"),
        "GB": ("gigabyte", "gigabytes"),
        "TB": ("terabyte", "terabytes"),
        "kbps": ("quilobit por segundo", "quilobits por segundo"),
        "Mbps": ("megabit por segundo", "megabits por segundo"),
        "Gbps": ("gigabit por segundo", "gigabits por segundo"),
        "km": ("quilômetro", "quilômetros"),
        "cm": ("centímetro", "centímetros"),
        "mm": ("milímetro", "milímetros"),
        "kg": ("quilograma", "quilogramas"),
        "ml": ("mililitro", "mililitros"),
    },
    "en": {
        "Hz": ("hertz", "hertz"),
        "kHz": ("kilohertz", "kilohertz"),
        "MHz": ("megahertz", "megahertz"),
        "GHz": ("gigahertz", "gigahertz"),
        "KB": ("kilobyte", "kilobytes"),
        "MB": ("megabyte", "megabytes"),
        "GB": ("gigabyte", "gigabytes"),
        "TB": ("terabyte", "terabytes"),
        "kbps": ("kilobit per second", "kilobits per second"),
        "Mbps": ("megabit per second", "megabits per second"),
        "Gbps": ("gigabit per second", "gigabits per second"),
        "km": ("kilometer", "kilometers"),
        "cm": ("centimeter", "centimeters"),
        "mm": ("millimeter", "millimeters"),
        "kg": ("kilogram", "kilograms"),
        "ml": ("milliliter", "milliliters"),
    },
    "es": {
        "Hz": ("hercio", "hercios"),
        "kHz": ("kilohercio", "kilohercios"),
        "MHz": ("megahercio", "megahercios"),
        "GHz": ("gigahercio", "gigahercios"),
        "KB": ("kilobyte", "kilobytes"),
        "MB": ("megabyte", "megabytes"),
        "GB": ("gigabyte", "gigabytes"),
        "TB": ("terabyte", "terabytes"),
        "kbps": ("kilobit por segundo", "kilobits por segundo"),
        "Mbps": ("megabit por segundo", "megabits por segundo"),
        "Gbps": ("gigabit por segundo", "gigabits por segundo"),
        "km": ("kilómetro", "kilómetros"),
        "cm": ("centímetro", "centímetros"),
        "mm": ("milímetro", "milímetros"),
        "kg": ("kilogramo", "kilogramos"),
        "ml": ("mililitro", "mililitros"),
    },
}


def _replace_technical_units(text: str, lang: str) -> str:
    def _format_val_from_parsed(
        sign: str | None,
        int_val: int,
        dec_s: str | None,
    ) -> tuple[str, bool]:
        neg = sign in ("-", "−")
        plus_p = (
            ("plus " if lang == "en" else ("más " if lang == "es" else "mais "))
            if sign == "+"
            else ""
        )
        if dec_s:
            return f"{plus_p}{_decimal_to_words(int_val, dec_s, lang, negative=neg)}", False
        is_singular = int_val == 1 and not neg
        w = _number_to_words(-int_val if neg else int_val, lang)
        if lang == "es" and is_singular:
            w = "un"
        return f"{plus_p}{w}", is_singular

    # 1. Temperatures: 30°C, 72°F
    def _repl_temp(m: re.Match[str]) -> str:
        int_val, dec_s = _parse_quantity_raw(m.group("raw"), lang)
        if int_val is None:
            return m.group(0)
        num_w, is_sing = _format_val_from_parsed(m.group("sign"), int_val, dec_s)
        scale = "Celsius" if m.group("scale") == "C" else "Fahrenheit"
        if lang == "en":
            deg = "degree" if is_sing else "degrees"
        elif lang == "es":
            deg = "grado" if is_sing else "grados"
        else:
            deg = "grau" if is_sing else "graus"
        return f"{num_w} {deg} {scale}"

    out = _TEMP_RE.sub(_repl_temp, text)

    # 2. Units: kHz, GB, MB, KB, TB, etc. (M1: 1.024 MB -> thousands in PT/ES, 2.4 GB -> decimal)
    u_map = _TECH_UNITS_MAP[lang]

    def _repl_unit(m: re.Match[str]) -> str:
        int_val, dec_s = _parse_quantity_raw(m.group("raw"), lang)
        if int_val is None:
            return m.group(0)
        num_w, is_sing = _format_val_from_parsed(m.group("sign"), int_val, dec_s)
        sing, plural = u_map[m.group("unit")]
        return f"{num_w} {sing if is_sing else plural}"

    out = _TECH_UNIT_RE.sub(_repl_unit, out)

    # 3. Compact scales: 450M, 0.3B, 10K
    scale_map = {
        "pt": {
            "K": ("mil", "mil"),
            "k": ("mil", "mil"),
            "M": ("milhão", "milhões"),
            "B": ("bilhão", "bilhões"),
        },
        "en": {
            "K": ("thousand", "thousand"),
            "k": ("thousand", "thousand"),
            "M": ("million", "million"),
            "B": ("billion", "billion"),
        },
        "es": {
            "K": ("mil", "mil"),
            "k": ("mil", "mil"),
            "M": ("millón", "millones"),
            "B": ("mil millones", "mil millones"),
        },
    }[lang]

    def _repl_compact(m: re.Match[str]) -> str:
        int_val = _safe_int(m.group("int"))
        if int_val is None:
            return m.group(0)
        num_w, is_sing = _format_val_from_parsed(m.group("sign"), int_val, m.group("dec"))
        sing, plural = scale_map[m.group("scale")]
        return f"{num_w} {sing if is_sing else plural}"

    return _COMPACT_SCALE_RE.sub(_repl_compact, out)


# Denominators 2..9 spoken as fractions; `x/10` spoken as rating/ratio ("sete de dez") (M8).
_FRACTION_DENOMS_PT: dict[int, tuple[str, str]] = {
    2: ("meio", "meios"),
    3: ("terço", "terços"),
    4: ("quarto", "quartos"),
    5: ("quinto", "quintos"),
    6: ("sexto", "sextos"),
    7: ("sétimo", "sétimos"),
    8: ("oitavo", "oitavos"),
    9: ("nono", "nonos"),
}
_FRACTION_DENOMS_EN: dict[int, tuple[str, str]] = {
    2: ("half", "halves"),
    3: ("third", "thirds"),
    4: ("quarter", "quarters"),
    5: ("fifth", "fifths"),
    6: ("sixth", "sixths"),
    7: ("seventh", "sevenths"),
    8: ("eighth", "eighths"),
    9: ("ninth", "ninths"),
}
_FRACTION_DENOMS_ES: dict[int, tuple[str, str]] = {
    2: ("medio", "medios"),
    3: ("tercio", "tercios"),
    4: ("cuarto", "cuartos"),
    5: ("quinto", "quintos"),
    6: ("sexto", "sextos"),
    7: ("séptimo", "séptimos"),
    8: ("octavo", "octavos"),
    9: ("noveno", "novenos"),
}

_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
_VALID_ROMAN_RE = re.compile(
    r"^M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$"
)


def _roman_to_int(roman: str) -> int | None:
    if not roman or not _VALID_ROMAN_RE.match(roman):
        return None
    total = 0
    prev = 0
    for ch in reversed(roman):
        val = _ROMAN_VALUES[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    return total if total > 0 else None


def _has_degree_context(text: str, start: int, end: int) -> bool:
    """Return True if nearby words around ``°`` indicate angular/temperature context (M6)."""
    window_before = text[max(0, start - 40) : start]
    window_after = text[end : min(len(text), end + 40)]
    nearby_words = re.findall(r"[A-Za-zÀ-ÿ]+", f"{window_before} {window_after}")
    return any(w.lower() in _DEGREE_CONTEXT_WORDS for w in nearby_words)


def _replace_ordinals_fractions_multipliers_romans(text: str, lang: str) -> str:
    out = text

    # 1a. Standalone degree sign `°` (M6: distinguish degrees like 45°, -5° from 1°..20° ordinals)
    def _repl_degree_bare(m: re.Match[str]) -> str:
        sign = m.group("sign")
        val = _safe_int(m.group("num"))
        if val is None:
            return m.group(0)
        is_degree = (
            lang == "en"
            or bool(sign)
            or val == 0
            or val > 20
            or _has_degree_context(out, m.start(), m.end())
        )
        if is_degree:
            neg = sign in ("-", "−")
            plus_p = (
                ("plus " if lang == "en" else ("más " if lang == "es" else "mais "))
                if sign == "+"
                else ""
            )
            is_sing = val == 1 and not neg
            num_w = _number_to_words(-val if neg else val, lang)
            if lang == "en":
                deg_w = "degree" if is_sing else "degrees"
            elif lang == "es":
                if is_sing:
                    num_w = "un"
                deg_w = "grado" if is_sing else "grados"
            else:
                deg_w = "grau" if is_sing else "graus"
            return f"{plus_p}{num_w} {deg_w}"
        if lang == "es":
            return ordinal_to_words_es(val, feminine=False)
        return ordinal_to_words_pt(val, feminine=False)

    if "°" in out:
        out = _DEGREE_BARE_RE.sub(_repl_degree_bare, out)

    # 1b. Explicit ordinals (1º, 2ª, 1st, 2nd, ...)
    if lang == "en":
        out = _ORDINAL_EN_RE.sub(
            lambda m: ordinal_to_words_en(v) if (v := _safe_int(m.group(1))) is not None else m.group(0),
            out,
        )
    elif lang == "es":
        out = _ORDINAL_PT_ES_RE.sub(
            lambda m: ordinal_to_words_es(int(m.group(1)), feminine=(m.group(2) == "ª")),
            out,
        )
    else:
        out = _ORDINAL_PT_ES_RE.sub(
            lambda m: ordinal_to_words_pt(int(m.group(1)), feminine=(m.group(2) == "ª")),
            out,
        )

    # 2. Fractions & ratios (1/2, 1/3, 3/4, 7/10, 10/10, 23/23)
    def _repl_fraction(m: re.Match[str]) -> str:
        num, den = int(m.group(1)), int(m.group(2))
        if den == 0:
            return m.group(0)
        if lang == "pt":
            if num == 1 and den == 2:
                return "meio"
            if den in _FRACTION_DENOMS_PT and num < den:
                sing, plural = _FRACTION_DENOMS_PT[den]
                return f"{number_to_words_pt(num)} {sing if num == 1 else plural}"
            return f"{number_to_words_pt(num)} de {number_to_words_pt(den)}"
        if lang == "en":
            if den in _FRACTION_DENOMS_EN and num < den:
                sing, plural = _FRACTION_DENOMS_EN[den]
                return f"{number_to_words_en(num)} {sing if num == 1 else plural}"
            return f"{number_to_words_en(num)} out of {number_to_words_en(den)}"
        if den in _FRACTION_DENOMS_ES and num < den:
            sing, plural = _FRACTION_DENOMS_ES[den]
            n_w = "un" if num == 1 else number_to_words_es(num)
            return f"{n_w} {sing if num == 1 else plural}"
        return f"{number_to_words_es(num)} de {number_to_words_es(den)}"

    out = _FRACTION_RE.sub(_repl_fraction, out)

    # 3. Multipliers (8.7x, 2x, 1x)
    def _repl_mult(m: re.Match[str]) -> str:
        int_val = _safe_int(m.group("int"))
        if int_val is None:
            return m.group(0)
        dec = m.group("dec")
        if lang == "en":
            w = _decimal_to_words(int_val, dec, "en") if dec else number_to_words_en(int_val)
            unit = "time" if (not dec and int_val == 1) else "times"
            return f"{w} {unit}"
        if lang == "es":
            if dec:
                return f"{_decimal_to_words(int_val, dec, 'es')} veces"
            unit = "vez" if int_val == 1 else "veces"
            return f"{number_to_words_es(int_val, feminine=True)} {unit}"
        if dec:
            return f"{_decimal_to_words(int_val, dec, 'pt')} vezes"
        unit = "vez" if int_val == 1 else "vezes"
        return f"{number_to_words_pt(int_val, feminine=True)} {unit}"

    out = _MULTIPLIER_RE.sub(_repl_mult, out)

    # 4. Contextual Roman numerals (século XXI, capítulo IV, fase II; M4: no single L/C/D/M)
    def _repl_roman(m: re.Match[str]) -> str:
        ctx = m.group("ctx")
        roman = m.group("roman")
        if not roman.isupper():
            return m.group(0)
        if len(roman) == 1 and roman not in ("I", "V", "X"):
            return m.group(0)
        val = _roman_to_int(roman)
        if val is None:
            return m.group(0)
        ctx_low = ctx.lower()
        if lang == "pt" and ctx_low in ("século", "seculo") and 1 <= val <= 10:
            return f"{ctx} {ordinal_to_words_pt(val)}"
        return f"{ctx} {_number_to_words(val, lang)}"

    out = _ROMAN_CONTEXT_RE.sub(_repl_roman, out)
    return out


def _is_followed_by_pt_feminine_noun(text: str, pos: int) -> bool:
    """Return True if the noun right after ``pos`` (or after ``mil``) is a PT feminine noun (M2)."""
    m = _FOLLOWING_TWO_WORDS_RE.match(text, pos)
    if not m:
        return False
    w1 = m.group(1).lower()
    if w1 in _PT_FEMININE_NOUNS:
        return True
    if w1 == "mil" and m.group(2):
        return m.group(2).lower() in _PT_FEMININE_NOUNS
    return False


def _replace_numbers(text: str, lang: str) -> str:
    out = text

    if lang == "en":
        # Thousands + decimal: 1,250.50
        def _repl_en_th_dec(m: re.Match[str]) -> str:
            iv = _safe_int(m.group("int").replace(",", ""))
            if iv is None:
                return m.group(0)
            return _decimal_to_words(iv, m.group("dec"), "en", negative=(m.group("sign") in ("-", "−")))

        out = _EN_THOUSANDS_DEC_RE.sub(_repl_en_th_dec, out)

        # Thousands: 1,501
        def _repl_en_th(m: re.Match[str]) -> str:
            iv = _safe_int(m.group("int").replace(",", ""))
            if iv is None:
                return m.group(0)
            return number_to_words_en(-iv if m.group("sign") in ("-", "−") else iv)

        out = _EN_THOUSANDS_RE.sub(_repl_en_th, out)
    else:
        # PT-BR / ES: thousands + decimal (1.250,50)
        def _repl_pt_th_dec(m: re.Match[str]) -> str:
            iv = _safe_int(m.group("int").replace(".", ""))
            if iv is None:
                return m.group(0)
            return _decimal_to_words(iv, m.group("dec"), lang, negative=(m.group("sign") in ("-", "−")))

        out = _PT_THOUSANDS_DEC_RE.sub(_repl_pt_th_dec, out)

        # PT-BR / ES: thousands (1.501, 40.974, 1.502 vendas, 2.000 pessoas — M2 feminine agreement)
        def _repl_pt_th(m: re.Match[str]) -> str:
            iv = _safe_int(m.group("int").replace(".", ""))
            if iv is None:
                return m.group(0)
            val = -iv if m.group("sign") in ("-", "−") else iv
            feminine = lang == "pt" and _is_followed_by_pt_feminine_noun(out, m.end())
            return _number_to_words(val, lang, feminine=feminine)

        out = _PT_THOUSANDS_RE.sub(_repl_pt_th, out)

    # Decimals (3,14 or 3.14 or 0.500 or 0.001 — M1)
    def _repl_dec(m: re.Match[str]) -> str:
        iv = _safe_int(m.group("int"))
        if iv is None:
            return m.group(0)
        return _decimal_to_words(iv, m.group("dec"), lang, negative=(m.group("sign") in ("-", "−")))

    out = _DECIMAL_RE.sub(_repl_dec, out)

    # Remaining standalone integers (with feminine agreement, long-ID grouping & M9 huge-number safety)
    def _repl_int(m: re.Match[str]) -> str:
        sign = m.group("sign")
        num_str = m.group("num")
        neg = sign in ("-", "−")
        minus_prefix = ("minus " if lang == "en" else "menos ") if neg else ""

        # M9: Guard against pathological huge numbers (> 24 digits, e.g. 5000-digit bombs)
        if len(num_str) > _MAX_DIGIT_BY_DIGIT_LEN:
            return f"{minus_prefix}{_long_number_spoken(lang)}"

        # Leading-zero codes (e.g. 007, 0123) or long numeric IDs (10..24 digits)
        if (not neg and len(num_str) >= 2 and num_str.startswith("0")) or len(num_str) >= 10:
            chunks = [num_str[i : i + 3] for i in range(0, len(num_str), 3)]
            spoken = ", ".join(_digits_to_words(c, lang) for c in chunks)
            return f"{minus_prefix}{spoken}"

        val = _safe_int(num_str)
        if val is None:
            return f"{minus_prefix}{_long_number_spoken(lang)}"
        if neg:
            val = -val
        feminine = lang == "pt" and _is_followed_by_pt_feminine_noun(out, m.end())
        return _number_to_words(val, lang, feminine=feminine)

    out = _INTEGER_RE.sub(_repl_int, out)

    # Catch any remaining digits attached to tokens (e.g. "2FA", "MP3", "GPT4") safely (M9)
    if any(ch.isdigit() for ch in out):
        def _repl_embedded(m: re.Match[str]) -> str:
            raw_d = m.group(0)
            if len(raw_d) > _MAX_DIGIT_BY_DIGIT_LEN:
                return f" {_long_number_spoken(lang)} "
            val = _safe_int(raw_d)
            if val is None:
                return f" {_digits_to_words(raw_d, lang)} "
            return f" {_number_to_words(val, lang)} "

        out = _EMBEDDED_DIGITS_RE.sub(_repl_embedded, out)

    return out


def _replace_contextual_abbreviations(text: str, lang: str) -> str:
    """Expand digit-dependent abbreviations (`Max. 10`, `Min. 2`, EN `No. 5`) before number passes (M3)."""
    out = text

    def _repl_max_min(m: re.Match[str]) -> str:
        tok = m.group(1).lower()
        if lang == "en":
            return "maximum" if tok == "max" else "minimum"
        return "máximo" if tok == "max" else "mínimo"

    if "." in out:
        out = _CTX_MAX_MIN_DIGIT_RE.sub(_repl_max_min, out)
        if lang == "en":
            out = _CTX_EN_NO_DIGIT_RE.sub("number ", out)
    return out


def _replace_abbreviations_symbols_acronyms(text: str, lang: str) -> str:
    out = text

    # 1. Abbreviations (unconditional + lowercase-only `max.`/`min.` — M3)
    if lang == "en":
        out = _ABBREV_RE_EN.sub(lambda m: _ABBREVIATIONS_EN[m.group(1).lower()], out)
        out = _LOWER_MAX_MIN_RE.sub(
            lambda m: "maximum" if m.group(1) == "max" else "minimum",
            out,
        )
    elif lang == "es":
        out = _ABBREV_RE_ES.sub(lambda m: _ABBREVIATIONS_ES[m.group(1).lower()], out)
        out = _LOWER_MAX_MIN_RE.sub(
            lambda m: "máximo" if m.group(1) == "max" else "mínimo",
            out,
        )
    else:
        out = _ABBREV_RE_PT.sub(lambda m: _ABBREVIATIONS_PT[m.group(1).lower()], out)
        out = _LOWER_MAX_MIN_RE.sub(
            lambda m: "máximo" if m.group(1) == "max" else "mínimo",
            out,
        )

    # 2. Symbols & word-separated slashes (H2: preserve `CI/CD/DevOps`, `Sim/Não/Talvez`, etc.)
    if "/" in out:
        out = _WORD_SLASH_RE.sub(" ", out)
    symbols = _SYMBOLS_EN if lang == "en" else (_SYMBOLS_ES if lang == "es" else _SYMBOLS_PT)
    for pattern, replacement in symbols:
        out = pattern.sub(replacement, out)

    # 3. Technical acronyms (PT-BR & ES; EN TTS reads ASCII acronyms natively or via custom map)
    if lang == "pt":
        out = _ACRONYM_RE_PT.sub(lambda m: _TECH_ACRONYMS_PT[m.group(1)], out)
    elif lang == "es":
        out = _ACRONYM_RE_ES.sub(lambda m: _TECH_ACRONYMS_ES[m.group(1)], out)

    return out


def _normalize_strict_segment(
    segment: str,
    *,
    lang: Literal["pt", "en", "es"],
    custom_pronunciations: Mapping[str, str] | None,
) -> str:
    out = _clean_markdown_and_links(segment, lang, strict=True)
    if custom_pronunciations:
        out = _apply_custom_pronunciations(out, custom_pronunciations)
    out = _replace_contextual_abbreviations(out, lang)
    out = _replace_currencies(out, lang)
    out = _replace_dates(out, lang)
    out = _replace_ids_and_phones(out, lang)
    out = _replace_versions_and_ports(out, lang)
    out = _replace_times_and_durations(out, lang)
    out = _replace_percentages(out, lang)
    out = _replace_technical_units(out, lang)
    out = _replace_ordinals_fractions_multipliers_romans(out, lang)
    # Numbers first keeps "nº 5" -> "nº cinco" -> "número cinco".
    out = _replace_numbers(out, lang)
    out = _replace_abbreviations_symbols_acronyms(out, lang)
    return out


def _normalize_light_segment(
    segment: str,
    *,
    lang: Literal["pt", "en", "es"],
    custom_pronunciations: Mapping[str, str] | None,
) -> str:
    out = _clean_markdown_and_links(segment, lang, strict=False)
    if custom_pronunciations:
        out = _apply_custom_pronunciations(out, custom_pronunciations)
    return out


def _finalize_whitespace(text: str) -> str:
    out = _EMPTY_PARENS_RE.sub("", text)
    out = _MULTI_SPACE_RE.sub(" ", out)
    out = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", out)
    return out.strip()


def _slice_large_text_blocks(text: str, max_block_chars: int = _MAX_SINGLE_PASS_CHARS) -> list[str]:
    """Slice very large inputs into bounded blocks on whitespace boundaries to prevent ReDoS/stalls (M10)."""
    if len(text) <= max_block_chars:
        return [text]
    blocks: list[str] = []
    pos = 0
    total = len(text)
    while pos < total:
        end = min(pos + max_block_chars, total)
        if end < total:
            # Prefer splitting on newline, then space, avoiding cutting inside `<...>` tags
            split_at = text.rfind("\n", pos + max_block_chars // 2, end)
            if split_at == -1:
                split_at = text.rfind(" ", pos + max_block_chars // 2, end)
            if split_at != -1:
                end = split_at + 1
        blocks.append(text[pos:end])
        pos = end
    return blocks


def _normalize_single_block(
    block: str,
    *,
    resolved_lang: Literal["pt", "en", "es"],
    profile: NormalizationProfile,
    supports_inline_tags: bool,
    custom_pronunciations: Mapping[str, str] | None,
) -> str:
    # Stage 1: Strip fenced code blocks, images, and unwrap markdown links BEFORE tag mapping
    # so code snippets or link targets don't interfere with vocal markers/tags.
    out = _FENCED_CODE_RE.sub(" ", block)
    out = _UNCLOSED_FENCED_CODE_RE.sub(" ", out)
    out = _MD_IMAGE_RE.sub(" ", out)
    out = _MD_LINK_RE.sub(r"\1", out)

    # Stage 2: Map Orin vocal markers to Libra inline tags (or strip when unsupported),
    # normalizing double-spaced tags like `<short  pause>` -> `<short pause>` (L8).
    out = map_vocal_markers_to_inline_tags(out, supports_inline_tags=supports_inline_tags)

    # Stage 3: Normalize all segments outside preserved Libra inline tags.
    if profile == "light":
        out = outside_tags(
            out,
            lambda seg: _normalize_light_segment(
                seg,
                lang=resolved_lang,
                custom_pronunciations=custom_pronunciations,
            ),
        )
    else:
        out = outside_tags(
            out,
            lambda seg: _normalize_strict_segment(
                seg,
                lang=resolved_lang,
                custom_pronunciations=custom_pronunciations,
            ),
        )

    return _finalize_whitespace(out)


def normalize_for_tts(
    text: str,
    *,
    lang: str = "pt",
    profile: NormalizationProfile = "strict_spoken",
    supports_inline_tags: bool = False,
    custom_pronunciations: Mapping[str, str] | None = None,
) -> str:
    """Normalize text for TTS synthesis deterministically.

    Args:
        text: Raw or partially normalized text.
        lang: ISO language code (e.g. ``"pt"``, ``"pt-BR"``, ``"en"``, ``"es"``).
        profile: ``"strict_spoken"`` for local TTS engines (expands numbers, currencies,
            dates, times, units, abbreviations, symbols, acronyms) or ``"light"``
            for cloud TTS providers (strips markdown/code/URLs and handles vocal tags).
        supports_inline_tags: When True, maps Orin vocal markers (``[riso]``, ``[suspiro]``,
            ``[pausa]``, ...) to Libra-TTS native tags (``<laugh>``, ``<sigh>``,
            ``<short pause>``, ...) and preserves all native ``LIBRA_INLINE_TAGS`` intact.
            When False, strips both markers and inline tags.
        custom_pronunciations: Optional mapping of custom term -> spoken pronunciation.
    """
    if not text:
        return ""

    raw_lang = (lang or "pt").strip().lower()
    resolved_lang = detect_text_language(text, fallback="pt") if raw_lang in {"", "auto"} else _resolve_lang(lang)
    try:
        if len(text) <= _MAX_SINGLE_PASS_CHARS:
            return _normalize_single_block(
                text,
                resolved_lang=resolved_lang,
                profile=profile,
                supports_inline_tags=supports_inline_tags,
                custom_pronunciations=custom_pronunciations,
            )

        # Strip fenced code across the full string before block slicing so multi-block fences close cleanly.
        precleaned = _FENCED_CODE_RE.sub(" ", text)
        precleaned = _UNCLOSED_FENCED_CODE_RE.sub(" ", precleaned)
        parts = [
            _normalize_single_block(
                blk,
                resolved_lang=resolved_lang,
                profile=profile,
                supports_inline_tags=supports_inline_tags,
                custom_pronunciations=custom_pronunciations,
            )
            for blk in _slice_large_text_blocks(precleaned)
        ]
        return _finalize_whitespace(" ".join(p for p in parts if p))
    except Exception:
        # Defensive safety net (M9/M10): never crash on adversarial/unexpected inputs.
        fallback = map_vocal_markers_to_inline_tags(text, supports_inline_tags=supports_inline_tags)
        return _finalize_whitespace(fallback)


__all__ = [
    "LIBRA_INLINE_TAGS",
    "NormalizationProfile",
    "STRICT_SPOKEN_PROVIDERS",
    "VOCAL_MARKER_TO_LIBRA_TAG",
    "detect_text_language",
    "map_vocal_markers_to_inline_tags",
    "normalize_for_tts",
    "number_to_words_en",
    "number_to_words_es",
    "number_to_words_pt",
    "ordinal_to_words_en",
    "ordinal_to_words_es",
    "ordinal_to_words_pt",
    "outside_tags",
    "resolve_normalization_profile",
]
