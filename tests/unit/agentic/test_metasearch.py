"""Offline unit tests for native metasearch parsers, relevance filter, and resilience."""
from __future__ import annotations

import json

import httpx
import pytest

from agentos.agentic.metasearch import (
    MetasearchHit,
    NativeMetasearchClient,
    evaluate_hit_relevance,
    parse_bing_news_rss,
    parse_github_repos_json,
    parse_google_news_rss,
    parse_hn_algolia_json,
    parse_rightdao_html,
    parse_seznam_html,
    parse_stackexchange_json,
    parse_youtube_html,
)
from agentos.agentic.web_search import SearchResult


def test_parse_seznam_html_extracts_results_and_strips_neobsahuje_block() -> None:
    html = """<!DOCTYPE html><html><body>
      <div class="card">
        <h3><a data-e-a="heading" href="https://code.claude.com/docs/en/changelog">
          <span><b class="sec">Claude Code</b> <b class="sec">changelog</b> - Claude Code Docs</span>
        </a></h3>
        <a data-e-a="reference" href="https://code.claude.com/docs/en/changelog">code.claude.com/docs/en/changelog</a>
        <div><span>The <b class="sec">sqlite</b>3_<b class="sec">wal</b>_<b class="sec">checkpoint</b> API docs.</span></div>
        <div><span>Neobsahuje <span>2027</span> <span>tendências</span> <span>edição</span></span></div>
      </div>
      <div class="card">
        <h3><a data-e-a="heading" href="https://www.seznam.cz/internal"><span>Seznam Internal</span></a></h3>
        <a data-e-a="reference" href="https://www.seznam.cz/internal">seznam.cz</a>
        <div><span>Internal link must be ignored.</span></div>
      </div>
      <div class="card">
        <h3><a data-e-a="heading" href="http://127.0.0.1:8080/admin"><span>Private Host</span></a></h3>
        <a data-e-a="reference" href="http://127.0.0.1:8080/admin">127.0.0.1</a>
        <div><span>Must be dropped by SSRF guard.</span></div>
      </div>
    </body></html>"""

    hits = parse_seznam_html(html, limit=5)

    assert len(hits) == 1
    assert hits[0].title == "Claude Code changelog - Claude Code Docs"
    assert hits[0].url == "https://code.claude.com/docs/en/changelog"
    assert "sqlite3_wal_checkpoint" in hits[0].snippet
    assert "Neobsahuje" not in hits[0].snippet
    assert "tendências" not in hits[0].snippet


def test_parse_rightdao_html_extracts_items_and_filters_private_urls() -> None:
    html = """<html><body><div class="results">
      <div class="item">
        <div class="title"><a href="https://www.sqlite.org/c3ref/wal_checkpoint_v2.html"><div class="ellipsis-lg">Checkpoint a database<s></s></div></a></div>
        <div class="description"><span class="date"></span>The sqlite3_<span class="em">wal</span>_<span class="em">checkpoint</span>_v2() interface runs a checkpoint.</div>
      </div>
      <div class="item">
        <div class="title"><a href="http://10.0.0.5/secret"><div>Internal</div></a></div>
        <div class="description">Private IP must be dropped.</div>
      </div>
      <div class="item">
        <div class="title"><a href="https://rightdao.com/search/help"><div>Help</div></a></div>
        <div class="description">Self link ignored.</div>
      </div>
    </div></body></html>"""

    hits = parse_rightdao_html(html, limit=5)

    assert len(hits) == 1
    assert hits[0].title == "Checkpoint a database"
    assert hits[0].url == "https://www.sqlite.org/c3ref/wal_checkpoint_v2.html"
    assert "sqlite3_wal_checkpoint_v2()" in hits[0].snippet


def test_parse_youtube_html_extracts_video_renderers() -> None:
    payload = {
        "contents": {
            "twoColumnSearchResultsRenderer": {
                "primaryContents": {
                    "sectionListRenderer": {
                        "contents": [
                            {
                                "itemSectionRenderer": {
                                    "contents": [
                                        {
                                            "videoRenderer": {
                                                "videoId": "abc123XYZ09",
                                                "title": {"runs": [{"text": "Tendências de Web Design 2027"}]},
                                                "ownerText": {"runs": [{"text": "Design Lab"}]},
                                                "publishedTimeText": {"simpleText": "há 1 mês"},
                                                "detailedMetadataSnippets": [
                                                    {
                                                        "snippetText": {
                                                            "runs": [{"text": "As principais tendências de web design para 2027."}]
                                                        }
                                                    }
                                                ],
                                            }
                                        },
                                        {
                                            "videoRenderer": {
                                                "videoId": "../bad-id",
                                                "title": {"runs": [{"text": "Invalid ID"}]},
                                            }
                                        },
                                    ]
                                }
                            }
                        ]
                    }
                }
            }
        }
    }
    html = f"<html><head><script>var ytInitialData = {json.dumps(payload)};</script></head></html>"

    hits = parse_youtube_html(html, limit=5)

    assert len(hits) == 1
    assert hits[0].title == "Tendências de Web Design 2027"
    assert hits[0].url == "https://www.youtube.com/watch?v=abc123XYZ09"
    assert "Design Lab" in hits[0].snippet
    assert "tendências de web design para 2027" in hits[0].snippet


def test_parse_bing_news_rss_unwraps_apiclick_and_filters_private() -> None:
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>Claude Code CLI changelog released</title>
        <link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3a%2f%2farstechnica.com%2fai%2fclaude-code%2f</link>
        <description>Release notes for Claude Code CLI.</description>
      </item>
      <item>
        <title>Localhost leak</title>
        <link>http://www.bing.com/news/apiclick.aspx?url=http%3a%2f%2f169.254.169.254%2flatest</link>
        <description>Should be dropped.</description>
      </item>
    </channel></rss>"""

    hits = parse_bing_news_rss(xml, limit=5)

    assert len(hits) == 1
    assert hits[0].url == "https://arstechnica.com/ai/claude-code/"
    assert hits[0].title == "Claude Code CLI changelog released"


def test_parse_github_stackexchange_hn_and_gnews() -> None:
    gh_hits = parse_github_repos_json(
        {
            "items": [
                {
                    "full_name": "OpenShot/openshot-qt",
                    "html_url": "https://github.com/OpenShot/openshot-qt",
                    "description": "Free and open-source video editor",
                    "topics": ["video-editor", "python"],
                }
            ]
        },
        limit=5,
    )
    assert len(gh_hits) == 1
    assert gh_hits[0].url == "https://github.com/OpenShot/openshot-qt"
    assert "video-editor" in gh_hits[0].snippet

    so_hits = parse_stackexchange_json(
        {
            "items": [
                {
                    "title": "How to run SQLite WAL checkpoint in Python?",
                    "link": "https://stackoverflow.com/questions/54796705/wal-checkpoint",
                    "tags": ["python", "sqlite"],
                    "score": 19,
                    "is_answered": True,
                }
            ]
        },
        limit=5,
    )
    assert len(so_hits) == 1
    assert so_hits[0].url.startswith("https://stackoverflow.com/questions/")
    assert "answered" in so_hits[0].snippet

    hn_hits = parse_hn_algolia_json(
        {
            "hits": [
                {
                    "objectID": "424242",
                    "title": "Show HN: SQLite WAL checkpoint monitor",
                    "url": "",
                    "points": 88,
                    "num_comments": 14,
                }
            ]
        },
        limit=5,
    )
    assert len(hn_hits) == 1
    assert hn_hits[0].url == "https://news.ycombinator.com/item?id=424242"

    gnews_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>Tendências de Design Gráfico para 2027</title>
        <link>https://news.google.com/rss/articles/CBMiExample</link>
        <pubDate>Tue, 22 Dec 2026 12:00:00 GMT</pubDate>
        <source>Follow the Colours</source>
        <description>Guia de tendências visuais para 2027.</description>
      </item>
    </channel></rss>"""
    gn_hits = parse_google_news_rss(gnews_xml, limit=5)
    assert len(gn_hits) == 1
    assert "2026" not in gn_hits[0].snippet  # raw pubDate omitted so it does not spoof year relevance


def test_relevance_filter_drops_single_word_junk_and_respects_accents_and_stopwords() -> None:
    query = "Novas técnicas e tendências de edição de vídeo para YouTube 2027"

    junk_hits = [
        MetasearchHit("AO VIVO | Rádio Novas de Paz 88,1 FM - YouTube", "https://www.youtube.com/@radionovas/live", "Louvor ao vivo"),
        MetasearchHit("Nova Concursos - Cursos para Concursos Públicos", "https://www.novaconcursos.com.br/", "Estude para concursos"),
        MetasearchHit("Dicionário de Sinônimos e Antônimos", "https://example.org/dicionario", "Significado de palavras"),
        MetasearchHit("CBF oficializa mudanças para o Brasileirão de 2027", "https://example.org/espn", "Campeonato brasileiro 2027"),
        MetasearchHit("TRACE anuncia edição atualizada 2017", "https://example.org/trace", "Oct 12, 2017 - tendências e técnicas de risco"),
    ]
    for junk in junk_hits:
        assert evaluate_hit_relevance(junk, query) is None, f"Should drop junk: {junk.title}"

    good_hit = MetasearchHit(
        "Tendencias de edicao de video para YouTube em 2027",
        "https://www.youtube.com/watch?v=good1234567",
        "Novas tecnicas de edicao para criadores.",
    )
    score = evaluate_hit_relevance(good_hit, query)
    assert score is not None and score >= 0.8


def test_relevance_filter_enforces_site_operator_and_quoted_phrases() -> None:
    site_query = "site:github.com openshot"
    assert evaluate_hit_relevance(
        MetasearchHit("OpenShot Video Editor", "https://www.openshot.org/", "OpenShot video editor"),
        site_query,
    ) is None
    assert evaluate_hit_relevance(
        MetasearchHit("Fake mirror", "https://github.com.evil.example/openshot", "openshot repo"),
        site_query,
    ) is None
    assert evaluate_hit_relevance(
        MetasearchHit("OpenShot/openshot-qt", "https://github.com/OpenShot/openshot-qt", "Video editor"),
        site_query,
    ) == 1.0

    phrase_query = '"wal checkpoint" sqlite'
    assert evaluate_hit_relevance(
        MetasearchHit("SQLite WAL mode guide", "https://example.org/wal", "How checkpoint works in SQLite"),
        phrase_query,
    ) is None
    assert evaluate_hit_relevance(
        MetasearchHit("SQLite WAL_Checkpoint API", "https://www.sqlite.org/c3ref/wal_checkpoint.html", "Database checkpoint"),
        phrase_query,
    ) == 1.0


def test_native_metasearch_returns_empty_list_when_all_engines_return_junk() -> None:
    seznam_junk = """<html><body>
      <div>
        <h3><a data-e-a="heading" href="https://www.novaconcursos.com.br/"><span>Nova Concursos</span></a></h3>
        <a data-e-a="reference" href="https://www.novaconcursos.com.br/">novaconcursos.com.br</a>
        <div><span>Cursos para concursos públicos.</span></div>
        <div><span>Neobsahuje <span>edição</span> <span>vídeo</span> <span>YouTube</span> <span>2027</span></span></div>
      </div>
    </body></html>"""

    gnews_junk = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>CBF oficializa mudanças para o Brasileirão de 2027</title>
        <link>https://news.google.com/rss/articles/CBMiSport</link>
        <description>Futebol brasileiro em 2027.</description>
      </item>
    </channel></rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host or ""
        if "seznam.cz" in host:
            return httpx.Response(200, text=seznam_junk)
        if "news.google.com" in host:
            return httpx.Response(200, text=gnews_junk)
        if "wikipedia.org" in host:
            return httpx.Response(200, json={"query": {"search": []}})
        if "api.github.com" in host or "api.stackexchange.com" in host:
            return httpx.Response(200, json={"items": []})
        if "hn.algolia.com" in host:
            return httpx.Response(200, json={"hits": []})
        return httpx.Response(200, text="")

    client = NativeMetasearchClient(httpx.Client(transport=httpx.MockTransport(handler)))
    results = client.search("Novas técnicas e tendências de edição de vídeo para YouTube 2027", limit=5)

    assert results == []


def test_native_metasearch_survives_broken_engines_and_returns_healthy_ones() -> None:
    so_payload = {
        "items": [
            {
                "title": "Python SQLite WAL checkpoint best practices",
                "link": "https://stackoverflow.com/questions/999999/python-sqlite-wal-checkpoint",
                "tags": ["python", "sqlite"],
                "score": 42,
                "is_answered": True,
            }
        ]
    }
    rightdao_html = """<html><body><div class="results">
      <div class="item">
        <div class="title"><a href="https://www.sqlite.org/c3ref/wal_checkpoint_v2.html"><div>Checkpoint a database</div></a></div>
        <div class="description">SQLite WAL checkpoint documentation for Python and C apps.</div>
      </div>
    </div></body></html>"""

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host or ""
        if "seznam.cz" in host:
            raise httpx.ConnectError("Seznam offline", request=request)
        if "news.google.com" in host:
            raise httpx.ReadTimeout("Google News timed out", request=request)
        if "bing.com" in host:
            return httpx.Response(503, text="Service unavailable")
        if "youtube.com" in host:
            return httpx.Response(429, text="Rate limited")
        if "rightdao.com" in host:
            return httpx.Response(200, text=rightdao_html)
        if "api.stackexchange.com" in host:
            return httpx.Response(200, json=so_payload)
        return httpx.Response(500, text="error")

    client = NativeMetasearchClient(httpx.Client(transport=httpx.MockTransport(handler)))
    results = client.search("python sqlite WAL checkpoint", limit=5)

    assert len(results) == 2
    assert all(isinstance(r, SearchResult) for r in results)
    urls = {r.url for r in results}
    assert "https://www.sqlite.org/c3ref/wal_checkpoint_v2.html" in urls
    assert "https://stackoverflow.com/questions/999999/python-sqlite-wal-checkpoint" in urls


def test_native_metasearch_raises_when_every_engine_fails_with_network_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Network unreachable", request=request)

    client = NativeMetasearchClient(httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(httpx.ConnectError):
        client.search("python sqlite WAL checkpoint", limit=5)
