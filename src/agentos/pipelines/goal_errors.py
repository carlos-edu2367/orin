"""What the /goal does when a turn fails: classify the error, pick the wait (D4: nothing dies in silence).

* ``transient``: the provider or the CLI hiccuped (idle, timeout, 5xx, overloaded, network, a per-turn limit). The goal
  retries on a backoff of 1, 5, 15, 30 and 60 minutes and then every 60 minutes; after ``MAX_CONSECUTIVE_FAILURES``
  failed turns in a row (no turn finished between them) it stops with a notice, because something is really wrong.
* ``quota``: a subscription or usage limit. The goal waits until the reset (read from the error or from the quota
  module, 30 minutes when nobody knows) and never gives up: limits come back.
* ``fatal``: retrying cannot help (credentials, an unknown model, a closed account). The goal stops with a notice.

A code nobody listed is transient: the cost of one wrong retry is a minute, the cost of a wrong stop is a dead goal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal

BACKOFF_MINUTES: Final = (1, 5, 15, 30, 60)  # the last value repeats
MAX_CONSECUTIVE_FAILURES: Final = 8
DEFAULT_QUOTA_WAIT: Final = timedelta(minutes=30)
QUOTA_RESET_MARGIN: Final = timedelta(seconds=45)
_MAX_QUOTA_WAIT: Final = timedelta(days=8)
_MIN_WAIT: Final = timedelta(seconds=30)

Kind = Literal["transient", "quota", "fatal"]

# Codes the runtime and the workers use for "this turn ended badly, a new one may not" (listed so the intent is on record).
TRANSIENT_CODES: Final = frozenset({
    "PROVIDER_RETRY_EXHAUSTED", "PROVIDER_STREAM_FAILED", "PROVIDER_STREAM_INTERRUPTED", "PROVIDER_STREAM_NOT_STARTED",
    "PROVIDER_FAILED", "TURN_DEADLINE_EXCEEDED", "REPEATED_TOOL_FAILURE", "ITERATION_LIMIT", "ACTION_LIMIT", "MAX_TURNS",
    "provider_unavailable", "worker_unavailable", "ABANDONED_PAUSED_TURN_EXPIRED", "EMPTY_MODEL_RESPONSE",
    "MALFORMED_OR_DUPLICATE_TOOL_CALL", "CONTEXT_LENGTH_EXCEEDED", "PROVIDER_TOKEN_LIMIT", "PROVIDER_COST_LIMIT", "MAX_BUDGET_USD",
    "PROVIDER_BUILTIN_TOOL_REFUSED", "HOOK_STOPPED", "SAFETY_TOOL_ROUNDS",
})
FATAL_CODES: Final = frozenset({
    "owner_inactive", "workspace_unavailable", "NATIVE_LOOP_UNAVAILABLE", "LONG_CONTEXT_CREDITS_REQUIRED",
    "execution_lifecycle_unavailable",
})
_GENERIC_CODES: Final = frozenset({
    "", "PROVIDER_FAILED", "PROVIDER_STREAM_FAILED", "PROVIDER_RETRY_EXHAUSTED", "provider_unavailable", "PROVIDER_STREAM_INTERRUPTED",
})
_FATAL_MARKERS: Final = (
    "AUTH", "UNAUTHORIZED", "FORBIDDEN", "API_KEY", "NOT_LOGGED_IN", "LOGIN_REQUIRED", "CREDENTIAL", "MODEL_NOT_FOUND",
    "MODEL_UNAVAILABLE", "UNKNOWN_MODEL", "INVALID_MODEL", "NO_SPACE", "DISK_FULL",
)
_QUOTA_MARKERS: Final = ("QUOTA", "RATE_LIMIT", "USAGE_LIMIT", "LIMIT_REACHED", "SUBSCRIPTION_LIMIT", "INSUFFICIENT_CREDITS", "CREDITS_EXHAUSTED")
_QUOTA_TEXT: Final = re.compile(
    r"(\busage limits?\b|\brate limit|\brate_limit|\blimit reached\b|\bquotas?\b|\btoo many requests\b|\b429\b|\bhit your limit\b|"
    r"\blimite de uso\b|\blimite atingido\b|\bcotas?\b)",
    re.IGNORECASE,
)
# Text that says retrying cannot help, whatever the code (a CLI reports most of these as a generic failure): the
# credentials, the account's credit, or the model. The person is told at once instead of after hours of retries.
# Every pattern needs its context: a bare "401" (a URL, "401 events", "401 seconds"), a bare "/login" (a web route) or a
# "tool ... not found" says nothing about the credentials or the model.
_FATAL_TEXT: Final = re.compile(
    r"(\bHTTP(?:/[\d.]+)?[ :]+401\b|\bstatus(?:[ _]code)?[ :=]+401\b|\b401[ :-]+unauthori[sz]ed\b|\berror[ :]+401\b|"
    r"\bunauthori[sz]ed\b|invalid[ _-]?(?:x-)?api[ _-]?key|\bapi[ _-]?key\b[^.\n]{0,40}\b(?:invalid|missing|revoked|expired)\b|"
    r"authentication[ _]?(?:error|failed)|"
    r"\b(?:oauth |access |auth )?token\b[^.\n]{0,30}\b(?:has )?expired\b(?![^\n]{0,40}(?<!obtain a new token or )\brefresh(?:ing)?\b)|"
    r"\b(?:run|please|claude)\s+/login\b|"
    r"\bnot logged in\b|\blogin required\b|\bcredit balance\b[^.\n]{0,30}\btoo low\b|\binsufficient[ _](?:credits?|funds|balance|quota)\b|"
    r"\bout of credits\b|\bmodel[ _](?:not[ _]found|does not exist|is not available)\b(?![^\n]{0,12}\bregistry\b)|"
    r"\bmodel\b\s*[:=]?\s*['\"`]?[\w.:/@-]{1,80}['\"`]?\s+(?:was |is )?(?:not found|does not exist)\b|"
    r"\b(?:unknown|invalid)[ _]model\b|\\?\"message\\?\"\s*:\s*\\?\"model:|\bissue with the selected model\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Failure:
    kind: Kind
    code: str
    reset_at: datetime | None = None  # only for ``quota``: when the error itself said the limit lifts


def classify(code: str | None, message: str | None = None, *, now: datetime | None = None) -> Failure:
    """Sort an ended-badly turn into transient, quota or fatal from its error code (and message, for limits)."""
    clean = str(code or "").strip()
    upper = clean.upper()
    text = str(message or "")
    moment = now or datetime.now(UTC)
    if clean in FATAL_CODES:
        return Failure("fatal", clean)
    if (clean in _GENERIC_CODES or clean not in TRANSIENT_CODES) and _FATAL_TEXT.search(text):
        return Failure("fatal", clean)
    # A generic failure can carry a limit in its message ("usage limit reached, resets at ..."): read it before calling it transient.
    generic = clean in _GENERIC_CODES
    if any(marker in upper for marker in _QUOTA_MARKERS) or (generic and _QUOTA_TEXT.search(text)):
        return Failure("quota", clean, parse_reset_at(text, now=moment))
    if clean in TRANSIENT_CODES:
        return Failure("transient", clean)
    if any(marker in upper for marker in _FATAL_MARKERS):
        return Failure("fatal", clean)
    if _QUOTA_TEXT.search(text) and ("reset" in text.lower() or "limit" in text.lower()):
        return Failure("quota", clean, parse_reset_at(text, now=moment))
    return Failure("transient", clean)


def backoff(consecutive_failures: int) -> timedelta:
    """The wait after the n-th failed turn in a row (1-based): 1, 5, 15, 30, 60 minutes, then 60 again."""
    index = min(max(1, consecutive_failures), len(BACKOFF_MINUTES)) - 1
    return timedelta(minutes=BACKOFF_MINUTES[index])


_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?")
_EPOCH_RE = re.compile(r"reset[s_ ]*(?:at|time|in)?\D{0,12}(\d{10,13})\b", re.IGNORECASE)
_RELATIVE_RE = re.compile(
    r"(?:in|after|retry[- ]after|again in|em|daqui a)\s*(?:(\d+)\s*(?:d|days?|dias?))?\s*(?:(\d+)\s*(?:h|hours?|horas?))?\s*"
    r"(?:(\d+)\s*(?:m|min|minutes?|minutos?))?\s*(?:(\d+)\s*(?:s|sec|seconds?|segundos?))?",
    re.IGNORECASE,
)
_RETRY_AFTER_RE = re.compile(r"retry[-_ ]after\D{0,6}(\d+)", re.IGNORECASE)


def parse_reset_at(text: str, *, now: datetime | None = None) -> datetime | None:
    """When the provider says the limit lifts: an ISO time, an epoch next to "reset", or "in 2h 30m"; ``None`` if unknown."""
    moment = now or datetime.now(UTC)
    body = str(text or "")
    found: datetime | None = None
    iso = _ISO_RE.search(body)
    if iso is not None:
        raw = iso.group(0).replace(" ", "T")
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            found = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            found = None
    if found is None:
        epoch = _EPOCH_RE.search(body)
        if epoch is not None:
            value = int(epoch.group(1))
            try:
                found = datetime.fromtimestamp(value / 1000 if value > 10**11 else value, tz=UTC)
            except (OverflowError, OSError, ValueError):
                found = None
    if found is None:
        retry_after = _RETRY_AFTER_RE.search(body)
        if retry_after is not None:
            found = moment + timedelta(seconds=int(retry_after.group(1)))
    if found is None:
        for match in _RELATIVE_RE.finditer(body):
            days, hours, minutes, seconds = (int(part) if part else 0 for part in match.groups())
            delta = timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
            if delta > timedelta(0):
                found = moment + delta
                break
    if found is None or found <= moment:
        return None
    return min(found, moment + _MAX_QUOTA_WAIT)


def quota_wait_until(failure: Failure, *, now: datetime, from_quota_module: datetime | None) -> datetime:
    """When to try again after a limit: the error's reset, else the quota module's, else 30 minutes; always a little late."""
    for candidate in (failure.reset_at, from_quota_module):
        if candidate is not None and candidate > now:
            return min(candidate, now + _MAX_QUOTA_WAIT) + QUOTA_RESET_MARGIN
    return now + DEFAULT_QUOTA_WAIT


__all__ = [
    "BACKOFF_MINUTES",
    "DEFAULT_QUOTA_WAIT",
    "MAX_CONSECUTIVE_FAILURES",
    "Failure",
    "backoff",
    "classify",
    "parse_reset_at",
    "quota_wait_until",
]
