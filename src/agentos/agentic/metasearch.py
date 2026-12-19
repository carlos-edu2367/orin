"""Native open-source metasearch engine for Orin (zero external API keys required).

Combines open-access web search sources using only ``httpx`` and the Python standard
library (100% self-contained for local desktop/PyInstaller and server deployments):

- **Bing RSS** (``https://www.bing.com/search?format=rss``): clean XML web results with
  native ``site:`` operator and multilingual support.
- **DuckDuckGo HTML** (``https://html.duckduckgo.com/html/``): privacy-first web results
  when available without JS/bot challenge.
- **Wikipedia Action API** (``pt.wikipedia.org`` / ``en.wikipedia.org``): open-source
  encyclopedic fallback using a Wikimedia-compliant User-Agent.
- **Google News RSS** (``https://news.google.com/rss/search``): supplemental recent-events
  fallback when primary web engines return fewer results than requested.
- **SearXNG** (``SearxngSearchClient``): optional adapter for a user's self-hosted
  SearXNG instance (``/search?format=json``).

All returned result URLs pass through ``_public_url`` to prevent SSRF, titles and
snippets are strictly bounded, and multiple engine rankings are merged via
Reciprocal Rank Fusion (RRF) with URL canonicalization and deduplication.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
import logging
import re
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urlparse, urlunparse
import xml.etree.ElementTree as ET

import httpx

from .agent_tools import AgentToolError, _public_url

_LOGGER = logging.getLogger(__name__)

METASEARCH_TIMEOUT_SECONDS = 12.0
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
    "Accept": "application/rss+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

_WIKIMEDIA_HEADERS: dict[str, str] = {
    "User-Agent": "OrinSearch/1.0 (https://github.com/carlos-edu2367/orin; local-first assistant)",
    "Accept": "application/json",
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
_SITE_OPERATOR_RE = re.compile(r"\bsite:([^\s)]+)", re.IGNORECASE)
_PT_HINT_RE = re.compile(
    r"[ãõçáéíóúâêôà]|\b(?:como|qual|quais|onde|quando|hoje|agora|brasil|sobre|para|melhor|preço|temperatura|notícias)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class MetasearchHit:
    title: str
    url: str
    snippet: str
    engine: str = ""


def _clean_text(value: object, *, max_chars: int) -> str:
    raw = unescape(str(value or ""))
    no_tags = _HTML_TAG_RE.sub(" ", raw)
    return _WS_RE.sub(" ", no_tags).strip()[:max_chars]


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
    """Decode ``bing.com/ck/a?...&u=a1<base64url>`` click-redirect links when present."""
    url = (raw_url or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.endswith("bing.com") and parsed.path.startswith("/ck/a"):
        params = parse_qs(parsed.query)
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
        pub_date = (item.findtext("pubDate") or "").strip()
        desc = item.findtext("description") or ""
        snippet_parts = [p for p in (source, pub_date, _clean_text(desc, max_chars=260)) if p]
        hit = _validate_public_hit(title, raw_link, " — ".join(snippet_parts), engine="google_news_rss")
        if hit is not None:
            hits.append(hit)
    return hits


def _detect_wiki_lang(query: str) -> str:
    return "pt" if _PT_HINT_RE.search(query or "") else "en"


def _query_restricts_domains_away_from(query: str, host_suffix: str) -> bool:
    sites = [m.group(1).lower().removeprefix("www.") for m in _SITE_OPERATOR_RE.finditer(query or "")]
    if not sites:
        return False
    return not any(site == host_suffix or site.endswith("." + host_suffix) for site in sites)


def _fuse_rrf(
    ranked_lists: Sequence[tuple[float, Sequence[MetasearchHit]]],
    *,
    limit: int,
) -> list[MetasearchHit]:
    """Reciprocal Rank Fusion with canonical URL deduplication."""
    scores: dict[str, float] = {}
    best_hit: dict[str, MetasearchHit] = {}
    for weight, hits in ranked_lists:
        for rank, hit in enumerate(hits, start=1):
            key = _canonical_url_key(hit.url)
            scores[key] = scores.get(key, 0.0) + (weight / (_RRF_K + rank))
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
    fusing results via Reciprocal Rank Fusion (RRF) and enforcing SSRF-safe public URLs.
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

    def _query_bing_rss(self, query: str, limit: int) -> list[MetasearchHit]:
        resp = self._client.get(
            "https://www.bing.com/search",
            params={"q": query, "format": "rss", "setlang": "pt-BR"},
            headers=_BROWSER_HEADERS,
        )
        resp.raise_for_status()
        return parse_bing_rss(resp.text, limit=limit)

    def _query_ddg_html(self, query: str, limit: int) -> list[MetasearchHit]:
        resp = self._client.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            headers={**_BROWSER_HEADERS, "Referer": "https://html.duckduckgo.com/"},
        )
        # 202 indicates bot/rate challenge; treat cleanly as empty so surviving engines win.
        if resp.status_code != 200:
            return []
        return parse_ddg_html(resp.text, limit=limit)

    def _query_wikipedia(self, query: str, limit: int) -> list[MetasearchHit]:
        if _query_restricts_domains_away_from(query, "wikipedia.org"):
            return []
        clean_q = _SITE_OPERATOR_RE.sub("", query).replace("(", " ").replace(")", " ")
        clean_q = _WS_RE.sub(" ", clean_q).strip()
        if not clean_q:
            return []
        lang = _detect_wiki_lang(clean_q)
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

    def _query_google_news_rss(self, query: str, limit: int) -> list[MetasearchHit]:
        if _query_restricts_domains_away_from(query, "news.google.com"):
            return []
        resp = self._client.get(
            "https://news.google.com/rss/search",
            params={"q": query, "hl": "pt-BR", "gl": "BR", "ceid": "BR:pt-419"},
            headers=_BROWSER_HEADERS,
        )
        if resp.status_code != 200:
            return []
        return parse_google_news_rss(resp.text, limit=limit)

    def search(self, query: str, *, limit: int = 5) -> list[Any]:
        from .web_search import SearchResult

        clean_query = str(query or "").strip()[:400]
        if not clean_query:
            return []
        bounded = max(1, min(int(limit), MAX_SEARCH_RESULTS))
        fetch_limit = min(MAX_SEARCH_RESULTS, max(bounded, 8))

        ranked: list[tuple[float, list[MetasearchHit]]] = []
        network_errors: list[httpx.HTTPError] = []

        # Optional local SearXNG gets top priority when configured.
        if self._searxng is not None:
            try:
                sx_results = self._searxng.search(clean_query, limit=fetch_limit)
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

        primary_engines: list[tuple[str, float, Callable[[str, int], list[MetasearchHit]]]] = [
            ("bing_rss", 1.2, self._query_bing_rss),
            ("ddg_html", 1.0, self._query_ddg_html),
        ]

        with ThreadPoolExecutor(max_workers=len(primary_engines)) as pool:
            futures = {
                pool.submit(fn, clean_query, fetch_limit): (name, weight)
                for name, weight, fn in primary_engines
            }
            for fut in as_completed(futures):
                name, weight = futures[fut]
                try:
                    hits = fut.result()
                    if hits:
                        ranked.append((weight, hits))
                except httpx.HTTPError as err:
                    network_errors.append(err)
                    _LOGGER.debug("Native metasearch engine %s HTTP error: %s", name, err)
                except Exception:
                    _LOGGER.debug("Native metasearch engine %s unexpected error", name, exc_info=True)

        fused = _fuse_rrf(ranked, limit=bounded)

        # Supplement with Wikipedia & Google News RSS when primary engines came back sparse.
        if len(fused) < bounded:
            fallback_engines: list[tuple[str, float, Callable[[str, int], list[MetasearchHit]]]] = [
                ("wikipedia", 0.7, self._query_wikipedia),
                ("google_news_rss", 0.6, self._query_google_news_rss),
            ]
            with ThreadPoolExecutor(max_workers=len(fallback_engines)) as pool:
                futures = {
                    pool.submit(fn, clean_query, bounded): (name, weight)
                    for name, weight, fn in fallback_engines
                }
                for fut in as_completed(futures):
                    name, weight = futures[fut]
                    try:
                        hits = fut.result()
                        if hits:
                            ranked.append((weight, hits))
                    except httpx.HTTPError as err:
                        network_errors.append(err)
                        _LOGGER.debug("Native metasearch fallback %s HTTP error: %s", name, err)
                    except Exception:
                        _LOGGER.debug("Native metasearch fallback %s unexpected error", name, exc_info=True)
            fused = _fuse_rrf(ranked, limit=bounded)

        if not fused and network_errors:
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
    "parse_bing_rss",
    "parse_ddg_html",
    "parse_google_news_rss",
    "parse_wikipedia_json",
]
