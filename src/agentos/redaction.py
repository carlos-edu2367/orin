"""Secret redaction for everything Orin streams or sends away (W0-R11, W7, Onda 2 R-20).

Local command hooks and the `orin code` transcript get raw values, as in Claude Code. What leaves through a sink that
other software reads (the activity log and its SSE stream, HTTP hooks, the settings API) goes through these helpers.
They over-redact on purpose: a word like ``author=`` may lose its value, a token never survives.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

REDACTED = "[REDACTED]"
EMAIL_REDACTED = "[email]"
MAX_DEPTH = 32

_SECRET_WORD = r"(?:token|secret|passw(?:or)?d|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|credential|cookie|session[_-]?id|auth)"
# NAME=value, NAME: value, "NAME": "value", where NAME contains a secret word (GITHUB_TOKEN, db_password, X-Api-Key).
_ASSIGNMENT = re.compile(
    rf"(?i)(?P<name>(?:[\"'](?=[A-Za-z0-9_.-])|(?<![A-Za-z0-9_.-]))(?=[A-Za-z0-9_.-]*?{_SECRET_WORD})[A-Za-z0-9_.-]++[\"']?)"
    r"(?P<sep>\s*+[:=]\s*+)"
    r"(?P<value>\[REDACTED\]|\"(?:\\.|[^\"\\\r\n])*+\"|'(?:\\.|[^'\\\r\n])*+'|[^\s,;&|)\]}]+)"
)
# --password x, --token=x, -p is not covered (too ambiguous).
_FLAG = re.compile(
    rf"(?i)(?<![A-Za-z0-9_-])(?P<flag>--?(?=[A-Za-z0-9_-]*?{_SECRET_WORD})[A-Za-z0-9_-]++)"
    r"(?P<sep>[= ]++)"
    r"(?P<value>\[REDACTED\]|\"(?:\\.|[^\"\\\r\n])*+\"|'(?:\\.|[^'\\\r\n])*+'|\S+)"
)
_BEARER = re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{8,}")
_URL_PASSWORD = re.compile(r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*+://[^/\s:@]++):[^@\s/]++@")
# Dedicated query-string secret matcher (includes `sig` only inside URL query strings, not global `_SECRET_WORD`).
_URL_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:api[_-]?key|access[_-]?token|token|passw(?:or)?d|secret|sig)=)([^&\s#\"'<>]+)"
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
    re.IGNORECASE | re.DOTALL,
)
_KNOWN_TOKENS = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{16,}|xox[abprs]-[A-Za-z0-9-]{10,}|"
    r"AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|glpat-[A-Za-z0-9_-]{20,}|"
    r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"
    r")"
)
_CARD_RUN = re.compile(r"(?<![A-Za-z0-9])\d{3,19}(?:[ -]\d{3,19})*(?![A-Za-z0-9])")
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?![A-Za-z0-9-])")

_SECRET_KEY = re.compile(rf"(?i){_SECRET_WORD}")
_SESSION_ID_ONLY = re.compile(r"(?i)^[\"']?(?:--?)?[A-Za-z0-9_.-]*?session[_-]?id[A-Za-z0-9_.-]*[\"']?$")
_NON_SESSION_SECRET = re.compile(
    r"(?i)(?:token|secret|passw(?:or)?d|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|credential|cookie|auth)"
)
_SAFE_CORRELATION_ID = re.compile(
    r"^(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|(?:conv|turn|req|perm|sess|att|evt|run|sch|exec|corr)_[A-Za-z0-9_-]{2,64}"
    r"|[0-9a-fA-F]{7,16})$"
)
# Mappings whose every value is secret whatever its key (environment blocks, HTTP headers).
_SECRET_CONTAINERS = frozenset({"env", "headers", "environment"})


def luhn_valid(digits: str) -> bool:
    """Return True when ``digits`` (ignoring spaces/hyphens) is a 13-19 digit Luhn-valid number."""
    clean = re.sub(r"[\s-]+", "", str(digits or ""))
    if not (13 <= len(clean) <= 19) or not clean.isdigit() or set(clean) == {"0"}:
        return False
    total = 0
    parity = len(clean) % 2
    for idx, ch in enumerate(clean):
        digit = ord(ch) - 48
        if idx % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return (total % 10) == 0


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _should_keep_id(name: str, raw_value: str) -> bool:
    if not _SESSION_ID_ONLY.match(name) or _NON_SESSION_SECRET.search(name):
        return False
    return bool(_SAFE_CORRELATION_ID.fullmatch(_unquote(raw_value)))


def _replace_card_run(match: re.Match[str]) -> str:
    raw = match.group(0)
    parts = re.split(r"([ -])", raw)
    groups = parts[0::2]
    seps = parts[1::2]
    if len(groups) == 1:
        return REDACTED if luhn_valid(groups[0]) else raw
    total_digits = sum(len(g) for g in groups)
    if total_digits < 13:
        return raw
    if 13 <= total_digits <= 19 and len(set(seps)) == 1 and luhn_valid(raw):
        return REDACTED
    out: list[str] = []
    i = 0
    n = len(groups)
    while i < n:
        matched_end = -1
        acc = len(groups[i])
        sep_char: str | None = None
        if 13 <= acc <= 19 and luhn_valid(groups[i]):
            matched_end = i
        else:
            for j in range(i + 1, n):
                cur_sep = seps[j - 1]
                if sep_char is None:
                    sep_char = cur_sep
                elif cur_sep != sep_char:
                    break
                acc += len(groups[j])
                if acc > 19:
                    break
                if acc >= 13 and luhn_valid("".join(groups[i : j + 1])):
                    matched_end = j
                    break
        if matched_end >= i:
            out.append(REDACTED)
            if matched_end < n - 1:
                out.append(seps[matched_end])
            i = matched_end + 1
        else:
            out.append(groups[i])
            if i < n - 1:
                out.append(seps[i])
            i += 1
    return "".join(out)


def redact_text(
    value: str,
    *,
    keep_ids: bool = False,
    mask_emails: bool = False,
    mask_cards: bool = True,
) -> str:
    """``value`` with every secret-looking part replaced by ``[REDACTED]``."""
    if not value:
        return value
    text = _PRIVATE_KEY.sub(REDACTED, value)
    text = _URL_PASSWORD.sub(lambda match: f"{match.group(1)}:{REDACTED}@", text)
    text = _URL_QUERY_SECRET.sub(lambda match: f"{match.group(1)}{REDACTED}", text)
    text = _BEARER.sub(lambda match: f"{match.group(1)} {REDACTED}", text)

    def _sub_assignment(match: re.Match[str]) -> str:
        name = match.group("name")
        val = match.group("value")
        if keep_ids and _should_keep_id(name, val):
            return match.group(0)
        return f"{name}{match.group('sep')}{REDACTED}"

    def _sub_flag(match: re.Match[str]) -> str:
        flag = match.group("flag")
        val = match.group("value")
        if keep_ids and _should_keep_id(flag, val):
            return match.group(0)
        return f"{flag}{match.group('sep')}{REDACTED}"

    text = _ASSIGNMENT.sub(_sub_assignment, text)
    text = _FLAG.sub(_sub_flag, text)
    text = _KNOWN_TOKENS.sub(REDACTED, text)
    if mask_cards:
        text = _CARD_RUN.sub(_replace_card_run, text)
    if mask_emails:
        text = _EMAIL.sub(EMAIL_REDACTED, text)
    return text


def is_secret_key(key: str) -> bool:
    return bool(_SECRET_KEY.search(str(key)))


def redact_value(
    value: Any,
    *,
    _depth: int = 0,
    _secret: bool = False,
    keep_ids: bool = False,
    mask_emails: bool = False,
    mask_cards: bool = True,
) -> Any:
    """A copy of a JSON-like value: strings redacted, values under secret keys (and inside ``env``/``headers``)
    replaced entirely. Deeper than ``MAX_DEPTH`` is replaced too (fail closed)."""
    if _depth > MAX_DEPTH:
        return REDACTED
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if keep_ids and isinstance(item, str) and not _secret and _should_keep_id(name, item):
                result[name] = item
                continue
            hidden = _secret or is_secret_key(name)
            if name.lower() in _SECRET_CONTAINERS and isinstance(item, Mapping):
                result[name] = {str(inner): REDACTED for inner in item}
            elif hidden and not isinstance(item, (Mapping, list, tuple)):
                result[name] = REDACTED if item not in (None, "", True, False) else item
            else:
                result[name] = redact_value(
                    item,
                    _depth=_depth + 1,
                    _secret=hidden,
                    keep_ids=keep_ids,
                    mask_emails=mask_emails,
                    mask_cards=mask_cards,
                )
        return result
    if isinstance(value, (list, tuple)):
        return [
            redact_value(
                item,
                _depth=_depth + 1,
                _secret=_secret,
                keep_ids=keep_ids,
                mask_emails=mask_emails,
                mask_cards=mask_cards,
            )
            for item in value
        ]
    if isinstance(value, str):
        return (
            REDACTED
            if _secret and value
            else redact_text(value, keep_ids=keep_ids, mask_emails=mask_emails, mask_cards=mask_cards)
        )
    return value


__all__ = ["EMAIL_REDACTED", "MAX_DEPTH", "REDACTED", "is_secret_key", "luhn_valid", "redact_text", "redact_value"]
