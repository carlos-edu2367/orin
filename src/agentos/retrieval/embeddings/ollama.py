"""Embeddings from a local Ollama instance.

This is the default: it keeps the promise that nothing leaves the machine, and
it adds nothing to the release. Every failure — no daemon, no model, a malformed
answer — is translated into ``EmbeddingUnavailable`` so the caller has exactly
one thing to handle.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..models import EmbedderIdentity
from ..ports import EmbeddingUnavailable


DEFAULT_MODEL = "nomic-embed-text"
EMBED_TIMEOUT_SECONDS = 30.0
EMBED_CONNECT_TIMEOUT_SECONDS = 3.0
EMBED_LOOPBACK_CONNECT_TIMEOUT_SECONDS = 0.35
EMBED_TIMEOUT = httpx.Timeout(EMBED_TIMEOUT_SECONDS, connect=EMBED_CONNECT_TIMEOUT_SECONDS)
EMBED_LOOPBACK_TIMEOUT = httpx.Timeout(EMBED_TIMEOUT_SECONDS, connect=EMBED_LOOPBACK_CONNECT_TIMEOUT_SECONDS)
MODEL_NOT_FOUND_COOLDOWN_SECONDS = 300.0
TRANSIENT_FAILURE_COOLDOWN_SECONDS = 60.0
MAX_TRANSIENT_FAILURE_COOLDOWN_SECONDS = 300.0
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _is_loopback_url(base_url: str) -> bool:
    try:
        host = (urlsplit(base_url).hostname or "").strip().lower()
    except ValueError:
        return False
    return host in _LOOPBACK_HOSTS


def _prefer_ipv4_loopback_url(base_url: str) -> str:
    """Avoid Windows dual-stack ``localhost`` (``::1`` + ``127.0.0.1``) double TCP-refused delay."""
    try:
        parts = urlsplit(base_url)
    except ValueError:
        return base_url
    if (parts.hostname or "").strip().lower() != "localhost":
        return base_url
    port_suffix = f":{parts.port}" if parts.port is not None else ""
    auth_prefix = ""
    if parts.username is not None:
        auth_prefix = parts.username
        if parts.password is not None:
            auth_prefix = f"{auth_prefix}:{parts.password}"
        auth_prefix = f"{auth_prefix}@"
    return urlunsplit((parts.scheme, f"{auth_prefix}127.0.0.1{port_suffix}", parts.path, parts.query, parts.fragment))


class OllamaEmbedder:
    def __init__(
        self,
        *,
        base_url: str,
        model: str = DEFAULT_MODEL,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._request_base_url = (
            _prefer_ipv4_loopback_url(self._base_url) if self._owns_client else self._base_url
        )
        self._model = model
        default_timeout = EMBED_LOOPBACK_TIMEOUT if _is_loopback_url(self._base_url) else EMBED_TIMEOUT
        self._client = client or httpx.Client(timeout=default_timeout)
        self._clock = clock
        self._dim = 0
        self._unavailable_until = 0.0
        self._consecutive_failures = 0
        self._last_reason = ""

    def _next_transient_cooldown(self) -> float:
        self._consecutive_failures += 1
        backoff = TRANSIENT_FAILURE_COOLDOWN_SECONDS * (2 ** min(self._consecutive_failures - 1, 3))
        return min(MAX_TRANSIENT_FAILURE_COOLDOWN_SECONDS, backoff)

    @property
    def identity(self) -> EmbedderIdentity:
        return EmbedderIdentity(embedder_id="ollama", model=self._model, dim=self._dim)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        now = self._clock()
        if now < self._unavailable_until:
            raise EmbeddingUnavailable(
                self._last_reason or "ollama embeddings unavailable (cooldown active)"
            )
        payload = {"model": self._model, "input": list(texts)}
        try:
            response = self._client.post(f"{self._request_base_url}/api/embed", json=payload)
            if response.status_code == 404:
                reason = f"ollama model '{self._model}' not found (HTTP 404)"
                self._unavailable_until = self._clock() + MODEL_NOT_FOUND_COOLDOWN_SECONDS
                self._last_reason = reason
                raise EmbeddingUnavailable(reason)
            if response.status_code >= 500:
                reason = f"ollama embeddings server error (HTTP {response.status_code})"
                self._unavailable_until = self._clock() + self._next_transient_cooldown()
                self._last_reason = reason
                raise EmbeddingUnavailable(reason)
            response.raise_for_status()
            body = response.json()
        except EmbeddingUnavailable:
            raise
        except httpx.HTTPStatusError as error:
            raise EmbeddingUnavailable(f"ollama embeddings unavailable: {error}") from error
        except httpx.HTTPError as error:
            reason = f"ollama embeddings unavailable: {error}"
            self._unavailable_until = self._clock() + self._next_transient_cooldown()
            self._last_reason = reason
            raise EmbeddingUnavailable(reason) from error
        except ValueError as error:
            raise EmbeddingUnavailable(f"ollama embeddings unavailable: {error}") from error

        vectors = body.get("embeddings") if isinstance(body, dict) else None
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise EmbeddingUnavailable("ollama returned an unusable embeddings payload")
        result: list[list[float]] = []
        expected_dim: int | None = None
        for vector in vectors:
            if (
                not isinstance(vector, Sequence)
                or isinstance(vector, (str, bytes, bytearray))
                or len(vector) == 0
            ):
                raise EmbeddingUnavailable("ollama returned an unusable embeddings payload")
            row: list[float] = []
            for value in vector:
                if isinstance(value, bool):
                    raise EmbeddingUnavailable("ollama returned an unusable embeddings payload")
                try:
                    fval = float(value)
                except (TypeError, ValueError) as error:
                    raise EmbeddingUnavailable(
                        "ollama returned an unusable embeddings payload"
                    ) from error
                if not math.isfinite(fval):
                    raise EmbeddingUnavailable("ollama returned an unusable embeddings payload")
                row.append(fval)
            if expected_dim is None:
                expected_dim = len(row)
            elif len(row) != expected_dim:
                raise EmbeddingUnavailable("ollama returned an unusable embeddings payload")
            result.append(row)
        self._unavailable_until = 0.0
        self._consecutive_failures = 0
        self._last_reason = ""
        if expected_dim:
            self._dim = expected_dim
        return result


__all__ = ["DEFAULT_MODEL", "EMBED_TIMEOUT", "OllamaEmbedder"]
