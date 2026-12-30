"""Native open-source metasearch engine for Orin (zero external API keys required).

Combines open-access web search sources using only ``httpx`` and the Python standard
library (100% self-contained for local desktop/PyInstaller and server deployments):

- **Seznam Search** (``https://search.seznam.cz/``): independent web index with strong
  technical/English coverage and native ``site:`` / quoted-phrase support.
- **Google News RSS** (``https://news.google.com/rss/search``): live multilingual news
  feed with automatic Portuguese/English locale selection.
- **Bing News RSS** (``https://www.bing.com/news/search?format=rss``): live news RSS
  with unwrapped publisher URLs (note: Bing Web HTML/RSS currently returns degraded
  single-word results for non-JS HTTP clients and is no longer queried).
- **RightDao** (``https://rightdao.com/search``): open HTML web index supporting
  ``site:`` and multilingual pages.
- **YouTube Search** (``https://www.youtube.com/results``): fresh PT-BR and EN video
  tutorials, reviews, and trend analyses extracted from ``ytInitialData``.
- **GitHub Repositories API** (``https://api.github.com/search/repositories``): primary
  for ``site:github.com`` and supplemental for open-source/dev queries.
- **StackExchange / Stack Overflow API** (``https://api.stackexchange.com/2.3/search/advanced``):
  primary for ``site:stackoverflow.com`` and supplemental for technical queries.
- **Hacker News Algolia API** (``https://hn.algolia.com/api/v1/search``): fast tech/dev
  story index.
- **Wikipedia Action API** (``pt.wikipedia.org`` / ``en.wikipedia.org``): open-source
  encyclopedic fallback using a Wikimedia-compliant User-Agent.
- **SearXNG** (``SearxngSearchClient``): optional adapter for a user's self-hosted
  SearXNG instance (``/search?format=json``).

All returned result URLs pass through ``_public_url`` to prevent SSRF, titles and
snippets are strictly bounded, every candidate passes a deterministic relevance filter
(enforcing ``site:``, quoted phrases, and minimum coverage of important query terms),
and surviving engine rankings are merged via Reciprocal Rank Fusion (RRF) with URL
canonicalization and deduplication.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
import json
import logging
import re
from typing import Any, Callable, Mapping, Sequence
import unicodedata
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urlparse, urlunparse
import xml.etree.ElementTree as ET

import httpx

from .agent_tools import AgentToolError, _public_url

_LOGGER = logging.getLogger(__name__)

METASEARCH_TIMEOUT_SECONDS = 8.0
MAX_SEARCH_RESULTS = 10
MAX_TITLE_CHARS = 200
MAX_SNIPPET_CHARS = 400
_RRF_K = 60.0

_BROWSER_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

_WIKIMEDIA_HEADERS: dict[str, str] = {
    "User-Agent": "OrinSearch/1.0 (https://github.com/carlos-edu2367/orin; local-first assistant)",
    "Accept": "application/json",
}

_GITHUB_HEADERS: dict[str, str] = {
    "User-Agent": "OrinSearch/1.0 (https://github.com/carlos-edu2367/orin; local-first assistant)",
    "Accept": "application/vnd.github+json",
}

_TRACKING_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "msclkid",
        "ref",
        "ref_src",
    }
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_YEAR_TOKEN_RE = re.compile(r"^(?:19|20)\d{2}$")
_SITE_OPERATOR_RE = re.compile(r"\bsite:([^\s)]+)", re.IGNORECASE)
_QUOTED_PHRASE_RE = re.compile(r'"([^"]+)"')
_YT_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_PT_HINT_RE = re.compile(
    r"[ãõçáéíóúâêôà]|\b(?:como|qual|quais|onde|quando|hoje|agora|brasil|sobre|para|melhor|melhores|preço|preco|temperatura|notícias|noticias|tendências|tendencias|edição|edicao|vídeo|video|câmera|camera|gravar)\b",
    re.IGNORECASE,
)

# Stopwords in Portuguese and English (normalized: lowercase, ASCII without accents).
_STOPWORDS: frozenset[str] = frozenset(
    {
        # Portuguese functional words & generic query qualifiers
        "a",
        "o",
        "os",
        "as",
        "um",
        "uma",
        "uns",
        "umas",
        "de",
        "do",
        "da",
        "dos",
        "das",
        "em",
        "no",
        "na",
        "nos",
        "nas",
        "para",
        "pra",
        "por",
        "pelo",
        "pela",
        "pelos",
        "pelas",
        "com",
        "sem",
        "sob",
        "sobre",
        "entre",
        "ate",
        "apos",
        "desde",
        "contra",
        "e",
        "ou",
        "mas",
        "porem",
        "nem",
        "que",
        "qual",
        "quais",
        "quem",
        "onde",
        "quando",
        "como",
        "porque",
        "pois",
        "se",
        "ao",
        "aos",
        "num",
        "numa",
        "seu",
        "sua",
        "seus",
        "suas",
        "meu",
        "minha",
        "nosso",
        "nossa",
        "este",
        "esta",
        "estes",
        "estas",
        "esse",
        "essa",
        "esses",
        "essas",
        "isso",
        "isto",
        "aquilo",
        "aquele",
        "aquela",
        "ser",
        "estar",
        "ter",
        "fazer",
        "ir",
        "ver",
        "dar",
        "sao",
        "foi",
        "era",
        "tem",
        "estao",
        "mais",
        "menos",
        "muito",
        "muita",
        "muitos",
        "muitas",
        "bem",
        "mal",
        "nao",
        "sim",
        "ja",
        "tambem",
        "so",
        "apenas",
        "ainda",
        "aqui",
        "ali",
        "la",
        "voce",
        "voces",
        "eles",
        "elas",
        "dele",
        "dela",
        "tudo",
        "todo",
        "toda",
        "todos",
        "todas",
        "cada",
        "outro",
        "outra",
        "outros",
        "outras",
        "mesmo",
        "mesma",
        "novo",
        "nova",
        "novos",
        "novas",
        "melhor",
        "melhores",
        "pior",
        "piores",
        "bom",
        "boa",
        "bons",
        "boas",
        "grande",
        "grandes",
        "hoje",
        "agora",
        # English functional words & generic query qualifiers
        "an",
        "the",
        "and",
        "or",
        "but",
        "nor",
        "for",
        "of",
        "to",
        "in",
        "on",
        "at",
        "by",
        "from",
        "with",
        "without",
        "about",
        "into",
        "onto",
        "over",
        "under",
        "between",
        "through",
        "after",
        "before",
        "during",
        "above",
        "below",
        "up",
        "down",
        "out",
        "off",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "have",
        "has",
        "had",
        "does",
        "did",
        "will",
        "would",
        "shall",
        "should",
        "can",
        "could",
        "may",
        "might",
        "must",
        "that",
        "this",
        "these",
        "those",
        "it",
        "its",
        "they",
        "them",
        "their",
        "we",
        "us",
        "our",
        "you",
        "your",
        "he",
        "him",
        "his",
        "she",
        "her",
        "who",
        "whom",
        "whose",
        "which",
        "what",
        "where",
        "when",
        "why",
        "how",
        "not",
        "yes",
        "all",
        "any",
        "both",
        "each",
        "few",
        "more",
        "most",
        "other",
        "some",
        "such",
        "only",
        "own",
        "same",
        "than",
        "too",
        "very",
        "just",
        "also",
        "new",
        "best",
        "top",
        "good",
        "great",
        "vs",
        "via",
    }
)


@dataclass(frozen=True, slots=True)
class MetasearchHit:
    title: str
    url: str
    snippet: str
    engine: str = ""


@dataclass(frozen=True, slots=True)
class _ParsedQuery:
    raw: str
    site_filters: tuple[tuple[str, str], ...]
    phrases: tuple[str, ...]
    terms: tuple[str, ...]
    non_year_terms: tuple[str, ...]
    year_terms: tuple[int, ...]
    min_matches: int
    min_non_year_matches: int


def _clean_text(value: object, *, max_chars: int) -> str:
    raw = unescape(str(value or ""))
    no_tags = _HTML_TAG_RE.sub(" ", raw)
    return _WS_RE.sub(" ", no_tags).strip()[:max_chars]


def _normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return ascii_folded.lower()


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(_normalize_text(text))


def _singularize(token: str) -> str:
    if len(token) < 4 or not token.isalpha():
        return token
    if token.endswith(("oes", "aes")) and len(token) >= 5:
        return token[:-3] + "ao"
    if token.endswith("ies") and len(token) >= 5:
        return token[:-3] + "y"
    if token.endswith("s") and not token.endswith(("ss", "is", "us")):
        return token[:-1]
    return token


def _parse_site_spec(raw_spec: str) -> tuple[str, str] | None:
    cleaned = str(raw_spec or "").strip().strip('"').strip("'").rstrip("/.,;")
    if not cleaned:
        return None
    if "://" not in cleaned:
        cleaned = "https://" + cleaned
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if not host or "." not in host:
        return None
    path = (parsed.path or "").lower().rstrip("/")
    return (host, path)


def _parse_query(query: str) -> _ParsedQuery:
    raw = str(query or "").strip()
    site_filters_list: list[tuple[str, str]] = []
    for match in _SITE_OPERATOR_RE.finditer(raw):
        spec = _parse_site_spec(match.group(1))
        if spec is not None and spec not in site_filters_list:
            site_filters_list.append(spec)

    phrases_list: list[str] = []
    for match in _QUOTED_PHRASE_RE.finditer(raw):
        phrase_tokens = _tokenize(match.group(1))
        if phrase_tokens:
            phrase = " ".join(phrase_tokens)
            if phrase not in phrases_list:
                phrases_list.append(phrase)

    without_sites = _SITE_OPERATOR_RE.sub(" ", raw)
    raw_tokens = _tokenize(without_sites)

    important: list[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        if len(tok) < 2 or tok in _STOPWORDS:
            continue
        if tok not in seen:
            seen.add(tok)
            important.append(tok)

    # Fallback when all query tokens were stopwords (e.g. short stopword-only query).
    if not important and raw_tokens:
        for tok in raw_tokens:
            if tok not in seen:
                seen.add(tok)
                important.append(tok)

    non_year = tuple(t for t in important if not _YEAR_TOKEN_RE.match(t))
    year_terms = tuple(int(t) for t in important if _YEAR_TOKEN_RE.match(t))
    n = len(important)
    if n == 0:
        min_matches = 0
    elif n <= 2:
        min_matches = 1
    elif n <= 4:
        min_matches = 2
    elif n <= 6:
        min_matches = 3
    else:
        min_matches = min(4, (n + 1) // 2)

    ny = len(non_year)
    if ny == 0:
        min_non_year = 0
    elif ny <= 2:
        min_non_year = 1
    else:
        min_non_year = 2

    return _ParsedQuery(
        raw=raw,
        site_filters=tuple(site_filters_list),
        phrases=tuple(phrases_list),
        terms=tuple(important),
        non_year_terms=non_year,
        year_terms=year_terms,
        min_matches=min_matches,
        min_non_year_matches=min_non_year,
    )


def _url_matches_site(url: str, host_suffix: str, path_prefix: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if not host:
        return False
    if host != host_suffix and not host.endswith("." + host_suffix):
        return False
    if path_prefix:
        path = (parsed.path or "").lower().rstrip("/")
        if path != path_prefix and not path.startswith(path_prefix + "/"):
            return False
    return True


def _token_in_doc(qtok: str, doc_tokens: set[str], doc_singulars: set[str]) -> bool:
    if qtok in doc_tokens:
        return True
    qsing = _singularize(qtok)
    if qsing in doc_singulars:
        return True
    if len(qtok) >= 6 and qtok.isalpha():
        for dtok in doc_tokens:
            if dtok.startswith(qtok):
                return True
    return False


def evaluate_hit_relevance(hit: MetasearchHit, query: str | _ParsedQuery) -> float | None:
    """Return a deterministic coverage ratio in ``[0.0, 1.0]`` or ``None`` if irrelevant.

    Enforces:
    - All ``site:`` filters on the result URL.
    - All double-quoted phrases on normalized ``title + snippet + url``.
    - Minimum coverage of important (non-stopword) query terms (>1 term when query has 3+).
    - Minimum coverage of non-year content terms so year-only matches cannot leak noise.
    """
    parsed = query if isinstance(query, _ParsedQuery) else _parse_query(query)

    if parsed.site_filters:
        if not any(_url_matches_site(hit.url, host, path) for host, path in parsed.site_filters):
            return None

    combined = f"{hit.title} {hit.snippet} {hit.url}"
    doc_token_list = _tokenize(combined)

    if parsed.phrases:
        norm_doc = f" {' '.join(doc_token_list)} "
        for phrase in parsed.phrases:
            if f" {phrase} " not in norm_doc:
                return None

    if not parsed.terms:
        return 1.0

    doc_tokens = set(doc_token_list)
    doc_singulars = {_singularize(t) for t in doc_tokens}

    if parsed.year_terms:
        max_target = max(parsed.year_terms)
        doc_years = [int(t) for t in doc_tokens if _YEAR_TOKEN_RE.match(t)]
        if doc_years:
            has_recent_target = any(y in parsed.year_terms or y == max_target - 1 for y in doc_years)
            if not has_recent_target and max(doc_years) <= max_target - 3:
                return None

    matched_total = 0
    matched_non_year = 0
    for term in parsed.terms:
        if _token_in_doc(term, doc_tokens, doc_singulars):
            matched_total += 1
            if not _YEAR_TOKEN_RE.match(term):
                matched_non_year += 1

    if matched_total < parsed.min_matches:
        return None
    if matched_non_year < parsed.min_non_year_matches:
        return None

    return matched_total / len(parsed.terms)


def _canonical_url_key(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    port = f":{parsed.port}" if parsed.port and parsed.port not in (80, 443) else ""
    path = parsed.path.rstrip("/") or "/"
    filtered_q = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_QUERY_PARAMS
    ]
    query = urlencode(sorted(filtered_q))
    return urlunparse(("https", f"{host}{port}", path, "", query, ""))


def _unwrap_bing_url(raw_url: str) -> str:
    """Decode ``bing.com/ck/a?...&u=a1<base64url>`` or ``bing.com/news/apiclick.aspx?...&url=...`` links."""
    url = (raw_url or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.endswith("bing.com"):
        params = parse_qs(parsed.query)
        if parsed.path.startswith("/ck/a"):
            encoded_list = params.get("u") or []
            if encoded_list:
                token = encoded_list[0]
                if token.startswith("a1") and len(token) > 2:
                    b64 = token[2:]
                    pad = "=" * ((4 - len(b64) % 4) % 4)
                    try:
                        decoded = base64.urlsafe_b64decode(b64 + pad).decode("utf-8", errors="ignore").strip()
                        if decoded.startswith(("http://", "https://")):
                            return decoded
                    except Exception:
                        pass
        elif parsed.path.startswith("/news/apiclick"):
            direct = params.get("url") or []
            if direct and direct[0].startswith(("http://", "https://")):
                return direct[0]
    return url


def _unwrap_ddg_url(raw_url: str) -> str:
    """Decode DuckDuckGo HTML redirect links (``//duckduckgo.com/l/?uddg=<url>``)."""
    url = (raw_url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        params = parse_qs(parsed.query)
        uddg = params.get("uddg")
        if uddg and uddg[0].startswith(("http://", "https://")):
            return uddg[0]
    return url


def _validate_public_hit(title: str, raw_url: str, snippet: str, *, engine: str) -> MetasearchHit | None:
    try:
        safe_url = _public_url(raw_url)
    except (AgentToolError, TypeError, ValueError):
        return None
    clean_title = _clean_text(title, max_chars=MAX_TITLE_CHARS) or safe_url[:MAX_TITLE_CHARS]
    clean_snippet = _clean_text(snippet, max_chars=MAX_SNIPPET_CHARS)
    return MetasearchHit(title=clean_title, url=safe_url, snippet=clean_snippet, engine=engine)


class _DDGHtmlParser(HTMLParser):
    """Minimal stdlib HTML parser for ``html.duckduckgo.com/html/`` result cards."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[tuple[str, str, str]] = []
        self._in_title = False
        self._in_snippet = False
        self._cur_href = ""
        self._cur_title_parts: list[str] = []
        self._cur_snippet_parts: list[str] = []
        self._pending_entry: tuple[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = (attr_map.get("class") or "").split()
        if tag == "a" and "result__a" in cls:
            if self._pending_entry is not None:
                self.results.append((self._pending_entry[0], self._pending_entry[1], ""))
                self._pending_entry = None
            self._in_title = True
            self._cur_href = str(attr_map.get("href") or "")
            self._cur_title_parts = []
        elif "result__snippet" in cls:
            self._in_snippet = True
            self._cur_snippet_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title:
            self._in_title = False
            title = "".join(self._cur_title_parts).strip()
            href = self._cur_href.strip()
            if href:
                self._pending_entry = (title, href)
        elif self._in_snippet and tag in {"a", "div", "span", "p", "td"}:
            self._in_snippet = False
            snippet = "".join(self._cur_snippet_parts).strip()
            if self._pending_entry is not None:
                self.results.append((self._pending_entry[0], self._pending_entry[1], snippet))
                self._pending_entry = None

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._cur_title_parts.append(data)
        elif self._in_snippet:
            self._cur_snippet_parts.append(data)

    def finalize(self) -> list[tuple[str, str, str]]:
        if self._pending_entry is not None:
            self.results.append((self._pending_entry[0], self._pending_entry[1], ""))
            self._pending_entry = None
        return self.results


class _SeznamHtmlParser(HTMLParser):
    """Stdlib HTML parser for ``search.seznam.cz`` organic result entries."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg"})
    _BLOCK_TAGS = frozenset({"div", "p", "li", "br", "tr", "td", "section", "article"})
    _MISSING_TERM_MARKERS = ("neobsahuje", "musí obsahovat", "musi obsahovat", "missing:")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[tuple[str, str, str]] = []
        self._skip_depth = 0
        self._in_heading = False
        self._in_reference = False
        self._in_other_anchor = False
        self._cur_href = ""
        self._cur_title_parts: list[str] = []
        self._cur_title: str | None = None
        self._saw_reference = False
        self._snippet_done = False
        self._cur_snippet_parts: list[str] = []
        self._snippet_len = 0

    def _flush(self) -> None:
        if self._cur_href and self._cur_title is not None:
            snippet = _WS_RE.sub(" ", "".join(self._cur_snippet_parts)).strip()
            self.results.append((self._cur_title, self._cur_href, snippet))
        self._cur_href = ""
        self._cur_title = None
        self._cur_title_parts = []
        self._saw_reference = False
        self._snippet_done = False
        self._cur_snippet_parts = []
        self._snippet_len = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if tag == "footer":
            self._flush()
            return
        if tag in self._BLOCK_TAGS and self._saw_reference and not self._snippet_done and self._cur_snippet_parts:
            self._cur_snippet_parts.append(" ")
        if tag == "a":
            attr_map = dict(attrs)
            role = (attr_map.get("data-e-a") or "").strip().lower()
            href = str(attr_map.get("href") or "").strip()
            if role == "heading" and href.startswith(("http://", "https://")):
                self._flush()
                self._cur_href = href
                self._in_heading = True
                self._cur_title_parts = []
            elif role == "reference" and self._cur_href:
                self._in_reference = True
            else:
                self._in_other_anchor = True

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if tag == "a":
            if self._in_heading:
                self._in_heading = False
                self._cur_title = _WS_RE.sub(" ", "".join(self._cur_title_parts)).strip()
            elif self._in_reference:
                self._in_reference = False
                self._saw_reference = True
            elif self._in_other_anchor:
                self._in_other_anchor = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_heading:
            self._cur_title_parts.append(data)
        elif (
            self._saw_reference
            and not self._snippet_done
            and not self._in_reference
            and not self._in_other_anchor
        ):
            if not data or not data.strip():
                if self._cur_snippet_parts and not self._cur_snippet_parts[-1].endswith(" "):
                    self._cur_snippet_parts.append(" ")
                return
            lower_piece = data.lower()
            if any(marker in lower_piece for marker in self._MISSING_TERM_MARKERS):
                self._snippet_done = True
                return
            if self._snippet_len < MAX_SNIPPET_CHARS:
                self._cur_snippet_parts.append(data)
                self._snippet_len += len(data)

    def finalize(self) -> list[tuple[str, str, str]]:
        self._flush()
        return self.results


class _RightDaoHtmlParser(HTMLParser):
    """Stdlib HTML parser for ``rightdao.com/search`` result items."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[tuple[str, str, str]] = []
        self._item_depth = 0
        self._title_depth = 0
        self._desc_depth = 0
        self._in_title_a = False
        self._cur_href = ""
        self._cur_title_parts: list[str] = []
        self._cur_desc_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = set((attr_map.get("class") or "").split())
        if tag == "div":
            if self._item_depth == 0 and "item" in cls:
                self._item_depth = 1
                self._cur_href = ""
                self._cur_title_parts = []
                self._cur_desc_parts = []
                return
            if self._item_depth > 0:
                self._item_depth += 1
                if self._title_depth == 0 and "title" in cls:
                    self._title_depth = 1
                elif self._title_depth > 0:
                    self._title_depth += 1
                if self._desc_depth == 0 and "description" in cls:
                    self._desc_depth = 1
                elif self._desc_depth > 0:
                    self._desc_depth += 1
        elif tag == "a" and self._title_depth > 0 and not self._cur_href:
            href = str(attr_map.get("href") or "").strip()
            if href.startswith(("http://", "https://")):
                self._cur_href = href
                self._in_title_a = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title_a:
            self._in_title_a = False
        elif tag == "div" and self._item_depth > 0:
            if self._title_depth > 0:
                self._title_depth -= 1
            if self._desc_depth > 0:
                self._desc_depth -= 1
            self._item_depth -= 1
            if self._item_depth == 0 and self._cur_href:
                title = "".join(self._cur_title_parts).strip()
                desc = "".join(self._cur_desc_parts).strip()
                self.results.append((title, self._cur_href, desc))
                self._cur_href = ""

    def handle_data(self, data: str) -> None:
        if self._in_title_a:
            self._cur_title_parts.append(data)
        elif self._desc_depth > 0:
            self._cur_desc_parts.append(data)


def parse_seznam_html(html_text: str, *, limit: int) -> list[MetasearchHit]:
    """Parse ``search.seznam.cz`` HTML search results into validated ``MetasearchHit`` entries."""
    if not html_text or 'data-e-a="heading"' not in html_text:
        return []
    parser = _SeznamHtmlParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        return []
    hits: list[MetasearchHit] = []
    for title, href, snippet in parser.finalize():
        if len(hits) >= limit:
            break
        host = (urlparse(href).hostname or "").lower()
        if host.endswith(("seznam.cz", "szn.cz")):
            continue
        hit = _validate_public_hit(title, href, snippet, engine="seznam")
        if hit is not None:
            hits.append(hit)
    return hits


def parse_rightdao_html(html_text: str, *, limit: int) -> list[MetasearchHit]:
    """Parse ``rightdao.com/search`` HTML results into validated ``MetasearchHit`` entries."""
    if not html_text or 'class="item"' not in html_text:
        return []
    parser = _RightDaoHtmlParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        return []
    hits: list[MetasearchHit] = []
    for title, href, snippet in parser.results:
        if len(hits) >= limit:
            break
        host = (urlparse(href).hostname or "").lower()
        if host.endswith("rightdao.com"):
            continue
        hit = _validate_public_hit(title, href, snippet, engine="rightdao")
        if hit is not None:
            hits.append(hit)
    return hits


def _yt_extract_text(node: Any) -> str:
    if isinstance(node, Mapping):
        if isinstance(node.get("simpleText"), str):
            return node["simpleText"].strip()
        runs = node.get("runs")
        if isinstance(runs, list):
            return "".join(str(r.get("text") or "") for r in runs if isinstance(r, Mapping)).strip()
    return ""


def parse_youtube_html(html_text: str, *, limit: int) -> list[MetasearchHit]:
    """Parse YouTube search HTML (``ytInitialData``) into validated ``MetasearchHit`` entries."""
    if not html_text:
        return []
    marker = "var ytInitialData ="
    pos = html_text.find(marker)
    if pos == -1:
        marker = "ytInitialData ="
        pos = html_text.find(marker)
    if pos == -1:
        return []
    start = html_text.find("{", pos + len(marker))
    if start == -1:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(html_text, start)
    except (ValueError, TypeError):
        return []

    hits: list[MetasearchHit] = []
    seen_ids: set[str] = set()
    stack: list[Any] = [data]
    while stack and len(hits) < limit:
        node = stack.pop()
        if isinstance(node, dict):
            vr = node.get("videoRenderer")
            if isinstance(vr, Mapping):
                video_id = str(vr.get("videoId") or "").strip()
                if video_id and video_id not in seen_ids and _YT_VIDEO_ID_RE.match(video_id):
                    title = _yt_extract_text(vr.get("title"))
                    if title:
                        seen_ids.add(video_id)
                        channel = _yt_extract_text(vr.get("ownerText"))
                        published = _yt_extract_text(vr.get("publishedTimeText"))
                        desc = _yt_extract_text(vr.get("descriptionSnippet"))
                        if not desc:
                            detailed = vr.get("detailedMetadataSnippets")
                            if isinstance(detailed, list) and detailed and isinstance(detailed[0], Mapping):
                                desc = _yt_extract_text(detailed[0].get("snippetText"))
                        snippet_parts = [p for p in (channel, published, desc) if p]
                        url = f"https://www.youtube.com/watch?v={video_id}"
                        hit = _validate_public_hit(
                            title, url, " — ".join(snippet_parts), engine="youtube"
                        )
                        if hit is not None:
                            hits.append(hit)
                continue
            for val in reversed(list(node.values())):
                if isinstance(val, (dict, list)):
                    stack.append(val)
        elif isinstance(node, list):
            for val in reversed(node):
                if isinstance(val, (dict, list)):
                    stack.append(val)
    return hits


def parse_bing_rss(xml_text: str, *, limit: int) -> list[MetasearchHit]:
    """Parse Bing RSS search XML into validated ``MetasearchHit`` entries."""
    if not xml_text or "<item" not in xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    hits: list[MetasearchHit] = []
    for item in root.findall(".//item"):
        if len(hits) >= limit:
            break
        raw_link = _unwrap_bing_url(item.findtext("link") or "")
        title = item.findtext("title") or ""
        description = item.findtext("description") or ""
        hit = _validate_public_hit(title, raw_link, description, engine="bing_rss")
        if hit is not None:
            hits.append(hit)
    return hits


def parse_bing_news_rss(xml_text: str, *, limit: int) -> list[MetasearchHit]:
    """Parse Bing News RSS XML into validated ``MetasearchHit`` entries."""
    if not xml_text or "<item" not in xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    hits: list[MetasearchHit] = []
    for item in root.findall(".//item"):
        if len(hits) >= limit:
            break
        raw_link = _unwrap_bing_url(item.findtext("link") or "")
        title = item.findtext("title") or ""
        description = item.findtext("description") or ""
        hit = _validate_public_hit(title, raw_link, description, engine="bing_news_rss")
        if hit is not None:
            hits.append(hit)
    return hits


def parse_ddg_html(html_text: str, *, limit: int) -> list[MetasearchHit]:
    """Parse DuckDuckGo HTML search page into validated ``MetasearchHit`` entries."""
    if not html_text or "result__a" not in html_text:
        return []
    parser = _DDGHtmlParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        return []
    hits: list[MetasearchHit] = []
    for title, href, snippet in parser.finalize():
        if len(hits) >= limit:
            break
        raw_url = _unwrap_ddg_url(href)
        hit = _validate_public_hit(title, raw_url, snippet, engine="ddg_html")
        if hit is not None:
            hits.append(hit)
    return hits


def parse_wikipedia_json(body: Any, *, lang: str, limit: int) -> list[MetasearchHit]:
    """Parse Wikimedia ``action=query&list=search`` JSON response."""
    query_node = body.get("query") if isinstance(body, Mapping) else None
    entries = query_node.get("search") if isinstance(query_node, Mapping) else None
    if not isinstance(entries, list):
        return []
    safe_lang = re.sub(r"[^a-z-]", "", (lang or "pt").lower()) or "pt"
    hits: list[MetasearchHit] = []
    for item in entries[:limit]:
        if not isinstance(item, Mapping):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        slug = quote(title.replace(" ", "_"), safe=":/-_.~")
        url = f"https://{safe_lang}.wikipedia.org/wiki/{slug}"
        snippet = str(item.get("snippet") or "")
        hit = _validate_public_hit(f"{title} — Wikipedia", url, snippet, engine=f"wikipedia_{safe_lang}")
        if hit is not None:
            hits.append(hit)
    return hits


def parse_google_news_rss(xml_text: str, *, limit: int) -> list[MetasearchHit]:
    """Parse Google News RSS XML into validated ``MetasearchHit`` entries."""
    if not xml_text or "<item" not in xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    hits: list[MetasearchHit] = []
    for item in root.findall(".//item"):
        if len(hits) >= limit:
            break
        raw_link = (item.findtext("link") or "").strip()
        title = item.findtext("title") or ""
        source = (item.findtext("source") or "").strip()
        desc = item.findtext("description") or ""
        clean_desc = _clean_text(desc, max_chars=260)
        snippet_parts = [p for p in (source, clean_desc) if p]
        hit = _validate_public_hit(title, raw_link, " — ".join(snippet_parts), engine="google_news_rss")
        if hit is not None:
            hits.append(hit)
    return hits


def parse_github_repos_json(body: Any, *, limit: int) -> list[MetasearchHit]:
    """Parse GitHub ``/search/repositories`` JSON response into validated ``MetasearchHit`` entries."""
    items = body.get("items") if isinstance(body, Mapping) else None
    if not isinstance(items, list):
        return []
    hits: list[MetasearchHit] = []
    for item in items:
        if len(hits) >= limit:
            break
        if not isinstance(item, Mapping):
            continue
        full_name = str(item.get("full_name") or "").strip()
        html_url = str(item.get("html_url") or "").strip()
        if not full_name or not html_url:
            continue
        desc = str(item.get("description") or "").strip()
        topics = item.get("topics")
        topic_str = ""
        if isinstance(topics, list):
            clean_topics = [str(t).strip() for t in topics[:5] if str(t).strip()]
            if clean_topics:
                topic_str = f"[{', '.join(clean_topics)}]"
        snippet = " ".join(p for p in (desc, topic_str) if p)
        hit = _validate_public_hit(f"{full_name} — GitHub", html_url, snippet, engine="github")
        if hit is not None:
            hits.append(hit)
    return hits


def parse_stackexchange_json(body: Any, *, limit: int) -> list[MetasearchHit]:
    """Parse StackExchange ``/2.3/search/advanced`` JSON response."""
    items = body.get("items") if isinstance(body, Mapping) else None
    if not isinstance(items, list):
        return []
    hits: list[MetasearchHit] = []
    for item in items:
        if len(hits) >= limit:
            break
        if not isinstance(item, Mapping):
            continue
        title = str(item.get("title") or "").strip()
        link = str(item.get("link") or "").strip()
        if not title or not link:
            continue
        tags = item.get("tags")
        tag_str = ""
        if isinstance(tags, list):
            clean_tags = [str(t).strip() for t in tags[:5] if str(t).strip()]
            if clean_tags:
                tag_str = f"[{', '.join(clean_tags)}]"
        score = item.get("score")
        answered = bool(item.get("is_answered"))
        meta = f"Stack Overflow {tag_str}".strip()
        if isinstance(score, int):
            meta += f" — {score} votes"
        if answered:
            meta += ", answered"
        hit = _validate_public_hit(title, link, meta, engine="stackoverflow")
        if hit is not None:
            hits.append(hit)
    return hits


def parse_hn_algolia_json(body: Any, *, limit: int) -> list[MetasearchHit]:
    """Parse Hacker News Algolia ``/api/v1/search`` JSON response."""
    entries = body.get("hits") if isinstance(body, Mapping) else None
    if not isinstance(entries, list):
        return []
    hits: list[MetasearchHit] = []
    for item in entries:
        if len(hits) >= limit:
            break
        if not isinstance(item, Mapping):
            continue
        title = str(item.get("title") or item.get("story_title") or "").strip()
        if not title:
            continue
        object_id = str(item.get("objectID") or "").strip()
        raw_url = str(item.get("url") or "").strip()
        if not raw_url and object_id.isdigit():
            raw_url = f"https://news.ycombinator.com/item?id={object_id}"
        if not raw_url:
            continue
        story_text = str(item.get("story_text") or "").strip()
        if story_text:
            snippet = story_text
        else:
            points = item.get("points")
            comments = item.get("num_comments")
            parts = ["Hacker News"]
            if isinstance(points, int):
                parts.append(f"{points} pts")
            if isinstance(comments, int):
                parts.append(f"{comments} comments")
            snippet = " — ".join(parts)
        hit = _validate_public_hit(title, raw_url, snippet, engine="hn_algolia")
        if hit is not None:
            hits.append(hit)
    return hits


def _detect_query_lang(query: str) -> str:
    return "pt" if _PT_HINT_RE.search(query or "") else "en"


def _strip_site_operators(query: str) -> str:
    cleaned = _SITE_OPERATOR_RE.sub("", query or "").replace("(", " ").replace(")", " ")
    return _WS_RE.sub(" ", cleaned).strip()


def _query_restricts_domains_away_from(query: str, host_suffix: str) -> bool:
    sites = [m.group(1).lower().removeprefix("www.").split("/", 1)[0] for m in _SITE_OPERATOR_RE.finditer(query or "")]
    if not sites:
        return False
    return not any(site == host_suffix or site.endswith("." + host_suffix) for site in sites)


def _query_targets_domain(parsed: _ParsedQuery, host_suffix: str) -> bool:
    return any(host == host_suffix or host.endswith("." + host_suffix) for host, _path in parsed.site_filters)


def _fuse_rrf(
    ranked_lists: Sequence[tuple[float, Sequence[MetasearchHit]]],
    *,
    limit: int,
    parsed_query: _ParsedQuery | None = None,
) -> list[MetasearchHit]:
    """Merge ranked hit lists using Reciprocal Rank Fusion with optional relevance filtering."""
    scores: dict[str, float] = {}
    best_hit: dict[str, MetasearchHit] = {}
    for weight, hits in ranked_lists:
        rank = 0
        for hit in hits:
            coverage = 1.0
            if parsed_query is not None:
                rel = evaluate_hit_relevance(hit, parsed_query)
                if rel is None:
                    continue
                coverage = rel
            rank += 1
            key = _canonical_url_key(hit.url)
            coverage_boost = 0.25 + (1.25 * (coverage**1.5))
            scores[key] = scores.get(key, 0.0) + ((weight / (_RRF_K + rank)) * coverage_boost)
            existing = best_hit.get(key)
            if existing is None or (not existing.snippet and hit.snippet):
                best_hit[key] = hit
    ordered_keys = sorted(scores.keys(), key=lambda k: scores[k], reverse=True)
    return [best_hit[k] for k in ordered_keys[:limit]]


def _validate_searxng_base_url(endpoint: str) -> str:
    """Validate a SearXNG base URL.

    Allows explicit local/loopback self-hosted instances (``http://localhost:8080``,
    ``http://127.0.0.1:8080``) as well as public HTTPS URLs, while rejecting non-HTTP
    schemes or malformed URLs. Returned search result URLs are always filtered through
    ``_public_url`` independently.
    """
    raw = str(endpoint or "").strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise AgentToolError("SearXNG endpoint must be a valid http:// or https:// URL")
    if parsed.username or parsed.password:
        raise AgentToolError("SearXNG endpoint must not embed credentials in the URL")
    host = parsed.hostname.lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return raw
    return _public_url(raw).rstrip("/")


class SearxngSearchClient:
    """SearchClient adapter for a self-hosted SearXNG instance (``/search?format=json``)."""

    def __init__(
        self,
        base_url: str,
        client: httpx.Client | None = None,
        *,
        timeout: float = METASEARCH_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = _validate_searxng_base_url(base_url)
        self._search_url = (
            self._base_url if self._base_url.endswith("/search") else f"{self._base_url}/search"
        )
        self._client = client or httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"Accept": "application/json", "User-Agent": _WIKIMEDIA_HEADERS["User-Agent"]},
        )
        self._owns_client = client is None

    def search(self, query: str, *, limit: int = 5) -> list[Any]:
        from .web_search import SearchResult

        bounded = max(1, min(int(limit), MAX_SEARCH_RESULTS))
        response = self._client.get(
            self._search_url,
            params={"q": str(query)[:400], "format": "json", "language": "auto"},
        )
        response.raise_for_status()
        try:
            body = response.json()
        except (TypeError, ValueError):
            return []
        entries = body.get("results") if isinstance(body, Mapping) else None
        if not isinstance(entries, list):
            return []
        results: list[SearchResult] = []
        seen: set[str] = set()
        for item in entries:
            if len(results) >= bounded:
                break
            if not isinstance(item, Mapping):
                continue
            hit = _validate_public_hit(
                str(item.get("title") or ""),
                str(item.get("url") or ""),
                str(item.get("content") or item.get("snippet") or ""),
                engine="searxng",
            )
            if hit is None:
                continue
            key = _canonical_url_key(hit.url)
            if key in seen:
                continue
            seen.add(key)
            results.append(SearchResult(hit.title, hit.url, hit.snippet))
        return results

    def redact_text(self, value: object) -> str:
        return str(value)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


class NativeMetasearchClient:
    """Zero-config, open-source native metasearch client for Orin.

    Queries multiple open-access search engines without any external paid API key,
    filtering hits with a deterministic relevance check, fusing results via Reciprocal
    Rank Fusion (RRF), and enforcing SSRF-safe public URLs.
    """

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        timeout: float = METASEARCH_TIMEOUT_SECONDS,
        searxng_url: str | None = None,
    ) -> None:
        self._client = client or httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers=_BROWSER_HEADERS,
        )
        self._owns_client = client is None
        self._searxng: SearxngSearchClient | None = (
            SearxngSearchClient(searxng_url, client=self._client, timeout=timeout)
            if searxng_url and searxng_url.strip()
            else None
        )

    def _query_seznam(self, query: str, limit: int) -> list[MetasearchHit]:
        resp = self._client.get(
            "https://search.seznam.cz/",
            params={"q": query},
            headers=_BROWSER_HEADERS,
        )
        if resp.status_code != 200:
            return []
        return parse_seznam_html(resp.text, limit=limit)

    def _query_rightdao(self, query: str, limit: int) -> list[MetasearchHit]:
        resp = self._client.get(
            "https://rightdao.com/search",
            params={"q": query},
            headers=_BROWSER_HEADERS,
        )
        if resp.status_code != 200:
            return []
        return parse_rightdao_html(resp.text, limit=limit)

    def _query_google_news_rss(self, query: str, limit: int) -> list[MetasearchHit]:
        if _query_restricts_domains_away_from(query, "news.google.com"):
            return []
        lang = _detect_query_lang(query)
        params = (
            {"q": query, "hl": "pt-BR", "gl": "BR", "ceid": "BR:pt-419"}
            if lang == "pt"
            else {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
        )
        resp = self._client.get(
            "https://news.google.com/rss/search",
            params=params,
            headers=_BROWSER_HEADERS,
        )
        if resp.status_code != 200:
            return []
        return parse_google_news_rss(resp.text, limit=limit)

    def _query_bing_news_rss(self, query: str, limit: int) -> list[MetasearchHit]:
        lang = _detect_query_lang(query)
        params: dict[str, str] = {"q": query, "format": "rss"}
        if lang == "pt":
            params["mkt"] = "pt-BR"
        resp = self._client.get(
            "https://www.bing.com/news/search",
            params=params,
            headers=_BROWSER_HEADERS,
        )
        if resp.status_code != 200:
            return []
        return parse_bing_news_rss(resp.text, limit=limit)

    def _query_youtube(self, query: str, limit: int) -> list[MetasearchHit]:
        if _query_restricts_domains_away_from(query, "youtube.com"):
            return []
        clean_q = _strip_site_operators(query)
        if not clean_q:
            return []
        resp = self._client.get(
            "https://www.youtube.com/results",
            params={"search_query": clean_q[:300]},
            headers=_BROWSER_HEADERS,
        )
        if resp.status_code != 200:
            return []
        return parse_youtube_html(resp.text, limit=limit)

    def _query_github(self, query: str, limit: int) -> list[MetasearchHit]:
        if _query_restricts_domains_away_from(query, "github.com"):
            return []
        clean_q = _strip_site_operators(query)
        if not clean_q:
            return []
        resp = self._client.get(
            "https://api.github.com/search/repositories",
            params={"q": clean_q[:256], "per_page": min(limit, 8)},
            headers=_GITHUB_HEADERS,
        )
        if resp.status_code != 200:
            return []
        try:
            body = resp.json()
        except (TypeError, ValueError):
            return []
        return parse_github_repos_json(body, limit=limit)

    def _query_stackoverflow(self, query: str, limit: int) -> list[MetasearchHit]:
        if _query_restricts_domains_away_from(query, "stackoverflow.com"):
            return []
        clean_q = _strip_site_operators(query)
        if not clean_q:
            return []
        resp = self._client.get(
            "https://api.stackexchange.com/2.3/search/advanced",
            params={
                "order": "desc",
                "sort": "relevance",
                "q": clean_q[:256],
                "site": "stackoverflow",
                "pagesize": min(limit, 8),
            },
            headers=_WIKIMEDIA_HEADERS,
        )
        if resp.status_code != 200:
            return []
        try:
            body = resp.json()
        except (TypeError, ValueError):
            return []
        return parse_stackexchange_json(body, limit=limit)

    def _query_hn_algolia(self, query: str, limit: int) -> list[MetasearchHit]:
        clean_q = _strip_site_operators(query)
        if not clean_q:
            return []
        resp = self._client.get(
            "https://hn.algolia.com/api/v1/search",
            params={"query": clean_q[:256], "tags": "story", "hitsPerPage": min(limit, 8)},
            headers=_WIKIMEDIA_HEADERS,
        )
        if resp.status_code != 200:
            return []
        try:
            body = resp.json()
        except (TypeError, ValueError):
            return []
        return parse_hn_algolia_json(body, limit=limit)

    def _query_wikipedia(self, query: str, limit: int) -> list[MetasearchHit]:
        if _query_restricts_domains_away_from(query, "wikipedia.org"):
            return []
        clean_q = _strip_site_operators(query)
        if not clean_q:
            return []
        lang = _detect_query_lang(clean_q)
        resp = self._client.get(
            f"https://{lang}.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": clean_q[:300],
                "format": "json",
                "srlimit": min(limit, 5),
            },
            headers=_WIKIMEDIA_HEADERS,
        )
        if resp.status_code != 200:
            return []
        try:
            body = resp.json()
        except (TypeError, ValueError):
            return []
        return parse_wikipedia_json(body, lang=lang, limit=limit)

    def _run_batch(
        self,
        engines: Sequence[tuple[str, float, Callable[[str, int], list[MetasearchHit]]]],
        query: str,
        limit: int,
        ranked: list[tuple[float, list[MetasearchHit]]],
        network_errors: list[httpx.HTTPError],
    ) -> bool:
        if not engines:
            return False
        any_succeeded = False
        with ThreadPoolExecutor(max_workers=len(engines)) as pool:
            futures = {
                pool.submit(fn, query, limit): (name, weight)
                for name, weight, fn in engines
            }
            for fut in as_completed(futures):
                name, weight = futures[fut]
                try:
                    hits = fut.result()
                    any_succeeded = True
                    if hits:
                        ranked.append((weight, hits))
                except httpx.HTTPError as err:
                    network_errors.append(err)
                    _LOGGER.debug("Native metasearch engine %s HTTP error: %s", name, err)
                except Exception:
                    _LOGGER.debug("Native metasearch engine %s unexpected error", name, exc_info=True)
        return any_succeeded

    def search(self, query: str, *, limit: int = 5) -> list[Any]:
        from .web_search import SearchResult

        clean_query = str(query or "").strip()[:400]
        if not clean_query:
            return []
        bounded = max(1, min(int(limit), MAX_SEARCH_RESULTS))
        fetch_limit = min(MAX_SEARCH_RESULTS, max(bounded, 8))
        parsed = _parse_query(clean_query)

        ranked: list[tuple[float, list[MetasearchHit]]] = []
        network_errors: list[httpx.HTTPError] = []
        any_succeeded = False

        # Optional local SearXNG gets top priority when configured.
        if self._searxng is not None:
            try:
                sx_results = self._searxng.search(clean_query, limit=fetch_limit)
                any_succeeded = True
                if sx_results:
                    ranked.append(
                        (
                            1.5,
                            [
                                MetasearchHit(r.title, r.url, r.snippet, engine="searxng")
                                for r in sx_results
                            ],
                        )
                    )
            except httpx.HTTPError as err:
                network_errors.append(err)
            except Exception:
                _LOGGER.debug("SearXNG search failed inside NativeMetasearchClient", exc_info=True)

        query_lang = _detect_query_lang(clean_query)
        is_pt = query_lang == "pt" and not parsed.site_filters

        primary_engines: list[tuple[str, float, Callable[[str, int], list[MetasearchHit]]]] = [
            ("seznam", 0.75 if is_pt else 1.3, self._query_seznam),
            ("rightdao", 0.75 if is_pt else 0.85, self._query_rightdao),
        ]
        fallback_engines: list[tuple[str, float, Callable[[str, int], list[MetasearchHit]]]] = []

        if parsed.site_filters:
            if _query_targets_domain(parsed, "github.com"):
                primary_engines.append(("github", 1.25, self._query_github))
            if _query_targets_domain(parsed, "stackoverflow.com"):
                primary_engines.append(("stackoverflow", 1.2, self._query_stackoverflow))
            if _query_targets_domain(parsed, "youtube.com"):
                primary_engines.append(("youtube", 1.2, self._query_youtube))
            if _query_targets_domain(parsed, "wikipedia.org"):
                primary_engines.append(("wikipedia", 1.2, self._query_wikipedia))
            fallback_engines.append(("hn_algolia", 0.85, self._query_hn_algolia))
        else:
            primary_engines.extend(
                [
                    ("google_news_rss", 1.05 if is_pt else 1.0, self._query_google_news_rss),
                    ("bing_news_rss", 0.95, self._query_bing_news_rss),
                    ("youtube", 1.0 if is_pt else 0.75, self._query_youtube),
                ]
            )
            fallback_engines.extend(
                [
                    ("stackoverflow", 0.95, self._query_stackoverflow),
                    ("github", 0.9, self._query_github),
                    ("hn_algolia", 0.85, self._query_hn_algolia),
                    ("wikipedia", 0.75, self._query_wikipedia),
                ]
            )

        if self._run_batch(primary_engines, clean_query, fetch_limit, ranked, network_errors):
            any_succeeded = True

        fused = _fuse_rrf(ranked, limit=bounded, parsed_query=parsed)

        if len(fused) < bounded and fallback_engines:
            if self._run_batch(fallback_engines, clean_query, fetch_limit, ranked, network_errors):
                any_succeeded = True
            fused = _fuse_rrf(ranked, limit=bounded, parsed_query=parsed)

        if not fused and network_errors and not any_succeeded:
            raise network_errors[0]

        return [SearchResult(hit.title, hit.url, hit.snippet) for hit in fused]

    def redact_text(self, value: object) -> str:
        return str(value)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


__all__ = [
    "METASEARCH_TIMEOUT_SECONDS",
    "MetasearchHit",
    "NativeMetasearchClient",
    "SearxngSearchClient",
    "evaluate_hit_relevance",
    "parse_bing_news_rss",
    "parse_bing_rss",
    "parse_ddg_html",
    "parse_github_repos_json",
    "parse_google_news_rss",
    "parse_hn_algolia_json",
    "parse_rightdao_html",
    "parse_seznam_html",
    "parse_stackexchange_json",
    "parse_wikipedia_json",
    "parse_youtube_html",
]
