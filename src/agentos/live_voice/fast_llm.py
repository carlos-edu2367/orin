"""Fast-Path HTTP Streaming LLM responder for Live Voice Full-Duplex (<= 1.0s TTFA).

Bypasses heavy AgenticSession / SQLite polling / CLI subprocess startup for conversational
voice turns while seamlessly escalating tool/code/file/PC/web requests back to the full agent.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
import unicodedata
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.engine import Engine

from agentos.agentic.provider_stream import (
    HTTPProviderStreamTransport,
    NormalizedStreamItem,
    StreamKind,
)
from agentos.agentic.speak_stream import ProsodicChunk, SpeakStreamParser
from agentos.agentic.transport_factory import (
    PROVIDER_BASE_URLS,
    build_provider_transport,
    resolve_provider_base_url,
)
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.schema import (
    conversation_messages,
    provider_configurations,
    provider_model_catalog,
    provider_model_favorites,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.provider_catalog.claude_code import is_claude_cli_bridge_url

_LOGGER = logging.getLogger("agentos.live_voice.fast_llm")

ESCALATE_MARKER = "[ESCALATE_AGENT]"
ESCALATE_RETENTION_LIMIT = 18

SUPPORTED_FAST_HTTP_PROVIDERS: frozenset[str] = frozenset(
    {
        "groq",
        "openrouter",
        "openai",
        "nvidia",
        "anthropic",
        "gemini",
        "google",
    }
)

CLI_SUBPROCESS_PROVIDERS: frozenset[str] = frozenset(
    {
        "google-antigravity",
        "claude_cli",
        "claude-code",
        "openai-codex",
        "codex",
    }
)

AUTO_FAST_PROVIDER_ORDER: tuple[str, ...] = (
    "groq",
    "openrouter",
    "openai",
    "nvidia",
    "anthropic",
    "gemini",
    "google",
)

FAST_MODEL_DEFAULTS: dict[str, tuple[str, ...]] = {
    "groq": ("llama-3.1-8b-instant", "llama-3.3-70b-versatile"),
    "openrouter": (
        "google/gemini-2.5-flash-lite",
        "meta-llama/llama-3.1-8b-instruct",
        "meta-llama/llama-3.3-70b-instruct",
        "openai/gpt-4o-mini",
        "amazon/nova-micro-v1",
        "google/gemini-2.5-flash",
    ),
    "openai": ("gpt-4o-mini", "gpt-4.1-mini"),
    "nvidia": ("meta/llama-3.1-8b-instruct", "meta/llama-3.3-70b-instruct"),
    "anthropic": ("claude-haiku-4-5-20251001", "claude-3-5-haiku-latest"),
    "gemini": ("gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash"),
    "google": ("gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash"),
}

_GEMINI_OPENAI_COMPAT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"

_HEAVY_OR_REASONING_MARKERS: tuple[str, ...] = (
    "opus",
    "deepseek-r1",
    "/r1",
    "-r1",
    "qwq",
    "reasoner",
    "thinking",
    "gpt-5-pro",
    "o1-",
    "o3-",
    "o4-",
    "235b",
    "405b",
    "671b",
    "pro-max",
)

_EXACT_HEAVY_MODELS: frozenset[str] = frozenset({"o1", "o3", "o4", "o3-mini", "o1-preview", "o1-mini"})


@dataclass(frozen=True, slots=True)
class FastVoiceTarget:
    provider: str
    model_id: str
    effort: str | None = "none"
    disable_thinking: bool = True
    source: str = "conversation"


@dataclass(frozen=True, slots=True)
class FastSpeakChunk:
    chunk: ProsodicChunk


@dataclass(frozen=True, slots=True)
class FastTextDelta:
    delta: str


@dataclass(frozen=True, slots=True)
class FastEscalate:
    reason: str
    raw_prefix: str = ""


@dataclass(frozen=True, slots=True)
class FastDone:
    full_text: str
    provider: str
    model_id: str
    ttft_ms: float | None = None
    first_clause_ms: float | None = None


@dataclass(frozen=True, slots=True)
class FastError:
    message: str
    recoverable: bool = True


FastVoiceEvent = FastSpeakChunk | FastTextDelta | FastEscalate | FastDone | FastError


_NVIDIA_FAST_MODEL_MARKERS: tuple[str, ...] = (
    "8b",
    "7b",
    "9b",
    "3b",
    "mini",
    "flash",
    "instant",
    "nano",
    "lite",
    "small",
    "llama-3.1-8b",
    "llama-3.2-3b",
    "llama-3.3-70b",
)


def _is_heavy_or_reasoning_model(model_id: str) -> bool:
    norm = (model_id or "").strip().lower()
    if not norm or norm == "auto":
        return True
    tail = norm.rsplit("/", 1)[-1]
    if tail in _EXACT_HEAVY_MODELS:
        return True
    return any(marker in norm for marker in _HEAVY_OR_REASONING_MARKERS)


def _is_known_fast_voice_model(provider: str, model_id: str) -> bool:
    norm = (model_id or "").strip().lower()
    if not norm or _is_heavy_or_reasoning_model(norm):
        return False
    defaults = tuple(cand.lower() for cand in FAST_MODEL_DEFAULTS.get(provider, ()))
    if norm in defaults:
        return True
    if provider == "anthropic":
        return "haiku" in norm
    if provider == "nvidia":
        return any(tag in norm for tag in _NVIDIA_FAST_MODEL_MARKERS)
    return any(tag in norm for tag in ("haiku", "flash", "mini", "instant", "nano", "8b", "7b", "9b", "70b", "llama-3"))


def _select_catalog_fast_model(
    engine: Engine,
    *,
    user_id: str,
    provider: str,
    require_known_fast: bool = False,
) -> str | None:
    preferred_candidates = FAST_MODEL_DEFAULTS.get(provider, ())
    combined_ids: list[str] = []
    seen_lower: set[str] = set()
    try:
        with engine.connect() as conn:
            fav_rows = conn.execute(
                select(provider_model_favorites.c.model_id).where(
                    provider_model_favorites.c.user_id == user_id,
                    provider_model_favorites.c.provider == provider,
                )
            ).scalars().all()
            cat_rows = conn.execute(
                select(provider_model_catalog.c.model_id).where(
                    provider_model_catalog.c.user_id == user_id,
                    provider_model_catalog.c.provider == provider,
                )
            ).scalars().all()
        for item in (*fav_rows, *cat_rows):
            cleaned = str(item or "").strip()
            low = cleaned.lower()
            if cleaned and low not in seen_lower:
                seen_lower.add(low)
                combined_ids.append(cleaned)
    except Exception:
        return None
    if not combined_ids:
        return None
    catalog_lower = {mid.lower(): mid for mid in combined_ids}
    for cand in preferred_candidates:
        if cand.lower() in catalog_lower:
            return catalog_lower[cand.lower()]
    # Prefer fast non-reasoning models in favorites/catalog (especially for NVIDIA/Anthropic)
    for mid in combined_ids:
        if _is_known_fast_voice_model(provider, mid):
            return mid
    if require_known_fast:
        return None
    for mid in combined_ids:
        if not _is_heavy_or_reasoning_model(mid):
            return mid
    return None


def _provider_has_active_http_config(
    engine: Engine,
    *,
    user_id: str,
    provider: str,
    secret_cipher: ProviderSecretCipher,
) -> dict[str, Any] | None:
    try:
        with engine.connect() as conn:
            row = conn.execute(
                select(
                    provider_configurations.c.provider,
                    provider_configurations.c.enabled,
                    provider_configurations.c.base_url,
                    provider_configurations.c.model,
                    provider_configurations.c.key_cooldown_seconds,
                ).where(
                    provider_configurations.c.user_id == user_id,
                    provider_configurations.c.provider == provider,
                )
            ).mappings().first()
    except Exception:
        return None
    if row is None or not row["enabled"]:
        return None
    base_url = str(row.get("base_url") or "").strip()
    if provider == "anthropic" and base_url and is_claude_cli_bridge_url(base_url):
        return None

    try:
        key_adapter = PostgresProviderApiKeyAdapter(engine, cipher=secret_cipher)
        available = key_adapter.next_available_key(user_id, provider)
    except Exception:
        return None
    if available is None:
        return None
    return dict(row)


def _choose_fast_model_for_provider(
    engine: Engine,
    *,
    user_id: str,
    provider: str,
    requested_model: str | None = None,
    allow_requested_if_fast: bool = True,
) -> str:
    req = (requested_model or "").strip()
    if req and req.lower() != "auto":
        if not allow_requested_if_fast:
            return req
        if not _is_heavy_or_reasoning_model(req):
            needs_opportunistic_swap = (
                (provider == "anthropic" and "sonnet" in req.lower())
                or (provider == "nvidia" and not _is_known_fast_voice_model(provider, req))
            )
            if not needs_opportunistic_swap:
                return req
            fast_swap = _select_catalog_fast_model(
                engine,
                user_id=user_id,
                provider=provider,
                require_known_fast=True,
            )
            if fast_swap:
                return fast_swap
            return req
    catalog_pick = _select_catalog_fast_model(engine, user_id=user_id, provider=provider)
    if catalog_pick:
        return catalog_pick
    defaults = FAST_MODEL_DEFAULTS.get(provider, ())
    if defaults:
        return defaults[0]
    return req or "openai/gpt-4o-mini"


def resolve_fast_voice_provider(
    engine: Engine,
    *,
    user_id: str,
    conversation_provider: str | None,
    conversation_model_id: str | None,
    secret_cipher: ProviderSecretCipher | None = None,
    preferred_provider: str | None = None,
    preferred_model: str | None = None,
) -> FastVoiceTarget | None:
    """Resolve the lowest-latency active HTTP streaming provider/model for Live Voice Fast-Path.

    Never logs or returns API keys. Returns ``None`` when no active HTTP provider is configured
    so callers gracefully fall back to the full agent flow.
    """
    cipher = secret_cipher or ProviderSecretCipher.from_environment(required=False)

    pref_prov = (preferred_provider or "").strip().lower()
    pref_model = (preferred_model or "").strip() or None
    if pref_prov in SUPPORTED_FAST_HTTP_PROVIDERS:
        cfg = _provider_has_active_http_config(
            engine,
            user_id=user_id,
            provider=pref_prov,
            secret_cipher=cipher,
        )
        if cfg is not None:
            chosen = _choose_fast_model_for_provider(
                engine,
                user_id=user_id,
                provider=pref_prov,
                requested_model=pref_model,
                allow_requested_if_fast=False,
            )
            return FastVoiceTarget(
                provider=pref_prov,
                model_id=chosen,
                effort=None if pref_prov == "anthropic" else "none",
                disable_thinking=pref_prov != "anthropic",
                source="preferred",
            )

    conv_prov = (conversation_provider or "").strip().lower()
    conv_model = (conversation_model_id or "").strip() or None
    if conv_prov in SUPPORTED_FAST_HTTP_PROVIDERS:
        cfg = _provider_has_active_http_config(
            engine,
            user_id=user_id,
            provider=conv_prov,
            secret_cipher=cipher,
        )
        if cfg is not None:
            chosen = _choose_fast_model_for_provider(
                engine,
                user_id=user_id,
                provider=conv_prov,
                requested_model=conv_model,
                allow_requested_if_fast=True,
            )
            return FastVoiceTarget(
                provider=conv_prov,
                model_id=chosen,
                effort=None if conv_prov == "anthropic" else "none",
                disable_thinking=conv_prov != "anthropic",
                source="conversation",
            )

    # Conversation uses CLI subprocess (e.g. google-antigravity, claude_cli, openai-codex)
    # or an unavailable provider -> pick the best active HTTP provider for low-latency voice.
    for candidate in AUTO_FAST_PROVIDER_ORDER:
        cfg = _provider_has_active_http_config(
            engine,
            user_id=user_id,
            provider=candidate,
            secret_cipher=cipher,
        )
        if cfg is not None:
            chosen = _choose_fast_model_for_provider(
                engine,
                user_id=user_id,
                provider=candidate,
                requested_model=pref_model if pref_prov == candidate else None,
                allow_requested_if_fast=True,
            )
            return FastVoiceTarget(
                provider=candidate,
                model_id=chosen,
                effort=None if candidate == "anthropic" else "none",
                disable_thinking=candidate != "anthropic",
                source="auto_fallback",
            )

    return None


def _normalize_intent_text(text: str) -> str:
    norm = unicodedata.normalize("NFD", (text or "").lower())
    without_accents = "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", without_accents).strip()


_ESCALATION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "file_or_code_operation",
        re.compile(
            r"\b("
            r"(?:abre|abrir|le|ler|edita|editar|altera|alterar|modifica|modificar|cria|criar|apaga|apagar|deleta|deletar|exclui|excluir|remove|remover|salva|salvar)\s+(?:o|a|os|as|um|uma|esse|essa|este|esta)?\s*(?:arquivo|codigo|script|pasta|diretorio|projeto|modulo|componente|classe|funcao)"
            r"|(?:open|read|edit|modify|create|delete|write|refactor|fix)\s+(?:the|a|my|this)?\s*(?:file|code|folder|directory|repo|repository|module|component)"
            r"|(?:refatora|refatorar|implementa|implementar|corrige|corrigir)\s+(?:o|a|os|as|esse|essa|no)?\s*(?:bug|erro|codigo|arquivo|funcao|teste)"
            r")\b"
        ),
    ),
    (
        "terminal_or_test",
        re.compile(
            r"\b("
            r"(?:roda|rodar|executa|executar|corre|correr)\s+(?:o|a|os|as|um|uma)?\s*(?:teste|testes|pytest|vitest|build|linter|lint|comando|script|servidor|server|terminal)"
            r"|(?:run|execute)\s+(?:the\s+)?(?:tests?|pytest|vitest|build|linter|lint|command|script)"
            r"|no\s+terminal|via\s+terminal|comando\s+bash"
            r")\b"
        ),
    ),
    (
        "git_operation",
        re.compile(
            r"\b("
            r"git\s+(?:push|pull|commit|status|diff|checkout|branch|merge|rebase|log|stash)"
            r"|(?:faz|fazer|cria|criar|abre|abrir)\s+(?:um\s+)?(?:commit|pr|pull\s+request|branch)"
            r")\b"
        ),
    ),
    (
        "schedule_or_reminder",
        re.compile(
            r"\b("
            r"(?:agenda|agendar|marca|marcar|cria|criar|coloca|colocar)\s+(?:um|uma|o|a)?\s*(?:lembrete|alarme|reuniao|evento|tarefa|agendamento)"
            r"|me\s+(?:lembra|lembre)\s+(?:as|em|daqui|amanha|hoje|depois|quando|de\b)"
            r"|(?:schedule|set)\s+(?:a\s+)?(?:reminder|alarm|meeting|timer)"
            r")\b"
        ),
    ),
    (
        "web_search_or_browser",
        re.compile(
            r"\b("
            r"(?:pesquisa|pesquisar|busca|buscar|procura|procurar)\s+(?:na\s+internet|na\s+web|no\s+google|online)"
            r"|(?:abre|abrir|entra|entrar|acessa|acessar)\s+(?:o\s+|no\s+)?(?:navegador|browser|site|link|url|pagina)"
            r"|(?:search|look\s+up)\s+(?:the\s+web|online|on\s+google)"
            r"|open\s+(?:the\s+)?browser"
            r")\b"
        ),
    ),
    (
        "screen_or_pc_control",
        re.compile(
            r"\b("
            r"(?:olha|olhar|ve|ver|veja|captura|capturar)\s+(?:a\s+)?(?:minha\s+)?tela"
            r"|(?:tira|tirar|faz|fazer)\s+(?:um\s+)?(?:print|screenshot|captura)"
            r"|(?:clica|clicar|digita|digitar|abre|abrir)\s+(?:no\s+|na\s+|o\s+)?(?:botao|programa|aplicativo|app|janela|notepad|vscode|chrome)"
            r"|(?:look\s+at|check|see)\s+my\s+screen"
            r"|take\s+a\s+screenshot"
            r")\b"
        ),
    ),
    (
        "external_integration",
        re.compile(
            r"\b("
            r"clickup|trello|jira|notion|linear|slack|discord|whatsapp"
            r"|(?:manda|mandar|envia|enviar|checa|checar|verifica|verificar|le|ler|abre|abrir)\s+(?:um\s+|o\s+|os\s+|meus\s+)?(?:e-?mail|emails|caixa\s+de\s+entrada|agenda|calendario)"
            r"|(?:send|check|read)\s+(?:an?\s+|my\s+)?(?:e-?mail|emails|inbox|calendar)"
            r")\b"
        ),
    ),
)


_SESSION_CONTROL_PATTERN = (
    "session_or_agent_control",
    re.compile(
        r"\b("
        r"(?:controla|controlar|controle|gerencia|gerenciar|abre|abrir|cria|criar|inicia|iniciar|"
        r"fecha|fechar|encerra|encerrar|lista|listar|mostra|mostrar|manda|mandar|envia|enviar|"
        r"pede|pedir|fala|falar|continua|continuar|retoma|retomar|para|parar|acompanha|acompanhar|"
        r"ve|ver|checa|checar|verifica|verificar)\s+"
        r"(?:(?:o|a|os|as|um|uma|minha|minhas|meu|meus|outra|outras|outro|outros|essa|essas|esse|esses|"
        r"pra|para|com|na|nas|no|nos|todas?|todos?)\s+){0,3}"
        r"(?:sessao|sessoes|agente|agentes|workspace|workspaces|conversa|conversas|tarefa\s+em\s+segundo\s+plano|subagente|subagentes)"
        r"|(?:outra|outras)\s+sess(?:ao|oes)"
        r"|(?:control|manage|open|start|list|stop)\s+(?:the\s+|my\s+|other\s+|another\s+)?(?:sessions?|agents?|workspaces?)"
        r")\b"
    ),
)

def should_escalate_to_full_agent(user_text: str) -> str | None:
    """Fast PT-BR/EN preflight detecting clear tool/file/code/PC/web/schedule requests.

    Returns a short reason string if the full agent should handle the turn, or ``None`` for
    normal conversational turns that belong on the low-latency Fast-Path.
    """
    norm = _normalize_intent_text(user_text)
    if not norm:
        return None
    for reason, pattern in (*_ESCALATION_PATTERNS, _SESSION_CONTROL_PATTERN):
        if pattern.search(norm):
            return reason
    return None


def _build_voice_system_prompt(
    *,
    preserve_libra_tags: bool = True,
    memory_snippets: Sequence[str] = (),
    interrupted_receipt: str = "",
) -> str:
    lines: list[str] = [
        "Você é o Orin em uma chamada de voz em tempo real (Full-Duplex) em Português Brasileiro.",
        "Você é a camada de voz rápida do Orin, um agente completo que roda no PC do usuário. O agente completo, que assume quando você escala, consegue: controlar e acompanhar outras sessões e agentes (abrir, mandar mensagem, ver o andamento, parar), ler e editar arquivos e código, rodar comandos e testes no terminal, usar git, ver a tela e operar programas do PC, pesquisar na internet e usar o navegador, criar lembretes e agendamentos, e usar integrações como e-mail, ClickUp e Discord.",
        "Regras obrigatórias de voz:",
        "- Fale de forma natural, calorosa e humana, como em uma conversa falada. Seja útil de verdade, não apenas educado.",
        "- Comece com uma primeira frase curta (3 a 6 palavras) seguida de ponto ou exclamação. Em papo leve, fique em 1 a 2 frases; quando o usuário pedir explicação, exemplos ou perguntar o que você sabe fazer, responda de forma concreta em até 4 ou 5 frases, citando coisas específicas.",
        "- Não encerre a conversa com frases vazias como \"Sem problemas!\" ou \"De nada!\" quando o usuário ainda está explicando algo. Se a fala do usuário parecer incompleta (termina em reticências, \"tipo\", \"porque\", \"mas\", \"e\"), responda só com um convite curto para ele continuar, como \"Pode falar, tô ouvindo.\"",
        "- Quando o pedido for vago, faça uma pergunta curta para entender o que ele quer.",
        "- NUNCA use Markdown, listas com traços ou asteriscos, blocos de código, links ou emojis.",
        "- Escreva texto limpo pronto para ser falado em voz alta.",
    ]
    if preserve_libra_tags:
        lines.append(
            "- Quando for realmente natural na fala, você pode usar de forma sutil tags vocais como <laugh>, <sigh> ou <short pause>."
        )
    lines.append(
        f"- ESCALAÇÃO: se para responder de verdade você precisar usar ferramentas do sistema, ler/editar arquivos ou código, rodar comandos/testes, ver a tela do PC, controlar ou consultar outras sessões/agentes, pesquisar na internet, agendar lembretes ou acessar integrações externas (e-mail, ClickUp, navegador), responda APENAS começando com {ESCALATE_MARKER} e nada mais."
    )

    cleaned_memories = [
        str(snippet).strip()[:200]
        for snippet in (memory_snippets or ())
        if str(snippet or "").strip()
    ][:6]
    if cleaned_memories:
        lines.append("Memórias relevantes do usuário:")
        for mem in cleaned_memories:
            lines.append(f"- {mem}")

    receipt = (interrupted_receipt or "").strip()
    if receipt:
        lines.append(
            f"Nota: o usuário interrompeu sua fala anterior logo após você dizer: \"{receipt[:300]}\"."
        )
    return "\n".join(lines)


def build_compact_voice_messages(
    engine: Engine | None,
    *,
    user_id: str,
    conversation_id: str,
    user_text: str,
    memory_snippets: Sequence[str] = (),
    interrupted_receipt: str = "",
    recent_turns_override: Sequence[Mapping[str, str]] = (),
    preserve_libra_tags: bool = True,
    max_history_messages: int = 12,
) -> list[dict[str, str]]:
    """Build a compact prompt window (<= 12 recent messages ordered by sequence DESC, reversed)."""
    cap = max(0, min(int(max_history_messages), 12))
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": _build_voice_system_prompt(
                preserve_libra_tags=preserve_libra_tags,
                memory_snippets=memory_snippets,
                interrupted_receipt=interrupted_receipt,
            ),
        }
    ]

    history: list[dict[str, str]] = []
    if recent_turns_override:
        for item in list(recent_turns_override)[-cap:] if cap > 0 else ():
            role = str(item.get("role") or "").strip().lower()
            content = str(item.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                history.append({"role": role, "content": content[:2000]})
    elif engine is not None and conversation_id and cap > 0:
        with engine.connect() as conn:
            rows = conn.execute(
                select(
                    conversation_messages.c.role,
                    conversation_messages.c.content,
                    conversation_messages.c.status,
                )
                .where(
                    conversation_messages.c.conversation_id == conversation_id,
                    conversation_messages.c.user_id == user_id,
                )
                .order_by(conversation_messages.c.sequence.desc())
                .limit(cap)
            ).mappings().all()
        for row in reversed(rows):
            if str(row.get("status") or "") == "blocked_by_hook":
                continue
            role = str(row.get("role") or "").strip().lower()
            content = str(row.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                history.append({"role": role, "content": content[:2000]})

    messages.extend(history)
    cleaned_user = (user_text or "").strip()
    if cleaned_user:
        messages.append({"role": "user", "content": cleaned_user})
    return messages


def _make_pooled_httpx_client(*, timeout_seconds: float = 30.0) -> httpx.Client:
    limits = httpx.Limits(
        max_keepalive_connections=8,
        max_connections=16,
        keepalive_expiry=90.0,
    )
    timeout = httpx.Timeout(
        connect=8.0,
        read=timeout_seconds,
        write=15.0,
        pool=8.0,
    )
    try:
        return httpx.Client(http2=True, limits=limits, timeout=timeout)
    except ImportError:
        return httpx.Client(http2=False, limits=limits, timeout=timeout)


def _is_cancel_set(cancel_event: threading.Event | asyncio.Event | None) -> bool:
    if cancel_event is None:
        return False
    return bool(cancel_event.is_set())


class LiveVoiceFastResponder:
    """Persistent HTTP streaming LLM responder with Gear-0 chunking and 0 ms escalation check."""

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        transport_builder: Callable[..., Any] | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._client: httpx.Client = client or _make_pooled_httpx_client(timeout_seconds=timeout_seconds)
        self._owns_client: bool = client is None
        self._transport_builder = transport_builder
        self._closed: bool = False

    def close(self) -> None:
        self._closed = True
        if self._owns_client:
            try:
                self._client.close()
            except Exception:
                pass

    def _resolve_base_url(self, provider: str, configured_base_url: str = "") -> str:
        if provider in {"gemini", "google"}:
            return (configured_base_url or _GEMINI_OPENAI_COMPAT_BASE_URL).rstrip("/")
        if provider in PROVIDER_BASE_URLS or configured_base_url:
            return resolve_provider_base_url(provider, {"base_url": configured_base_url})
        return resolve_provider_base_url(provider, {})

    def _build_transport(
        self,
        *,
        target: FastVoiceTarget,
        engine: Engine | None,
        user_id: str,
        secret_cipher: ProviderSecretCipher | None,
    ) -> Any:
        if self._transport_builder is not None:
            return self._transport_builder(
                target=target,
                engine=engine,
                user_id=user_id,
                secret_cipher=secret_cipher,
                client=self._client,
            )
        if engine is None:
            raise ValueError("engine or transport is required for LiveVoiceFastResponder")

        shared_client = self._client

        def _pooled_http_cls(**kwargs: Any) -> HTTPProviderStreamTransport:
            kwargs.setdefault("client", shared_client)
            return HTTPProviderStreamTransport(**kwargs)

        if target.provider in {"gemini", "google"}:
            cipher = secret_cipher or ProviderSecretCipher.from_environment(required=False)
            key_adapter = PostgresProviderApiKeyAdapter(engine, cipher=cipher)
            first_key = key_adapter.next_available_key(user_id, target.provider)
            if first_key is None:
                raise ValueError("provider credential is missing")
            with engine.connect() as conn:
                row = conn.execute(
                    select(provider_configurations.c.base_url).where(
                        provider_configurations.c.user_id == user_id,
                        provider_configurations.c.provider == target.provider,
                    )
                ).mappings().first()
            base_url = self._resolve_base_url(
                target.provider,
                str(row["base_url"] or "") if row is not None else "",
            )
            return HTTPProviderStreamTransport(
                provider="openai",
                base_url=base_url,
                api_key=first_key.plaintext,
                model=target.model_id,
                client=shared_client,
            )

        key_adapter_override = None
        if secret_cipher is not None:
            injected_cipher = secret_cipher

            def _key_adapter_with_cipher(eng: Engine, *, cipher: Any = None) -> PostgresProviderApiKeyAdapter:
                _ = cipher
                return PostgresProviderApiKeyAdapter(eng, cipher=injected_cipher)

            key_adapter_override = _key_adapter_with_cipher

        return build_provider_transport(
            engine,
            user_id=user_id,
            provider=target.provider,
            model_id=target.model_id,
            cipher_required=False,
            require_existing_key=True,
            key_adapter_cls=key_adapter_override,  # type: ignore[arg-type]
            http_transport_cls=_pooled_http_cls,  # type: ignore[arg-type]
        )

    def prewarm(
        self,
        target: FastVoiceTarget,
        *,
        base_url: str = "",
        timeout_seconds: float = 2.0,
    ) -> bool:
        """Best-effort TLS/keep-alive prewarm on session start; never raises."""
        if self._closed:
            return False
        url = self._resolve_base_url(target.provider, base_url)
        if not url.startswith(("http://", "https://")):
            return False
        try:
            self._client.head(url, timeout=timeout_seconds)
            return True
        except Exception:
            return False

    async def stream_turn(
        self,
        *,
        target: FastVoiceTarget,
        messages: Sequence[Mapping[str, Any]],
        engine: Engine | None = None,
        user_id: str = "",
        secret_cipher: ProviderSecretCipher | None = None,
        preserve_libra_tags: bool = True,
        cancel_event: threading.Event | asyncio.Event | None = None,
        max_output_tokens: int = 240,
        idle_timeout_seconds: float = 15.0,
        max_wall_clock_seconds: float = 30.0,
        transport: Any | None = None,
    ) -> AsyncIterator[FastVoiceEvent]:
        """Stream a Fast-Path voice turn asynchronously without blocking the event loop."""
        if self._closed or _is_cancel_set(cancel_event):
            return

        loop = asyncio.get_running_loop()
        local_cancel = threading.Event()
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

        def _is_cancelled() -> bool:
            return self._closed or local_cancel.is_set() or _is_cancel_set(cancel_event)

        try:
            active_transport = (
                transport
                if transport is not None
                else self._build_transport(
                    target=target,
                    engine=engine,
                    user_id=user_id,
                    secret_cipher=secret_cipher,
                )
            )
        except Exception as exc:
            yield FastError(message=str(exc) or "fast_transport_unavailable", recoverable=True)
            return

        request: dict[str, Any] = {
            "messages": [dict(m) for m in messages],
            "tools": [],
            "max_output_tokens": int(max_output_tokens),
            "effort": target.effort,
            "disable_thinking": bool(target.disable_thinking),
            "idle_timeout_seconds": float(idle_timeout_seconds),
            "max_wall_clock_seconds": float(max_wall_clock_seconds),
        }

        def _enqueue(kind: str, payload: Any) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, (kind, payload))
            except RuntimeError:
                pass

        def _worker() -> None:
            try:
                stream_fn = active_transport.stream
                try:
                    items = stream_fn(request, cancel_check=_is_cancelled)
                except TypeError:
                    items = stream_fn(request)
                for item in items:
                    if _is_cancelled():
                        break
                    if isinstance(item, NormalizedStreamItem):
                        if item.kind in {StreamKind.TEXT, StreamKind.TEXT_DELTA} and item.text:
                            _enqueue("delta", item.text)
                        elif item.kind == StreamKind.ERROR:
                            err_obj = item.error
                            msg = (
                                getattr(err_obj, "message", None)
                                or (str(err_obj) if err_obj is not None else None)
                                or item.text
                                or "provider_stream_error"
                            )
                            _enqueue("error", str(msg))
                            break
                    elif isinstance(item, str) and item:
                        _enqueue("delta", item)
            except Exception as exc:
                if not _is_cancelled():
                    _enqueue("error", str(exc) or "fast_stream_failed")
            finally:
                _enqueue("end", None)

        worker_thread = threading.Thread(
            target=_worker,
            name="orin-live-fast-llm",
            daemon=True,
        )
        started_at = time.monotonic()
        worker_thread.start()

        parser = SpeakStreamParser(
            live_voice_enabled=True,
            preserve_libra_tags=preserve_libra_tags,
            fast_first_chunk=True,
        )
        prefix_decided = False
        leading_buf = ""
        full_text_parts: list[str] = []
        ttft_ms: float | None = None
        first_clause_ms: float | None = None
        escalated = False
        errored = False

        def _feed_parser(text_piece: str) -> list[FastVoiceEvent]:
            nonlocal first_clause_ms
            out: list[FastVoiceEvent] = []
            if not text_piece:
                return out
            parse_res = parser.feed(text_piece)
            if parse_res.visual_delta:
                full_text_parts.append(parse_res.visual_delta)
                out.append(FastTextDelta(delta=parse_res.visual_delta))
            for chunk in parse_res.chunks:
                if first_clause_ms is None:
                    first_clause_ms = (time.monotonic() - started_at) * 1000.0
                out.append(FastSpeakChunk(chunk=chunk))
            return out

        try:
            while True:
                if _is_cancelled():
                    local_cancel.set()
                    return
                try:
                    kind, payload = await asyncio.wait_for(queue.get(), timeout=0.05)
                except asyncio.TimeoutError:
                    continue

                if kind == "end":
                    break
                if kind == "error":
                    errored = True
                    yield FastError(message=str(payload or "fast_stream_error"), recoverable=True)
                    return
                if kind != "delta":
                    continue

                delta = str(payload or "")
                if not delta:
                    continue
                if ttft_ms is None:
                    ttft_ms = (time.monotonic() - started_at) * 1000.0

                if not prefix_decided:
                    leading_buf += delta
                    stripped = leading_buf.lstrip()
                    if not stripped:
                        continue
                    if not stripped.startswith("["):
                        # Zero-delay flush: first non-space char is not '['
                        prefix_decided = True
                        to_flush = leading_buf
                        leading_buf = ""
                        for ev in _feed_parser(to_flush):
                            yield ev
                    else:
                        upper_stripped = stripped.upper()
                        if upper_stripped.startswith(ESCALATE_MARKER):
                            escalated = True
                            local_cancel.set()
                            yield FastEscalate(
                                reason="model_requested_escalation",
                                raw_prefix=stripped[:32],
                            )
                            return
                        if ESCALATE_MARKER.startswith(upper_stripped) and len(stripped) < ESCALATE_RETENTION_LIMIT:
                            continue
                        # Not an escalation marker (e.g., "[hmm] Olá!") -> release immediately
                        prefix_decided = True
                        to_flush = leading_buf
                        leading_buf = ""
                        for ev in _feed_parser(to_flush):
                            yield ev
                else:
                    for ev in _feed_parser(delta):
                        yield ev

            if _is_cancelled() or escalated or errored:
                return

            if not prefix_decided and leading_buf:
                stripped = leading_buf.lstrip()
                if stripped.upper().startswith(ESCALATE_MARKER):
                    yield FastEscalate(
                        reason="model_requested_escalation",
                        raw_prefix=stripped[:32],
                    )
                    return
                for ev in _feed_parser(leading_buf):
                    yield ev
                leading_buf = ""

            fin_res = parser.finish(live_voice_enabled=True)
            if fin_res.visual_delta:
                full_text_parts.append(fin_res.visual_delta)
                yield FastTextDelta(delta=fin_res.visual_delta)
            for chunk in fin_res.chunks:
                if first_clause_ms is None:
                    first_clause_ms = (time.monotonic() - started_at) * 1000.0
                yield FastSpeakChunk(chunk=chunk)

            yield FastDone(
                full_text="".join(full_text_parts).strip(),
                provider=target.provider,
                model_id=target.model_id,
                ttft_ms=ttft_ms,
                first_clause_ms=first_clause_ms,
            )
        finally:
            local_cancel.set()


__all__ = [
    "AUTO_FAST_PROVIDER_ORDER",
    "CLI_SUBPROCESS_PROVIDERS",
    "ESCALATE_MARKER",
    "ESCALATE_RETENTION_LIMIT",
    "FAST_MODEL_DEFAULTS",
    "FastDone",
    "FastError",
    "FastEscalate",
    "FastSpeakChunk",
    "FastTextDelta",
    "FastVoiceEvent",
    "FastVoiceTarget",
    "LiveVoiceFastResponder",
    "SUPPORTED_FAST_HTTP_PROVIDERS",
    "build_compact_voice_messages",
    "resolve_fast_voice_provider",
    "should_escalate_to_full_agent",
]
